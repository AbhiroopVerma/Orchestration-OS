"""Synthetic port history: liner calls, ETA updates and AIS approach tracks, with hidden delay truth;
plus optional terminal operations logs produced by running the PortSync twin.

Hidden world (ground_truth/):
  * service reliability effect per liner service (hours)
  * daily weather index, AR(1), stronger in the NE-monsoon months (Dec-Mar)
  * delay propagation along each vessel's rotation (previous-port delay)
  * heavy-tailed noise; the decomposition of every call's delay is saved

Observable logs (clean/, raw/):
  * vessel_calls: proforma ETA, committed ETD, actual arrival, class, size, moves
  * eta_updates: announced ETA at 72/48/24/12/6 h before arrival (agents are optimistic: shrink to proforma)
  * ais: pings every N minutes over the last 72 h: lat/lon, SOG, COG, distance to port, draught, status
  * (optional) terminal ops from the twin: crane moves, AGV trips, charging, yard snapshots, crane failures

ETA prediction is the one place in the port pack where real public data exists (AIS feeds), so the AIS
schema here mirrors what the Danish Maritime Authority / NOAA MarineCadastre exports contain.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from ..domains.port.generator import NAMES, VESSEL_CLASSES
from .dirty import DirtyConfig, DirtyLog, corrupt

PORT_LATLON = (1.245, 103.62)  # approximate Tuas area, used only to make tracks look plausible
APPROACHES = {"malacca": 300.0, "scs": 70.0, "java": 185.0}  # bearing FROM port TO the approaching vessel
SERVICE_DEFS = [
    # name, approach, class mix, weekly calls, typical rotation days
    ("AE1", "malacca", "mega", 1, 7), ("AE7", "malacca", "mega", 1, 7), ("TP3", "scs", "medium", 2, 7),
    ("ME2", "malacca", "medium", 1, 7), ("SEA5", "java", "feeder", 3, 3.5), ("IND1", "malacca", "feeder", 2, 3.5),
    ("OCX", "java", "medium", 1, 7), ("CHN4", "scs", "mega", 1, 7), ("VNM2", "scs", "feeder", 3, 3.5),
]


class PortHistoryConfig(BaseModel):
    days: int = 90
    ais_every_min: int = 30
    ais_hours: float = 72.0
    start: str = "2026-01-01 00:00"
    ops_days: int = 0  # run the twin for this many 24 h episodes and log terminal operations
    seed: int = 0
    dirty: DirtyConfig = Field(default_factory=DirtyConfig)


def _weather(days: int, start: pd.Timestamp, rng) -> np.ndarray:
    w = np.zeros(days)
    for d in range(1, days):
        month = (start + pd.Timedelta(days=d)).month
        monsoon = 0.6 if month in (12, 1, 2, 3) else 0.0
        w[d] = 0.85 * w[d - 1] + rng.normal(0.15 * monsoon, 0.35)
    return w


def generate(cfg: PortHistoryConfig, out_dir: str | Path, write: bool = True) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(cfg.seed)
    out = Path(out_dir)
    t0 = pd.Timestamp(cfg.start)
    weather = _weather(cfg.days + 10, t0, rng)
    svc_effect = {s[0]: float(rng.normal(0, 2.5)) for s in SERVICE_DEFS}
    calls, updates, ais, decomp = [], [], [], []
    names = list(NAMES)
    vcount = 0
    for svc, approach, cls, per_week, rot_days in SERVICE_DEFS:
        L, D, (mlo, mhi), max_qc, _ = VESSEL_CLASSES[cls]
        n_vessels = max(2, int(round(7 / rot_days * per_week)) + 1)
        fleet = []
        for _ in range(n_vessels):
            vcount += 1
            fleet.append({"vessel_id": f"IMO{9300000 + vcount * 37}", "name": f"MV {names[vcount % len(names)]} {vcount}",
                          "length_m": L, "design_draft_m": D, "speed_kn": float(rng.normal(15.5, 1.0)),
                          "prev_delay_h": 0.0})
        period_h = 168.0 / per_week
        phase = float(rng.uniform(0, period_h))
        k = 0
        t = phase
        while t < cfg.days * 24:
            v = fleet[k % len(fleet)]
            k += 1
            proforma = t0 + pd.Timedelta(hours=t)
            day = int(t // 24)
            w = weather[day]
            prop = 0.6 * v["prev_delay_h"]
            noise = float(rng.standard_t(3)) * 1.8
            delay_h = svc_effect[svc] + 1.6 * w + prop + noise
            delay_h = max(delay_h, -4.0)
            v["prev_delay_h"] = max(0.0, delay_h) * float(rng.uniform(0.3, 0.9))  # partially recovered later
            arrival = proforma + pd.Timedelta(hours=delay_h)
            moves = int(rng.integers(mlo, mhi))
            draft = round(D * float(rng.uniform(0.8, 1.0)), 2)
            cid = f"C{len(calls) + 1:05d}"
            etd = proforma + pd.Timedelta(hours=moves / (min(max_qc, 4) * 25) + 6)
            calls.append({"call_id": cid, "vessel_id": v["vessel_id"], "vessel_name": v["name"], "service": svc,
                          "class": cls, "length_m": L, "draft_m": draft, "moves": moves,
                          "moves_discharge": int(moves * rng.uniform(0.45, 0.6)), "proforma_eta": proforma,
                          "etd_committed": etd, "actual_arrival": arrival, "approach": approach})
            decomp.append({"call_id": cid, "service_effect_h": svc_effect[svc], "weather_h": 1.6 * w,
                           "propagation_h": prop, "noise_h": noise, "total_delay_h": delay_h})
            for hzn, sd in ((72, 7.0), (48, 5.0), (24, 3.0), (12, 1.8), (6, 1.0)):
                # announced ETA: optimistic (shrinks the true delay towards proforma) + noise shrinking with horizon
                shrink = {72: 0.4, 48: 0.55, 24: 0.75, 12: 0.9, 6: 0.97}[hzn]
                ann = proforma + pd.Timedelta(hours=shrink * delay_h + float(rng.normal(0, sd)))
                updates.append({"call_id": cid, "issued_ts": arrival - pd.Timedelta(hours=hzn), "horizon_h": hzn,
                                "announced_eta": ann})
            # AIS track backwards from arrival: SOG profile with weather slowdown + pilotage slowdown at the end
            n = int(cfg.ais_hours * 60 / cfg.ais_every_min)
            steps_h = cfg.ais_every_min / 60.0
            sog = np.clip(v["speed_kn"] - 0.8 * w + rng.normal(0, 0.6, n), 6, 22)
            tail = int(2.0 / steps_h)
            sog[-tail:] = np.linspace(sog[-tail - 1], 7.0, tail)
            dist = np.concatenate([np.cumsum((sog * steps_h)[::-1])[::-1][1:], [0.0]])
            brg = np.deg2rad(APPROACHES[approach] + rng.normal(0, 4))
            lat = PORT_LATLON[0] + dist / 60.0 * np.cos(brg) + rng.normal(0, 0.003, n)
            lon = PORT_LATLON[1] + dist / 60.0 * np.sin(brg) / np.cos(np.deg2rad(PORT_LATLON[0])) + rng.normal(0, 0.003, n)
            tsr = [arrival - pd.Timedelta(hours=(n - 1 - i) * steps_h) for i in range(n)]
            cog = (np.rad2deg(brg) + 180) % 360
            for i in range(n):
                ais.append({"call_id": cid, "vessel_id": v["vessel_id"], "ts": tsr[i], "lat": round(float(lat[i]), 5),
                            "lon": round(float(lon[i]), 5), "sog_kn": round(float(sog[i]), 2),
                            "cog_deg": round(float(cog + rng.normal(0, 3)) % 360, 1),
                            "dist_to_port_nm": round(float(dist[i]), 2), "draught_m": draft,
                            "nav_status": "under way using engine" if dist[i] > 3 else "restricted manoeuvrability"})
            t += period_h + float(rng.normal(0, 1.0))
    calls_df = pd.DataFrame(calls).sort_values("proforma_eta").reset_index(drop=True)
    tables = {"vessel_calls": calls_df, "eta_updates": pd.DataFrame(updates), "ais": pd.DataFrame(ais)}
    truth = {"delay_decomposition": pd.DataFrame(decomp),
             "weather": pd.DataFrame({"date": pd.date_range(t0, periods=len(weather), freq="D"), "index": weather})}
    if cfg.ops_days > 0:
        tables.update(_ops_logs(cfg, t0))
    log = DirtyLog()
    drng = np.random.default_rng(cfg.seed + 99)
    raw = {"ais": corrupt(tables["ais"], "ais", drng, cfg.dirty, log, id_cols=("vessel_id",), ts_cols=("ts",),
                          numeric_cols=("sog_kn", "lat", "lon")),
           "vessel_calls": corrupt(calls_df, "vessel_calls", drng, cfg.dirty, log, ts_cols=("actual_arrival",))}
    if write:
        for sub in ("clean", "raw", "ground_truth"):
            (out / sub).mkdir(parents=True, exist_ok=True)
        for name, df in tables.items():
            df.to_csv(out / "clean" / (f"{name}.csv.gz" if len(df) > 50_000 else f"{name}.csv"), index=False)
        for name, df in raw.items():
            df.to_csv(out / "raw" / (f"{name}.csv.gz" if len(df) > 50_000 else f"{name}.csv"), index=False)
        log.frame().to_csv(out / "ground_truth" / "dirty_log.csv", index=False)
        for name, df in truth.items():
            df.to_csv(out / "ground_truth" / f"{name}.csv", index=False)
        params = {"seed": cfg.seed, "config": cfg.model_dump(), "service_effect_h": svc_effect,
                  "delay_model": "delay = service_effect + 1.6*weather + 0.6*prev_delay + 1.8*t3 noise (>= -4h)",
                  "eta_update_model": "announced = proforma + shrink(h)*delay + N(0, sd(h)); "
                                      "shrink {72:.4,48:.55,24:.75,12:.9,6:.97}, sd {72:7,48:5,24:3,12:1.8,6:1}",
                  "weather_model": "AR(1) phi=0.85, +0.09 drift in Dec-Mar monsoon"}
        (out / "ground_truth" / "params.json").write_text(json.dumps(params, indent=2, default=str))
        card = {"generator": "oos.datagen.port_history", "seed": cfg.seed, "days": cfg.days,
                "rows": {k: len(v) for k, v in tables.items()}, "dirty_issues": len(log.rows),
                "note": "Synthetic data. Coordinates and services are illustrative, not PSA data."}
        (out / "datacard.json").write_text(json.dumps(card, indent=2))
    return {**tables, **{f"truth/{k}": v for k, v in truth.items()}, **{f"raw/{k}": v for k, v in raw.items()},
            "dirty_log": log.frame()}


def _ops_logs(cfg: PortHistoryConfig, t0: pd.Timestamp) -> dict[str, pd.DataFrame]:
    """Run the twin on daily scenarios with the rule plan and record operations (one episode per day)."""
    from ..domains.port import make_scenario, rule_plan
    from ..domains.port.sim import PortSim

    logs: dict[str, list] = {"crane_moves": [], "agv_trips": [], "charging": [], "yard_snapshots": [], "qc_failures": []}
    for d in range(cfg.ops_days):
        st = make_scenario(cfg.seed * 1000 + d)
        plan = rule_plan(st, None)
        sim = PortSim(st, plan, seed=d, log=True)
        sim.run()
        base = t0 + pd.Timedelta(days=d)
        for name, rows in sim.logs.items():
            for r in rows:
                r = dict(r)
                r["episode"] = d
                for key in [k for k in r if k.startswith("t_") or k == "t"]:
                    r[key] = base + pd.Timedelta(minutes=float(r[key]))
                logs[name].append(r)
    return {k: pd.DataFrame(v) for k, v in logs.items()}
