"""Synthetic plant history with hidden ground truth (machines, ERP, maintenance, RFQs).

The generator simulates a "true world" and writes only what a real plant would log:

hidden world (ground_truth/)              observable logs (clean/, raw/ = clean + injected dirt)
------------------------------            ------------------------------------------------------
3 wear modes per machine (gamma           telemetry: vibration, temperature, spindle current,
processes, machine-specific rates)        hydraulic pressure, power, load (with noise, drift, dropouts)
failure thresholds per mode               events: warning codes (precede failures) + failure codes
true failure mode                         maintenance: PM / corrective, durations, free-text notes
customer budgets (WTP), competitor        orders, routings, work orders (planned/actual, scrap)
bids, lead-time sensitivity               rfqs: our quote + win/loss (never the competitor price)

Because the hidden parameters are saved, you can check whether models *recover* them: does a survival
model find the true wear rates, does the failure-mode classifier match ground_truth/failures.csv, does
the win-probability model recover the price elasticity, do data-quality checks catch dirty_log.csv?
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from ..domains.factory.generator import CUSTOMERS, MATERIAL, PRODUCTS, WORK_CENTERS
from .dirty import DirtyConfig, DirtyLog, corrupt

MODES = ("bearing", "spindle", "hydraulic")
MODE_LIFE_H = {"bearing": 520.0, "spindle": 850.0, "hydraulic": 1250.0}  # mean operating hours to failure
REPAIR_MIN = {"bearing": 360.0, "spindle": 540.0, "hydraulic": 240.0}
# PM = lube + filters + inspection: restores lubrication-driven bearing wear and hydraulic condition
# partially, barely touches spindle-motor wear (so PM policy alone cannot prevent every failure mode)
PM_RESTORE = np.array([0.45, 0.95, 0.55])
FAIL_CODE = {"bearing": "F201", "spindle": "F202", "hydraulic": "F203"}
WARN_CODE = {"bearing": "W101", "spindle": "W102", "hydraulic": "W103"}
NOTES = {
    "PM": ["routine PM: lube, filters, inspection ok", "PM done - greased ways, changed coolant filter",
           "scheduled PM, checked belts + lube", "preventive maint. all ok", "PM: replaced filter, topped up oil"],
    "bearing": ["replaced spindle bearing, vib was high", "bearing noise + high vibration, bearing changed",
                "brg failure on spindle, replaced + aligned", "vibration alarm, found worn bearing, replaced"],
    "spindle": ["spindle motor overheating, replaced drive belt", "spindle current high, motor serviced",
                "spindle overload trip, cleaned + reset, replaced encoder", "spindle temp high, cooling fan replaced"],
    "hydraulic": ["hydraulic pressure low, pump resealed", "hyd leak at clamp cylinder, seal replaced",
                  "low hyd pressure alarm, topped up + fixed leak", "hydraulic pump worn, replaced"],
}
PRESETS = {
    "tiny": dict(days=14, machines_per_template=1, step_min=10),
    "small": dict(days=90, machines_per_template=1, step_min=10),
    "medium": dict(days=365, machines_per_template=2, step_min=10),
    "large": dict(days=365, machines_per_template=5, step_min=5),
}


class FactoryHistoryConfig(BaseModel):
    days: int = 90
    machines_per_template: int = 1  # 1 -> 9 machines (M1..Q2); 2 -> 18; 5 -> 45
    step_min: int = 10
    orders_per_day: float = 4.5
    rfqs_per_day: float = 4.0
    pm_interval_h: float = 300.0
    pm_skip_prob: float = 0.15
    gamma_noise: float = 0.02
    start: str = "2026-01-01 00:00"
    seed: int = 0
    dirty: DirtyConfig = Field(default_factory=DirtyConfig)


def _typo(s: str, rng: np.random.Generator) -> str:
    if len(s) < 6 or rng.random() > 0.25:
        return s
    i = int(rng.integers(1, len(s) - 2))
    return s[:i] + s[i + 1] + s[i] + s[i + 2:]


class _M:
    __slots__ = ("id", "wc", "speed", "rate", "thr", "w", "status", "left", "cur", "queue", "op_h_since_pm",
                 "cost_h", "next_pm_skip", "cm_mode", "cm_start", "pm_start")

    def __init__(self, mid, wc, speed, rate, thr, cost_h):
        self.id, self.wc, self.speed, self.rate, self.thr = mid, wc, speed, rate, thr
        self.w = np.zeros(3)
        self.status = 0  # 0 idle, 1 run, 2 down, 3 pm
        self.left = 0.0
        self.cur = None  # work order dict
        self.queue: list = []
        self.op_h_since_pm = 0.0
        self.cost_h = cost_h
        self.next_pm_skip = False
        self.cm_mode = None
        self.cm_start = None
        self.pm_start = None


def generate(cfg: FactoryHistoryConfig, out_dir: str | Path, write: bool = True) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(cfg.seed)
    out = Path(out_dir)
    dt = float(cfg.step_min)
    n_steps = int(cfg.days * 24 * 60 / dt)
    t0 = pd.Timestamp(cfg.start)

    # ---- machines with hidden wear rates ------------------------------------------------------
    machines: list[_M] = []
    truth_m = []
    for rep in range(cfg.machines_per_template):
        for wc, (ids, _, speeds) in WORK_CENTERS.items():
            for mid, sp in zip(ids, speeds, strict=True):
                name = mid if rep == 0 else f"{mid[0]}{int(mid[1:]) + 10 * rep}"
                rate = np.array([rng.lognormal(np.log(1.0 / MODE_LIFE_H[m]), 0.35) for m in MODES])
                thr = rng.normal(1.0, 0.08, 3).clip(0.75, 1.3)
                mc = _M(name, wc, sp, rate, thr, float(rng.uniform(60, 120)))
                mc.w = rng.uniform(0, 0.5, 3) * thr
                machines.append(mc)
                truth_m.append({"machine_id": name, "work_center": wc, "speed_factor": sp,
                                **{f"wear_rate_{m}_per_h": float(r) for m, r in zip(MODES, rate, strict=True)}})
    M = len(machines)
    by_wc: dict[str, list[_M]] = {}
    for mc in machines:
        by_wc.setdefault(mc.wc, []).append(mc)

    # ---- hidden commercial world --------------------------------------------------------------
    cust_lambda = {c: float(rng.uniform(0.05, 0.35)) for c in CUSTOMERS}  # price penalty per 100 h lead time
    cust_wtp_mu = {c: float(rng.normal(np.log(1.45), 0.08)) for c in CUSTOMERS}
    cust_markup = {c: float(rng.uniform(1.15, 1.45)) for c in CUSTOMERS}  # our historical sales habit
    comp_mu, comp_sd = float(np.log(1.30)), 0.09

    # ---- accumulators -------------------------------------------------------------------------
    S = {k: np.zeros((n_steps, M), dtype=np.float32) for k in ("load", "wb", "ws", "wh", "status", "fxv", "fxc")}
    events, maint, wos, orders, rfqs, rfq_truth, fails = [], [], [], [], [], [], []
    order_seq = wo_seq = rfq_seq = 0

    def ts(step: int) -> pd.Timestamp:
        return t0 + pd.Timedelta(minutes=step * dt)

    def nominal_minutes(product, qty):
        return sum(setup + pu * qty for _, pu, setup in PRODUCTS[product])

    def est_cost(product, qty):
        hrs = nominal_minutes(product, qty) / 60.0
        return MATERIAL[product] * qty + hrs * 90.0

    def backlog_h(wc):
        return min(sum(o["work"] for o in m.queue) + (m.left if m.status == 1 else 0.0) for m in by_wc[wc]) / 60.0

    def release_op(order, seq, step):
        nonlocal wo_seq
        wc, pu, setup = PRODUCTS[order["product"]][seq]
        cands = by_wc[wc]
        mc = min(cands, key=lambda m: sum(o["work"] for o in m.queue) + (m.left if m.status == 1 else 0.0))
        work = (setup + pu * order["qty"]) * mc.speed * float(rng.lognormal(0, 0.12))
        wo_seq += 1
        wo = {"wo_id": f"WO{wo_seq:06d}", "order_id": order["order_id"], "seq": seq + 1, "work_center": wc,
              "machine_id": mc.id, "queued_ts": ts(step), "start_ts": pd.NaT, "end_ts": pd.NaT,
              "qty": order["qty"], "qty_scrap": 0, "interrupted": False, "work": work, "_order": order,
              "planned_min": round((setup + pu * order["qty"]) * mc.speed, 1), "due_ts": order["due_ts"],
              # job-specific confounders: material/tooling shifts vibration and spindle load per work order
              "_fxv": float(rng.normal(0, 0.6)), "_fxc": float(rng.normal(0, 3.0))}
        mc.queue.append(wo)

    def new_order(step, customer, product, qty, due, source, rfq_id=None, price=None):
        nonlocal order_seq
        order_seq += 1
        o = {"order_id": f"SO{order_seq:05d}", "customer": customer, "product": product, "qty": qty,
             "created_ts": ts(step), "due_ts": due, "source": source, "rfq_id": rfq_id,
             "price": price if price is not None else round(est_cost(product, qty) * cust_markup[customer], 2),
             "completed_ts": pd.NaT, "scrap_qty": 0}
        orders.append(o)
        release_op(o, 0, step)

    prods = list(PRODUCTS)
    p_order = cfg.orders_per_day * dt / 1440.0
    p_rfq = cfg.rfqs_per_day * dt / 1440.0
    dt_h = dt / 60.0
    g = cfg.gamma_noise
    for step in range(n_steps):
        now = ts(step)
        # contract orders
        for _ in range(rng.poisson(p_order)):
            prod = str(rng.choice(prods))
            qty = int(rng.integers(20, 120))
            due = now + pd.Timedelta(hours=nominal_minutes(prod, qty) / 60 * 1.8 + float(rng.uniform(12, 72)))
            new_order(step, str(rng.choice(CUSTOMERS)), prod, qty, due, "contract")
        # RFQs: our cost-plus quote vs hidden budget and competitor
        for _ in range(rng.poisson(p_rfq)):
            rfq_seq += 1
            cust = str(rng.choice(CUSTOMERS))
            prod = str(rng.choice(prods))
            qty = int(rng.integers(20, 150))
            cost = est_cost(prod, qty)
            lead = backlog_h(PRODUCTS[prod][0][0]) + nominal_minutes(prod, qty) / 60.0 * 2.0 + float(rng.uniform(8, 24))
            lead = float(np.ceil(lead / 4.0) * 4.0)
            price = cost * cust_markup[cust] * float(rng.lognormal(0, 0.06))
            lam = cust_lambda[cust]
            wtp = cost * float(rng.lognormal(cust_wtp_mu[cust], 0.12))
            comp = cost * float(rng.lognormal(comp_mu, comp_sd))
            comp_lead = float(rng.uniform(48, 168))
            ours = price * (1 + lam * lead / 100.0)
            theirs = comp * (1 + lam * comp_lead / 100.0)
            won = bool(price <= wtp and ours <= theirs)
            rid = f"RFQ{rfq_seq:05d}"
            rfqs.append({"rfq_id": rid, "ts": now, "customer": cust, "product": prod, "qty": qty,
                         "est_cost": round(cost, 2), "quoted_price": round(price, 2), "quoted_lead_h": lead,
                         "won": won})
            rfq_truth.append({"rfq_id": rid, "wtp": round(wtp, 2), "competitor_price": round(comp, 2),
                              "competitor_lead_h": round(comp_lead, 1), "lead_sensitivity": lam})
            if won:
                new_order(step, cust, prod, qty, now + pd.Timedelta(hours=lead), "rfq", rid, round(price, 2))
        # machines
        for i, mc in enumerate(machines):
            load = 0.0
            if mc.status == 2:  # down
                mc.left -= dt
                if mc.left <= 0:
                    maint.append({"start_ts": mc.cm_start, "end_ts": now, "machine_id": mc.id, "type": "CM",
                                  "note": _typo(str(rng.choice(NOTES[mc.cm_mode])), rng),
                                  "parts_cost": round(float(rng.uniform(200, 1500)), 2), "_mode": mc.cm_mode})
                    mc.status = 1 if mc.cur is not None else 0
            elif mc.status == 3:  # PM
                mc.left -= dt
                if mc.left <= 0:
                    maint.append({"start_ts": mc.pm_start, "end_ts": now, "machine_id": mc.id, "type": "PM",
                                  "note": _typo(str(rng.choice(NOTES["PM"])), rng),
                                  "parts_cost": round(float(rng.uniform(50, 250)), 2), "_mode": None})
                    mc.status = 1 if mc.cur is not None else 0
            if mc.status == 0:
                if mc.op_h_since_pm >= cfg.pm_interval_h:
                    if rng.random() < cfg.pm_skip_prob and not mc.next_pm_skip:
                        mc.next_pm_skip = True
                        mc.op_h_since_pm = cfg.pm_interval_h * 0.6  # postponed
                    else:
                        mc.next_pm_skip = False
                        mc.status, mc.left, mc.pm_start = 3, 120.0, now
                        mc.w *= PM_RESTORE
                        mc.op_h_since_pm = 0.0
                elif mc.queue:
                    mc.queue.sort(key=lambda o: o["due_ts"])
                    mc.cur = mc.queue.pop(0)
                    mc.cur["start_ts"] = now
                    mc.left = mc.cur["work"]
                    mc.status = 1
            if mc.status == 1:
                load = 1.0
                mc.left -= dt
                mc.op_h_since_pm += dt_h
                if mc.left <= 0:
                    wo = mc.cur
                    wo["end_ts"] = now
                    wb_n = mc.w[0] / mc.thr[0]
                    scrap_rate = 0.01 + 0.12 * max(0.0, wb_n - 0.5) ** 2  # quality degrades with bearing wear
                    wo["qty_scrap"] = int(rng.binomial(wo["qty"], min(0.5, scrap_rate)))
                    wos.append(wo)
                    order = wo["_order"]
                    order["scrap_qty"] += wo["qty_scrap"]
                    if wo["seq"] < len(PRODUCTS[order["product"]]):
                        release_op(order, wo["seq"], step)
                    else:
                        order["completed_ts"] = now
                    mc.cur, mc.status = None, 0
            # wear: gamma process, mean rate x hours x load (idle wear 5%)
            eff = dt_h * (load + 0.05 * (1 - load))
            mc.w += rng.gamma(np.maximum(mc.rate * eff / g, 1e-9), g)
            ratio = mc.w / mc.thr
            for k, mname in enumerate(MODES):
                if ratio[k] > 0.7 and rng.random() < 0.02 * ratio[k] * dt / 10:
                    events.append({"ts": now, "machine_id": mc.id, "code": WARN_CODE[mname], "severity": "warning",
                                   "message": f"{mname} condition degrading"})
            if rng.random() < 2e-4 * dt / 10:  # false alarm
                k = int(rng.integers(3))
                events.append({"ts": now, "machine_id": mc.id, "code": WARN_CODE[MODES[k]], "severity": "warning",
                               "message": f"{MODES[k]} condition degrading"})
            if mc.status == 1 and (ratio >= 1.0).any():
                k = int(np.argmax(ratio))
                mname = MODES[k]
                fails.append({"ts": now, "machine_id": mc.id, "mode": mname, "wear_ratio": float(ratio[k])})
                events.append({"ts": now, "machine_id": mc.id, "code": FAIL_CODE[mname], "severity": "failure",
                               "message": f"machine stopped: {mname} fault"})
                if mc.cur is not None:
                    mc.cur["interrupted"] = True
                mc.status, mc.cm_mode, mc.cm_start = 2, mname, now
                mc.left = float(rng.lognormal(np.log(REPAIR_MIN[mname]), 0.4))
                mc.w[k] = 0.05 * mc.thr[k]
                mc.thr[k] = float(np.clip(rng.normal(1.0, 0.08), 0.75, 1.3))
                mc.w[[j for j in range(3) if j != k]] *= 0.8
            S["load"][step, i] = load
            if mc.status == 1 and mc.cur is not None:
                S["fxv"][step, i], S["fxc"][step, i] = mc.cur["_fxv"], mc.cur["_fxc"]
            S["status"][step, i] = mc.status
            S["wb"][step, i], S["ws"][step, i], S["wh"][step, i] = (mc.w / mc.thr).astype(np.float32)

    # ---- sensors from hidden health (vectorised) ----------------------------------------------
    hours = (np.arange(n_steps) * dt / 60.0) % 24
    amb = 28.0 + 2.0 * np.sin(2 * np.pi * (hours - 9) / 24)[:, None] + rng.normal(0, 0.3, (n_steps, 1))
    load, wb, ws, wh = S["load"], S["wb"], S["ws"], S["wh"]

    def walk(scale):
        return np.cumsum(rng.normal(0, scale, (n_steps, M)), axis=0).astype(np.float32)

    fxv, fxc = S["fxv"], S["fxc"]
    vib = (1.2 + 0.4 * load + 6.0 * wb ** 2 + 0.8 * ws ** 1.5 + load * fxv
           + rng.normal(0, 0.45, (n_steps, M)) + walk(0.003))
    temp = amb + 12 * load + 15 * ws + 4 * wb + 3 * wh + 0.3 * fxc * load + rng.normal(0, 2.0, (n_steps, M)) + walk(0.01)
    cur = 4 + 18 * load * (1 + 0.6 * ws) + fxc * load + rng.normal(0, 1.5, (n_steps, M))
    hyd = 120 - 25 * wh ** 1.5 - 3 * load + rng.normal(0, 4.0, (n_steps, M)) + walk(0.01)
    pwr = 2 + 22 * load * (1 + 0.3 * ws) + rng.normal(0, 0.8, (n_steps, M))
    idx = pd.date_range(t0, periods=n_steps, freq=f"{int(dt)}min")
    mids = [m.id for m in machines]
    status_name = np.array(["idle", "run", "down", "pm"])

    def long(arr):
        return np.asarray(arr).reshape(-1)

    telemetry = pd.DataFrame({
        "ts": np.repeat(idx.values, M), "machine_id": np.tile(mids, n_steps),
        "status": status_name[long(S["status"]).astype(int)], "load": long(load),
        "vibration_rms_mm_s": long(vib).round(3), "temperature_c": long(temp).round(2),
        "spindle_current_a": long(cur).round(2), "hydraulic_bar": long(hyd).round(2), "power_kw": long(pwr).round(2),
    })
    drop = rng.random(len(telemetry)) < 0.002  # sensor dropouts (in clean data too: they are real)
    telemetry.loc[drop, ["vibration_rms_mm_s", "temperature_c"]] = np.nan
    health = pd.DataFrame({"ts": telemetry["ts"], "machine_id": telemetry["machine_id"],
                           "wear_ratio_bearing": long(wb), "wear_ratio_spindle": long(ws),
                           "wear_ratio_hydraulic": long(wh)})

    machines_df = pd.DataFrame([{"machine_id": m.id, "work_center": m.wc, "speed_factor": m.speed,
                                 "cost_per_h": round(m.cost_h, 2)} for m in machines])
    routings = pd.DataFrame([{"product": p, "seq": i + 1, "work_center": wc, "setup_min": s, "per_unit_min": pu,
                              "material_cost_per_unit": MATERIAL[p]} for p, r in PRODUCTS.items()
                             for i, (wc, pu, s) in enumerate(r)])
    wo_df = pd.DataFrame([{k: v for k, v in w.items() if not k.startswith("_") and k not in ("work",)} for w in wos])
    ord_df = pd.DataFrame(orders)
    maint_df = pd.DataFrame(maint)
    tables = {
        "machines": machines_df, "routings": routings, "telemetry": telemetry,
        "events": pd.DataFrame(events, columns=["ts", "machine_id", "code", "severity", "message"]),
        "maintenance": maint_df.drop(columns=["_mode"]) if len(maint_df) else maint_df,
        "orders": ord_df, "work_orders": wo_df,
        "rfqs": pd.DataFrame(rfqs),
    }
    truth = {
        "machines_truth": pd.DataFrame(truth_m), "health": health,
        "failures": pd.DataFrame(fails, columns=["ts", "machine_id", "mode", "wear_ratio"]),
        "rfq_truth": pd.DataFrame(rfq_truth),
        "maintenance_truth": maint_df[["start_ts", "machine_id", "type", "_mode"]].rename(columns={"_mode": "true_mode"})
        if len(maint_df) else maint_df,
    }
    params = {"seed": cfg.seed, "config": cfg.model_dump(), "modes": MODES, "mode_mean_life_h": MODE_LIFE_H,
              "pm_restore_factor": dict(zip(MODES, PM_RESTORE.tolist(), strict=True)),
              "gamma_noise": g, "customer_lead_sensitivity_per_100h": cust_lambda,
              "customer_wtp_log_mu": cust_wtp_mu, "historical_markup": cust_markup,
              "competitor_log_mu": comp_mu, "competitor_log_sd": comp_sd,
              "win_rule": "won iff quoted_price <= wtp and price*(1+lam*lead/100) <= comp*(1+lam*comp_lead/100)",
              "sensor_model": {
                  "vibration_rms_mm_s": "1.2 + 0.4 load + 6.0 wb^2 + 0.8 ws^1.5 + load*job_fx_v + N(0,.45) + drift",
                  "temperature_c": "ambient + 12 load + 15 ws + 4 wb + 3 wh + 0.3 job_fx_c load + N(0,2) + drift",
                  "spindle_current_a": "4 + 18 load (1 + 0.6 ws) + job_fx_c load + N(0,1.5)",
                  "hydraulic_bar": "120 - 25 wh^1.5 - 3 load + N(0,4) + drift",
                  "job_fx": "per work order: fx_v ~ N(0,0.6), fx_c ~ N(0,3) (material / tooling confounders)",
                  "power_kw": "2 + 22 load (1 + 0.3 ws) + noise",
                  "where": "wb/ws/wh = wear / threshold per mode (ground_truth/health)"}}
    # ---- dirty copies ---------------------------------------------------------------------------
    log = DirtyLog()
    drng = np.random.default_rng(cfg.seed + 99)
    raw = {
        "telemetry": corrupt(telemetry, "telemetry", drng, cfg.dirty, log, id_cols=("machine_id",), ts_cols=(),
                             numeric_cols=("hydraulic_bar", "spindle_current_a"),
                             unit_cols={"temperature_c": "c_to_f", "hydraulic_bar": "bar_to_psi"},
                             sensor_cols=("vibration_rms_mm_s",), group_col="machine_id"),
        "work_orders": corrupt(wo_df, "work_orders", drng, cfg.dirty, log, id_cols=("machine_id",),
                               ts_cols=("start_ts", "end_ts")),
        "maintenance": corrupt(tables["maintenance"], "maintenance", drng, cfg.dirty, log, id_cols=("machine_id",),
                               ts_cols=("start_ts",)),
        "orders": corrupt(ord_df, "orders", drng, cfg.dirty, log, numeric_cols=("qty",)),
    }
    if write:
        for sub in ("clean", "raw", "ground_truth"):
            (out / sub).mkdir(parents=True, exist_ok=True)
        for name, df in tables.items():
            df.to_csv(out / "clean" / (f"{name}.csv.gz" if name == "telemetry" else f"{name}.csv"), index=False)
        for name, df in raw.items():
            df.to_csv(out / "raw" / (f"{name}.csv.gz" if name == "telemetry" else f"{name}.csv"), index=False)
        log.frame().to_csv(out / "ground_truth" / "dirty_log.csv", index=False)
        for name, df in truth.items():
            df.to_csv(out / "ground_truth" / (f"{name}.csv.gz" if name == "health" else f"{name}.csv"), index=False)
        (out / "ground_truth" / "params.json").write_text(json.dumps(params, indent=2, default=str))
        card = {"generator": "oos.datagen.factory_history", "seed": cfg.seed, "days": cfg.days, "machines": M,
                "step_min": dt, "rows": {k: len(v) for k, v in tables.items()},
                "failures": len(truth["failures"]), "rfq_win_rate": float(np.mean([r["won"] for r in rfqs])) if rfqs else None,
                "dirty_issues": len(log.rows),
                "note": "Synthetic data. All parameters are made up. See ground_truth/params.json."}
        (out / "datacard.json").write_text(json.dumps(card, indent=2))
    return {**tables, **{f"truth/{k}": v for k, v in truth.items()}, **{f"raw/{k}": v for k, v in raw.items()},
            "dirty_log": log.frame()}
