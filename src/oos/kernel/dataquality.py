"""Data-quality checks: the plan's "validate the state" step, run before any recommendation.

Each check returns flagged row positions (``_row`` = original row id when present) and, where safe, a
repaired value. ``score`` compares flags against an injection log (synthetic ground truth) and reports
precision / recall per issue type, so data validation is tested, not assumed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


@dataclass
class DQReport:
    flags: dict[str, set[int]] = field(default_factory=dict)  # issue -> set of _row ids
    repaired: pd.DataFrame | None = None
    notes: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        return {k: len(v) for k, v in self.flags.items()}


def normalise_id(x: str, known: set[str]) -> str | None:
    """Map 'M-03', 'm03', ' M3' style variants onto a known id ('M03'/'M3'); None if no match."""
    if x in known:
        return x
    s = str(x).strip().upper().replace("-", "").replace("_", "")
    if s in known:
        return s
    m = re.fullmatch(r"([A-Z]+)0*(\d+)", s)
    if m:
        for k in known:
            km = re.fullmatch(r"([A-Z]+)0*(\d+)", k.upper())
            if km and km.group(1) == m.group(1) and int(km.group(2)) == int(m.group(2)):
                return k
    return None


def check_ids(df: pd.DataFrame, col: str, known: set[str], rep: DQReport) -> pd.Series:
    fixed = df[col].map(lambda x: normalise_id(x, known))
    bad = df[col] != fixed
    rep.flags.setdefault("id_variant", set()).update(df.loc[bad & fixed.notna(), "_row"].tolist())
    unknown = fixed.isna()
    if unknown.any():
        rep.notes.append(f"{int(unknown.sum())} rows with unknown {col} values")
    return fixed.fillna(df[col])


def check_duplicates(df: pd.DataFrame, rep: DQReport, key: list[str] | None = None) -> pd.DataFrame:
    cols = key or [c for c in df.columns if c != "_row"]
    dup = df.duplicated(subset=cols + (["_row"] if "_row" in df else []), keep="first")
    rep.flags.setdefault("duplicate", set()).update(df.loc[dup, "_row"].tolist())
    return df.loc[~dup]


def check_units_temperature(df: pd.DataFrame, col: str, rep: DQReport, max_c: float = 80.0) -> pd.Series:
    """Celsius logged as Fahrenheit: value above the physical range whose C-conversion is plausible."""
    x = df[col]
    conv = (x - 32) * 5 / 9
    bad = (x > max_c) & conv.between(0, max_c)
    rep.flags.setdefault("unit_c_to_f", set()).update(df.loc[bad, "_row"].tolist())
    return x.where(~bad, conv)


def check_units_pressure(df: pd.DataFrame, col: str, rep: DQReport, max_bar: float = 250.0) -> pd.Series:
    x = df[col]
    conv = x / 14.5038
    bad = (x > max_bar) & conv.between(0, max_bar)
    rep.flags.setdefault("unit_bar_to_psi", set()).update(df.loc[bad, "_row"].tolist())
    return x.where(~bad, conv)


def check_spikes(df: pd.DataFrame, col: str, group: str, rep: DQReport, z: float = 8.0) -> pd.Series:
    def robust_z(s: pd.Series) -> pd.Series:
        med = s.rolling(25, center=True, min_periods=5).median()
        mad = (s - med).abs().rolling(25, center=True, min_periods=5).median()
        return (s - med) / (1.4826 * mad + 1e-6)

    rz = df.groupby(group, group_keys=False)[col].apply(robust_z)
    bad = rz.abs() > z
    rep.flags.setdefault("spike", set()).update(df.loc[bad, "_row"].tolist())
    return df[col].where(~bad, np.nan)


def check_stuck(df: pd.DataFrame, col: str, group: str, rep: DQReport, min_run: int = 4) -> None:
    def runs(s: pd.Series) -> pd.Series:
        same = s.diff().eq(0)
        grp = (~same).cumsum()
        length = same.groupby(grp).transform("sum")
        return same & (length >= min_run - 1)

    stuck = df.groupby(group, group_keys=False)[col].apply(runs)
    rep.flags.setdefault("stuck", set()).update(df.loc[stuck, "_row"].tolist())


def check_missing(df: pd.DataFrame, cols: list[str], rep: DQReport) -> None:
    for c in cols:
        rep.flags.setdefault("missing", set()).update(df.loc[df[c].isna(), "_row"].tolist())


def check_telemetry(raw: pd.DataFrame, known_machines: set[str]) -> DQReport:
    """Full pipeline for factory telemetry (raw/telemetry.csv.gz)."""
    rep = DQReport()
    df = raw.copy()
    if "_row" not in df:
        df["_row"] = np.arange(len(df))
    df["machine_id"] = check_ids(df, "machine_id", known_machines, rep)
    df = check_duplicates(df, rep, key=["ts", "machine_id"])
    df = df.sort_values(["machine_id", "ts"], kind="stable")
    df["temperature_c"] = check_units_temperature(df, "temperature_c", rep)
    df["hydraulic_bar"] = check_units_pressure(df, "hydraulic_bar", rep)
    check_stuck(df, "vibration_rms_mm_s", "machine_id", rep)
    # stuck runs have zero spread and would inflate robust z-scores of their neighbours: mask them first
    stuck_rows = df["_row"].isin(rep.flags.get("stuck", set()))
    tmp = df.assign(vibration_rms_mm_s=df["vibration_rms_mm_s"].where(~stuck_rows))
    df["vibration_rms_mm_s"] = check_spikes(tmp, "vibration_rms_mm_s", "machine_id", rep)
    check_missing(df, ["hydraulic_bar", "spindle_current_a"], rep)
    rep.repaired = df
    return rep


def score(rep: DQReport, dirty_log: pd.DataFrame, table: str) -> pd.DataFrame:
    """Precision / recall of each flag type against the injection log for one table."""
    log = dirty_log[dirty_log["table"] == table]
    rows = []
    for issue, flagged in rep.flags.items():
        truth = set(log.loc[log["issue"] == issue, "row"].dropna().astype(int))
        if not truth and not flagged:
            continue
        tp = len(flagged & truth)
        rows.append({"issue": issue, "injected": len(truth), "flagged": len(flagged), "true_pos": tp,
                     "precision": tp / len(flagged) if flagged else float("nan"),
                     "recall": tp / len(truth) if truth else float("nan")})
    return pd.DataFrame(rows)
