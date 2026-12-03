"""Inject realistic data-quality problems *and log every one of them*.

Every injection is recorded in a log (table, row, column, issue, original value), so data-quality checks
can be scored for precision/recall against known truth. That is the whole point of synthetic data with
ground truth: you can test the validators, not just the models.

Issues: missing values, duplicate rows, identifier variants ("M03" -> "M-03", "m03", " M03"), timezone
shifts on timestamps, unit errors (Celsius logged as Fahrenheit, bar as psi), stuck sensors, spikes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd


@dataclass
class DirtyConfig:
    missing_frac: float = 0.01
    duplicate_frac: float = 0.003
    id_variant_frac: float = 0.01
    tz_shift_frac: float = 0.002
    tz_shift_hours: float = 8.0  # SGT vs UTC bug
    unit_error_frac: float = 0.002
    stuck_runs_per_10k: float = 1.0
    stuck_len: tuple[int, int] = (6, 36)
    spike_frac: float = 0.001
    enabled: bool = True


@dataclass
class DirtyLog:
    rows: list[dict] = field(default_factory=list)

    def add(self, table: str, idx, col: str | None, issue: str, original=None):
        self.rows.append({"table": table, "row": int(idx) if idx is not None else None, "column": col,
                          "issue": issue, "original": None if original is None else str(original)})

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=["table", "row", "column", "issue", "original"])


def _variant(s: str, rng: np.random.Generator) -> str:
    k = int(rng.integers(4))
    if k == 0:
        return s[0] + "-" + s[1:]
    if k == 1:
        return s.lower()
    if k == 2:
        return " " + s
    return s[0] + s[1:].lstrip("0")


def corrupt(df: pd.DataFrame, table: str, rng: np.random.Generator, cfg: DirtyConfig, log: DirtyLog, *,
            id_cols: tuple[str, ...] = (), ts_cols: tuple[str, ...] = (), numeric_cols: tuple[str, ...] = (),
            unit_cols: dict[str, str] | None = None, sensor_cols: tuple[str, ...] = (),
            group_col: str | None = None) -> pd.DataFrame:
    """Return a corrupted copy of ``df`` (row identity is the original index, kept in column ``_row``)."""
    if not cfg.enabled or len(df) == 0:
        return df.copy()
    out = df.copy()
    out["_row"] = np.arange(len(out))
    n = len(out)

    def pick(frac):
        k = rng.binomial(n, frac)
        return rng.choice(n, size=k, replace=False) if k else np.array([], dtype=int)

    for c in numeric_cols:
        for i in pick(cfg.missing_frac):
            log.add(table, i, c, "missing", out.iat[i, out.columns.get_loc(c)])
            out.iat[i, out.columns.get_loc(c)] = np.nan
    for c in id_cols:
        col = out[c].astype(object)
        for i in pick(cfg.id_variant_frac):
            v = str(col.iat[i])
            nv = _variant(v, rng)
            if nv != v:
                log.add(table, i, c, "id_variant", v)
                col.iat[i] = nv
        out[c] = col
    for c in ts_cols:
        for i in pick(cfg.tz_shift_frac):
            log.add(table, i, c, "tz_shift", out.iat[i, out.columns.get_loc(c)])
            out.iat[i, out.columns.get_loc(c)] = out.iat[i, out.columns.get_loc(c)] + pd.Timedelta(hours=cfg.tz_shift_hours)
    for c, kind in (unit_cols or {}).items():
        j = out.columns.get_loc(c)
        for i in pick(cfg.unit_error_frac):
            v = out.iat[i, j]
            if pd.isna(v):
                continue
            log.add(table, i, c, f"unit_{kind}", v)
            out.iat[i, j] = v * 9 / 5 + 32 if kind == "c_to_f" else v * 14.5038
    for c in sensor_cols:
        j = out.columns.get_loc(c)
        n_runs = rng.poisson(cfg.stuck_runs_per_10k * n / 10_000)
        groups = out[group_col].to_numpy() if group_col is not None else None
        for _ in range(n_runs):
            i0 = int(rng.integers(n))
            L = int(rng.integers(*cfg.stuck_len))
            if groups is not None:  # consecutive readings of the *same* sensor (rows are interleaved)
                same = np.flatnonzero(groups == groups[i0])
                k0 = int(np.searchsorted(same, i0))
                rows = same[k0:k0 + L].tolist()
            else:
                rows = list(range(i0, min(n, i0 + L)))
            v = out.iat[i0, j]
            for r in rows[1:]:
                log.add(table, r, c, "stuck", out.iat[r, j])
                out.iat[r, j] = v
        for i in pick(cfg.spike_frac):
            v = out.iat[i, j]
            if pd.isna(v):
                continue
            log.add(table, i, c, "spike", v)
            out.iat[i, j] = v * float(rng.uniform(3, 8))
    dups = pick(cfg.duplicate_frac)
    if len(dups):
        for i in dups:
            log.add(table, i, None, "duplicate")
        out = pd.concat([out, out.iloc[dups]], ignore_index=True)
        out = out.iloc[rng.permutation(len(out))].sort_values("_row", kind="stable").reset_index(drop=True)
    return out
