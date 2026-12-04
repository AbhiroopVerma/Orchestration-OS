"""Build the dashboard payload: real runs of both domains + replay logs + data-tab material.

Everything the page shows comes from here, so every number on the page is traceable to a run. Replay
logs are packed as little-endian 16-bit columns (base64) to keep the page light:

  AGV trip = (agv*2 + loaded, t_start, t_end, to_x, to_y), times in TSCALE units per minute from t=0.
  A trip's origin is the AGV's previous destination (initial positions are sent once).
"""

from __future__ import annotations

import base64
import math
import time
from typing import Any

import numpy as np

from ..kernel.orchestrator import Orchestrator, Recommendation
from ..kernel.pareto import profile_score

TSCALE = 4  # 15-second resolution; uint16 covers 273 h


def b64(arr, dtype) -> str:
    return base64.b64encode(np.ascontiguousarray(np.asarray(arr), dtype=dtype).tobytes()).decode()


def r(x, nd=3):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), nd)


# --------------------------------------------------------------------------------------------------
def eval_block(rec: Recommendation, domain, profiles, extra_raw: tuple[str, ...] = ()) -> dict[str, Any]:
    specs = {k.name: k for k in domain.kpis}
    rep = rec.report
    plans = []
    base = rep.plans[rec.incumbent_id].means()
    for p in rec.candidates:
        pe = rep.plans[p.id]
        vs = rec.violations[p.id]
        plans.append({
            "id": p.id, "source": p.source,
            "errors": [v.message for v in vs if v.severity == "error"],
            "warnings": [v.message for v in vs if v.severity == "warning"],
            "n_changed": p.meta.get("n_changed", 0), "solve_s": r(p.meta.get("solve_time_s"), 2),
            "predicted": {k: r(v, 2) for k, v in (p.meta.get("predicted") or {}).items()},
            "changes": domain.describe_changes(rec.state, rec.plan(rec.incumbent_id), p) if p.id != rec.incumbent_id else [],
            "kpis": {k: {"mean": r(s.mean), "lo": r(s.ci_low), "hi": r(s.ci_high), "worst": r(s.worst),
                         "d": r(s.diff_mean), "dlo": r(s.diff_ci_low), "dhi": r(s.diff_ci_high)}
                     for k, s in pe.kpis.items()},
            "p_better": r(pe.p_better, 3), "p_ci": [r(pe.p_better_ci[0], 3), r(pe.p_better_ci[1], 3)],
            "raw": {k: [r(x, 2) for x in pe.raw[k]] for k in (rep.primary, *extra_raw)},
            "scores": {pr.name: r(profile_score(pe.means(), base, pr, specs), 4) for pr in profiles},
            "pareto": p.id in rec.pareto,
            "extras": {k: v for k, v in p.extras.items() if k in ("holds", "charging", "pm")},
            "asg": [[a.task_id, a.sub_id, a.option, r(a.start, 1), r(a.end, 1)] for a in p.assignments],
            "twin_history": p.meta.get("twin_history"),
        })
    return {
        "primary": rep.primary, "n_seeds": len(rep.seeds), "incumbent": rec.incumbent_id,
        "recommended": rec.selection.recommended_id, "reason": rec.selection.reason,
        "needs_review": rec.selection.needs_review, "rejected": rec.selection.rejected,
        "explanation": rec.explanation.text, "profile": rec.profile, "timings": {k: r(v, 2) for k, v in rec.timings.items()},
        "kpis": [{"name": k.name, "unit": k.unit, "dir": k.direction, "label": k.description, "primary": k.primary,
                  "scale": k.scale} for k in domain.kpis],
        "profiles": [{"name": p.name, "weights": p.weights, "label": p.description} for p in profiles],
        "plans": plans,
    }


# --------------------------------------------------------------------------------------------------
def port_payload(seeds: int = 20, workers: int = 2, twin_rounds: int = 5, replay_plans: tuple[str, ...] = ("incumbent",),
                 replay_seed: int = 0) -> dict[str, Any]:
    from ..domains.port import PROFILES, PortDomain, deck_events, deck_scenario, rule_plan
    from ..domains.port.sim import PortSim

    t0 = time.perf_counter()
    st0 = deck_scenario()
    inc = rule_plan(st0, None, pid="incumbent")
    inc.source = "incumbent"
    dom = PortDomain(twin_rounds=twin_rounds, workers=workers)
    orch = Orchestrator(dom, PROFILES, n_seeds=seeds, workers=workers, solver="auto", time_limit=8)
    ev = deck_events()
    st, rec = orch.step(st0, inc, ev, profile="balanced")
    ev_block = eval_block(rec, dom, PROFILES, extra_raw=("wait_min", "qc_idle_h", "agv_empty_km"))

    # ---- state before / after the event ----
    def vessels(s):
        return {v.id: v for v in s.vessels}

    vb, va = vessels(st0), vessels(st)
    state = {
        "name": st.name, "clock0": st.clock0, "horizon_min": st.params.horizon_min,
        "quay_len": max(b.x + b.length_m / 2 for b in st.berths), "depot": list(st.depot),
        "berths": [{"id": b.id, "zone": b.zone, "x": b.x, "len": b.length_m, "depth": b.depth_m} for b in st.berths],
        "blocks": [{"id": y.id, "x": y.x, "y": y.y, "cap": y.capacity_teu, "util0": r(st0.block(y.id).util),
                    "util": r(y.util), "bg": r(y.bg_teu_per_h, 1), "asc": y.n_asc} for y in st.blocks],
        "qcs": [{"id": q.id, "zone": q.zone, "p12_0": r(st0.qc(q.id).p_fail(12.0)), "p12": r(q.p_fail(12.0)),
                 "age": r(q.age_h, 1)} for q in st.qcs],
        "vessels": [{"id": v.id, "name": v.name, "service": v.service, "len": v.length_m, "draft": v.draft_m,
                     "moves": v.moves, "disc": v.moves_discharge, "done": v.moves_done, "eta0": r(vb[v.id].eta, 1),
                     "eta": r(v.eta, 1), "sd": r(v.eta_sd_min, 1), "etd": r(v.etd, 1), "prio": v.priority,
                     "status": v.status, "berth": v.berth, "max_qc": v.max_qc, "export": v.export_block}
                    for v in va.values() if v.status != "done"],
        "battery0": [r(a.battery, 3) for a in st0.agvs], "battery": [r(a.battery, 3) for a in st.agvs],
        "n_agvs": len(st.agvs), "n_chargers": st.n_chargers,
        "events": [e.note for e in ev.params["events"]], "event_note": ev.note,
        "calibration": r(dom.last_calibration, 3),
    }

    # ---- replays: same seed (same world), different plans ----
    want = list(dict.fromkeys([*replay_plans, rec.selection.recommended_id]))
    replays = {}
    for pid in want:
        plan = rec.plan(pid)
        sim = PortSim(st, plan, replay_seed, agg=1, log=True)
        k = sim.run()
        replays[pid] = _port_replay(st, sim, k)
    return {"state": state, "eval": ev_block, "replays": replays, "replay_seed": replay_seed,
            "build_s": r(time.perf_counter() - t0, 1)}


def _port_replay(st, sim, kpis) -> dict[str, Any]:
    L = sim.logs
    agv_ids = [a.id for a in st.agvs]
    idx = {a: i for i, a in enumerate(agv_ids)}
    trips = sorted(L["agv_trips"], key=lambda d: d["t_start"])
    T = lambda t: np.clip(np.round((np.asarray(t) - st.now) * TSCALE), 0, 65535)  # noqa: E731
    a = np.array([idx[d["agv"]] * 2 + (1 if d["loaded"] else 0) for d in trips])
    ts = T([d["t_start"] for d in trips])
    te = T([d["t_end"] for d in trips])
    tx = np.clip(np.round([d["to_x"] for d in trips]), 0, 65535)
    ty = np.clip(np.round([d["to_y"] for d in trips]), 0, 65535)
    ch = sorted(L["charging"], key=lambda d: d["t_start"])
    # crane activity: moves per (qc, 5-min bucket, berth)
    qcs = [q.id for q in st.qcs]
    qidx = {q: i for i, q in enumerate(qcs)}
    bidx = {b.id: i for i, b in enumerate(st.berths)}
    vids = sorted({d["vessel"] for d in L["crane_moves"]} | set(sim.calls))
    vidx = {v: i for i, v in enumerate(vids)}
    qb: dict[tuple, int] = {}
    vb: dict[tuple, int] = {}
    for d in L["crane_moves"]:
        b = int((d["t_end"] - st.now) // 5)
        key = (qidx[d["qc"]], b, bidx[d["berth"]])
        qb[key] = qb.get(key, 0) + 1
        vb[(vidx[d["vessel"]], b)] = vb.get((vidx[d["vessel"]], b), 0) + 1
    qa = np.array(sorted([(q, b, be, n) for (q, b, be), n in qb.items()]), dtype=np.int64).reshape(-1, 4)
    va = np.array(sorted([(v, b, n) for (v, b), n in vb.items()]), dtype=np.int64).reshape(-1, 3)
    snaps = L["yard_snapshots"]
    blocks = [b.id for b in st.blocks]
    times = sorted({s["t"] for s in snaps})
    tpos = {t: i for i, t in enumerate(times)}
    U = np.zeros((len(times), len(blocks)))
    Q = np.zeros((len(times), len(blocks)))
    yi = {b: i for i, b in enumerate(blocks)}
    for s in snaps:
        U[tpos[s["t"]], yi[s["block"]]] = s["util"]
        Q[tpos[s["t"]], yi[s["block"]]] = s["asc_queue"]
    calls = []
    for vid, c in sim.calls.items():
        calls.append({"v": vid, "berth": c.berth, "cranes": c.cranes, "yard": c.yard, "arr": r(c.arrival - st.now, 1),
                      "start": r((c.berth_start or 0) - st.now, 1), "dep": r((c.depart or 0) - st.now, 1),
                      "plan": r(c.planned_start - st.now, 1), "etd": r(c.v.etd - st.now, 1), "prio": c.v.priority,
                      "moves": c.v.moves, "done0": c.v.moves_done, "len": c.v.length_m, "vi": vidx[vid]})
    end = max([c["dep"] or 0 for c in calls] + [float(te.max()) / TSCALE if len(te) else 0])
    return {
        "end": r(end, 1), "tscale": TSCALE, "kpis": {k: r(v, 3) for k, v in kpis.items()},
        "agv_ids": agv_ids, "agv0": [[round(a.x), round(a.y)] for a in st.agvs],
        "trips": {"n": len(trips), "a": b64(a, "<u2"), "ts": b64(ts, "<u2"), "te": b64(te, "<u2"),
                  "x": b64(tx, "<u2"), "y": b64(ty, "<u2")},
        "charging": [[idx[d["agv"]], r(d["t_start"] - st.now, 1), r(d["t_end"] - st.now, 1)] for d in ch],
        "qc_ids": qcs, "qc_moves": qa.tolist(), "vessel_ids": vids, "vessel_moves": va.tolist(),
        "yard_t": [r(t - st.now, 1) for t in times], "yard_util": np.round(U, 4).tolist(), "yard_q": Q.astype(int).tolist(),
        "failures": [[r(d["t"] - st.now, 1), d["qc"], d["vessel"], d["repair_min"]] for d in L["qc_failures"]],
        "calls": calls,
    }


# --------------------------------------------------------------------------------------------------
def factory_payload(seeds: int = 30, workers: int = 2, replay_seed: int = 0) -> dict[str, Any]:
    from ..domains.factory import (
        PROFILES,
        FactoryDomain,
        dispatch_plan,
        first_build_events,
        first_build_scenario,
        quote_menu,
        sample_rfq,
    )
    from ..domains.factory.quote import dominated
    from ..domains.factory.sim import FactorySim

    t0 = time.perf_counter()
    st0 = first_build_scenario()
    inc = dispatch_plan(st0, None, "fifo", pid="incumbent")
    inc.source = "incumbent"
    dom = FactoryDomain(workers=workers)
    orch = Orchestrator(dom, PROFILES, n_seeds=seeds, workers=workers, solver="auto", time_limit=6)
    ev = first_build_events()
    st, rec = orch.step(st0, inc, ev, profile="balanced")
    ev_block = eval_block(rec, dom, PROFILES, extra_raw=("total_cost", "failures"))
    plans_detail = {}
    for p in rec.candidates:
        plans_detail[p.id] = {
            "ops": [[a.task_id, a.sub_id, a.option["machine"], r(a.start, 1), r(a.end, 1)] for a in p.assignments],
            "pm": [[d["machine"], r(d["start"], 1), r(d["end"], 1)] for d in p.extras.get("pm", [])],
        }
    replays = {}
    for pid in dict.fromkeys(["incumbent", rec.selection.recommended_id]):
        sim = FactorySim(st, rec.plan(pid), replay_seed, log=True)
        k = sim.run()
        replays[pid] = {"segments": [[m, kind, r(s, 1), r(e, 1), oid] for m, kind, s, e, oid in sim.segments],
                        "finish": {j.id: r(sim.finish.get(j.ops[-1].id), 1) for j in sim.jobs.values()},
                        "kpis": {kk: r(v, 3) for kk, v in k.items()}}
    menu = quote_menu(dom, st, rec.recommended, sample_rfq(), n_seeds=20, workers=workers, expedite_fracs=(0.6, 0.35))
    dom_idx = dominated(menu)
    quotes = [{"option": q.facts["option"], "lead": q.lead_time_h, "q": {k: r(v, 1) for k, v in q.completion_quantiles_h.items()},
               "direct": r(q.direct_cost, 0), "disp": r(q.displacement_cost, 0), "disp_ci": [r(x, 0) for x in q.displacement_ci],
               "price": r(q.price, 0), "floor": r(q.floor, 0), "ceiling": r(q.ceiling, 0), "dominated": i in dom_idx,
               "text": q.text} for i, q in enumerate(menu)]
    state = {
        "name": st.name, "clock0": st.clock0, "event_note": ev.note, "events": [e.note for e in ev.params["events"]],
        "machines": [{"id": m.id, "wc": m.work_center, "p24_0": r(st0.machine(m.id).p_fail(24.0)), "p24": r(m.p_fail(24.0)),
                      "age": r(m.age_h, 1), "scale": r(m.weibull_scale_h, 1), "pm_min": m.pm_duration_min,
                      "fail_cost": r(m.failure_cost, 0)} for m in st.machines],
        "jobs": [{"id": j.id, "customer": j.customer, "product": j.product, "qty": j.qty, "release": r(j.release, 1),
                  "due0": r(st0.job(j.id).due, 1), "due": r(j.due, 1), "weight": j.weight,
                  "ops": [[o.id, o.durations] for o in j.ops], "done": j.ops_done,
                  "running": list(j.in_progress) if j.in_progress else None} for j in st.jobs],
    }
    return {"state": state, "eval": ev_block, "plans": plans_detail, "replays": replays, "quotes": quotes,
            "build_s": r(time.perf_counter() - t0, 1)}


# --------------------------------------------------------------------------------------------------
def data_payload(seed: int = 0) -> dict[str, Any]:
    import pandas as pd
    from scipy.stats import spearmanr

    from ..datagen.factory_history import PRESETS, FactoryHistoryConfig
    from ..datagen.factory_history import generate as gen_f
    from ..datagen.port_history import PortHistoryConfig
    from ..datagen.port_history import generate as gen_p
    from ..kernel.dataquality import check_telemetry, score

    t0 = time.perf_counter()
    d = gen_f(FactoryHistoryConfig(**PRESETS["small"], seed=seed), "/tmp/_oos_unused", write=False)
    tel, health, fails = d["telemetry"], d["truth/health"], d["truth/failures"]
    # machine with most failures -> hourly series with hidden wear overlay
    mid = fails["machine_id"].value_counts().index[0] if len(fails) else tel["machine_id"].iloc[0]
    tm = tel[tel.machine_id == mid].merge(health[health.machine_id == mid], on=["ts", "machine_id"])
    tm = tm.set_index("ts")
    cols = ["vibration_rms_mm_s", "temperature_c", "spindle_current_a", "hydraulic_bar", "load",
            "wear_ratio_bearing", "wear_ratio_spindle", "wear_ratio_hydraulic"]
    hourly = tm[cols].resample("1h").mean()
    t_start = hourly.index[0]
    hrs = ((hourly.index - t_start).total_seconds() / 3600).round(2).tolist()
    series = {c: [r(x, 3) for x in hourly[c].tolist()] for c in cols}
    maint = d["maintenance"]
    ev = d["events"]

    def h(ts):
        return r((pd.Timestamp(ts) - t_start).total_seconds() / 3600, 2)

    markers = {
        "failures": [[h(f.ts), f["mode"]] for _, f in fails[fails.machine_id == mid].iterrows()],
        "pm": [[h(x.start_ts), h(x.end_ts)] for _, x in maint[(maint.machine_id == mid) & (maint.type == "PM")].iterrows()],
        "cm": [[h(x.start_ts), h(x.end_ts), x.note] for _, x in maint[(maint.machine_id == mid) & (maint.type == "CM")].iterrows()],
        "warnings": [[h(x.ts), x.code] for _, x in ev[(ev.machine_id == mid) & (ev.severity == "warning")].iterrows()],
    }
    run = tel[tel.status == "run"].merge(health, on=["ts", "machine_id"]).dropna()
    sensors = ["vibration_rms_mm_s", "temperature_c", "spindle_current_a", "hydraulic_bar"]
    corr = {s: {m: r(spearmanr(run[s], run[f"wear_ratio_{m}"]).statistic, 2) for m in ("bearing", "spindle", "hydraulic")}
            for s in sensors}
    rep = check_telemetry(d["raw/telemetry"], set(d["machines"].machine_id))
    dq = score(rep, d["dirty_log"], "telemetry").round(3).to_dict(orient="records")
    rf = d["rfqs"].merge(d["truth/rfq_truth"], on="rfq_id")
    rf["ratio"] = rf.quoted_price / rf.est_cost
    bins = np.arange(1.05, 1.66, 0.05)
    rf["bin"] = pd.cut(rf.ratio, bins)
    win = rf.groupby("bin", observed=True).agg(n=("won", "size"), win=("won", "mean"),
                                                over_budget=("wtp", lambda w: 0)).reset_index()
    win_curve = [[r(b.mid, 3), int(n), r(w, 3)] for b, n, w in zip(win["bin"], win["n"], win["win"], strict=True)]
    ml = {}
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import roc_auc_score
        from sklearn.model_selection import cross_val_score

        X, y = [], []
        for _, f in fails.iterrows():
            w = tel[(tel.machine_id == f.machine_id) & (tel.ts > f.ts - pd.Timedelta(hours=6)) & (tel.ts <= f.ts)
                    & (tel.status == "run")]
            if len(w) >= 3:
                X.append([w[s].mean() for s in sensors] + [w[s].max() for s in sensors])
                y.append(f["mode"])
        if len(set(y)) >= 2 and min(pd.Series(y).value_counts()) >= 2:
            k = min(5, int(pd.Series(y).value_counts().min()))
            acc = cross_val_score(RandomForestClassifier(200, random_state=0), np.nan_to_num(np.array(X)), np.array(y), cv=k).mean()
            ml["mode_acc"] = r(acc, 3)
            ml["mode_base"] = r(pd.Series(y).value_counts(normalize=True).iloc[0], 3)
            ml["n_fail"] = len(y)
        Xr = np.c_[rf.ratio, rf.quoted_lead_h / 100]
        yr = rf.won.astype(int).to_numpy()
        cut = int(len(yr) * 0.7)
        lr = LogisticRegression().fit(Xr[:cut], yr[:cut])
        ml["win_auc"] = r(roc_auc_score(yr[cut:], lr.predict_proba(Xr[cut:])[:, 1]), 3)
    except Exception as e:  # sklearn missing: the page shows what is available
        ml["note"] = f"ML baselines skipped: {type(e).__name__}"
    # port history: ETA error by horizon, delay decomposition by service, a few AIS tracks
    ph = gen_p(PortHistoryConfig(days=60, seed=seed), "/tmp/_oos_unused", write=False)
    calls, upd, ais, dec = ph["vessel_calls"], ph["eta_updates"], ph["ais"], ph["truth/delay_decomposition"]
    u = upd.merge(calls[["call_id", "actual_arrival"]], on="call_id")
    u["err"] = (u.announced_eta - u.actual_arrival).dt.total_seconds() / 3600
    eta_err = [[int(hz), r(g.err.mean(), 2), r(g.err.std(), 2), r(g.err.quantile(0.1), 2), r(g.err.quantile(0.9), 2)]
               for hz, g in u.groupby("horizon_h")]
    dd = dec.merge(calls[["call_id", "service"]], on="call_id").groupby("service")[
        ["service_effect_h", "weather_h", "propagation_h", "noise_h", "total_delay_h"]].mean().round(2)
    decomp = [{"service": s, **{k: float(v) for k, v in row.items()}} for s, row in dd.iterrows()]
    tracks = []
    for cid in calls.groupby("approach").head(2).call_id.tolist():
        a = ais[ais.call_id == cid].iloc[::2]
        c = calls[calls.call_id == cid].iloc[0]
        tracks.append({"call": cid, "service": c.service, "approach": c.approach,
                       "lat": a.lat.round(3).tolist(), "lon": a.lon.round(3).tolist(), "sog": a.sog_kn.round(1).tolist()})
    return {
        "machine": mid, "hours": hrs, "series": series, "markers": markers, "corr": corr, "dq": dq,
        "dq_examples": d["dirty_log"][d["dirty_log"].table == "telemetry"].groupby("issue").head(2)
        .astype(str).to_dict(orient="records"),
        "win_curve": win_curve, "ml": ml, "rows": {k: int(len(v)) for k, v in d.items() if k in
                                                    ("telemetry", "events", "maintenance", "orders", "work_orders", "rfqs")},
        "n_fail_total": int(len(fails)), "fail_modes": fails["mode"].value_counts().to_dict(),
        "eta_err": eta_err, "decomp": decomp, "tracks": tracks, "n_calls": int(len(calls)),
        "build_s": r(time.perf_counter() - t0, 1),
    }
