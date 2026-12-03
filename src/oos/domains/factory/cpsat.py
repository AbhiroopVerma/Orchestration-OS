"""CP-SAT model for the flexible job shop with optional preventive maintenance (optional: ortools).

  * per operation: start var, one optional fixed-size interval per eligible machine, ExactlyOne
  * precedence inside each job; release dates; in-progress operations fixed
  * per machine NoOverlap over its operation intervals, its optional PM interval and any downtime
  * PM: optional interval per risky machine within [now, now + pm_window]
  * risk (linearised): an op on machine m costs dur_h x hazard_m x failure_cost unless it runs after
    PM on m (boolean ``aft`` with aft => PM present, aft => start >= PM end, aft <= op-on-m)
  * objective: lateness penalty (weight $/h) + risk + PM cost + changes vs incumbent (all in $-scaled ints)
"""

from __future__ import annotations

import math

from .planning import TERM_SCALE, FactoryPlanningModel, FSchedule


def available() -> bool:
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except Exception:
        return False
    return True


def solve(m: FactoryPlanningModel, weights: dict[str, float], time_limit: float = 10.0, seed: int = 0,
          workers: int = 8, pm_window_min: float = 48 * 60) -> FSchedule | None:
    from ortools.sat.python import cp_model

    st = m.st
    now = int(math.floor(m.now))
    md = cp_model.CpModel()
    H = now + int(sum(max(o.durations.values()) for o in m.ops.values())
                  + sum(mc.pm_duration_min for mc in st.machines) + pm_window_min + 24 * 60)
    w_t = weights.get("tard_cost", 1.0)
    w_r = weights.get("risk_cost", 1.0)
    w_p = weights.get("pm_cost", 1.0)
    w_c = weights.get("changes", 0.0) * TERM_SCALE["tard_cost"]  # changes expressed in $ equivalents
    MONEY = 100  # every $ term is multiplied by this before rounding to integers
    mint: dict[str, list] = {mc.id: [] for mc in st.machines}
    S, E, LIT = {}, {}, {}
    obj = []
    for mc in st.machines:
        if mc.down_until is not None and mc.down_until > m.now:
            L = int(math.ceil(mc.down_until)) - now
            mint[mc.id].append(md.NewIntervalVar(now, L, now + L, f"down_{mc.id}"))
    # PM intervals
    PM = {}
    for mid in m.cfg.pm_machines:
        mc = m.mmap[mid]
        d = int(math.ceil(mc.pm_duration_min))
        lit = md.NewBoolVar(f"pm_{mid}")
        s = md.NewIntVar(now, now + int(pm_window_min), f"pms_{mid}")
        mint[mid].append(md.NewOptionalFixedSizeIntervalVar(s, d, lit, f"pmi_{mid}"))
        PM[mid] = (lit, s, d)
        obj.append(int(round(MONEY * w_p * mc.pm_cost)) * lit)
    for j in m.jobs:
        prev_end = None
        for o in j.remaining_ops:
            if o.id in m.fixed:
                mid, s0, e0 = m.fixed[o.id]
                s0, e0 = int(math.floor(s0)), int(math.ceil(e0))
                mint[mid].append(md.NewIntervalVar(s0, e0 - s0, e0, f"fix_{o.id}"))
                S[o.id], E[o.id] = s0, e0
                LIT[o.id] = {mid: 1}
                prev_end = e0
                continue
            lb = max(now, int(math.ceil(j.release)))
            s = md.NewIntVar(lb, H, f"s_{o.id}")
            lits = {}
            for mid, dur in o.durations.items():
                lit = md.NewBoolVar(f"x_{o.id}_{mid}")
                d = int(math.ceil(dur))
                mint[mid].append(md.NewOptionalFixedSizeIntervalVar(s, d, lit, f"i_{o.id}_{mid}"))
                lits[mid] = lit
                mc = m.mmap[mid]
                eff = mc.failure_cost + mc.repair_mean_min / 60.0 * m.cfg.downtime_cost_per_h
                rc = int(round(MONEY * w_r * (d / 60.0) * mc.hazard_per_h() * eff))
                if mid in PM and rc:
                    aft = md.NewBoolVar(f"aft_{o.id}_{mid}")
                    plit, ps, pd = PM[mid]
                    md.AddImplication(aft, plit)
                    md.AddImplication(aft, lit)
                    md.Add(s >= ps + pd).OnlyEnforceIf(aft)
                    obj.append(rc * lit - rc * aft)
                elif rc:
                    obj.append(rc * lit)
            md.AddExactlyOne(lits.values())
            e = md.NewIntVar(lb, H + 10000, f"e_{o.id}")
            md.Add(e == s + sum(int(math.ceil(o.durations[mid])) * lit for mid, lit in lits.items()))
            if prev_end is not None:
                md.Add(s >= prev_end)
            S[o.id], E[o.id], LIT[o.id] = s, e, lits
            prev_end = e
            # stability vs incumbent: same machine
            a = m.inc.get(f"{j.id}/{o.id}")
            if a is not None and w_c and a.option.get("machine") in lits:
                obj.append(int(round(MONEY * w_c)) * (1 - lits[a.option["machine"]]))
                md.AddHint(lits[a.option["machine"]], 1)
        if not j.is_rfq and prev_end is not None:
            T = md.NewIntVar(0, H + 10000, f"T_{j.id}")
            md.Add(prev_end - int(math.floor(j.due)) <= T)
            obj.append(int(round(MONEY * w_t * j.weight / 60.0)) * T)  # $ per minute late
        elif j.is_rfq and prev_end is not None:
            obj.append(1 * prev_end)  # finish the RFQ job as early as the rest allows
    for ivs in mint.values():
        if ivs:
            md.AddNoOverlap(ivs)
    md.Minimize(sum(obj))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.num_workers = int(workers)
    solver.parameters.random_seed = int(seed)
    status = solver.Solve(md)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None
    ops_out = {}
    for oid in m.ops:
        lits = LIT[oid]
        if oid in m.fixed:
            ops_out[oid] = m.fixed[oid]
            continue
        mid = next(k for k, lit in lits.items() if solver.BooleanValue(lit))
        s = float(solver.Value(S[oid]))
        ops_out[oid] = (mid, s, s + m.ops[oid].durations[mid])
    pm_out = {}
    for mid, (lit, s, _d) in PM.items():
        if solver.BooleanValue(lit):
            pm_out[mid] = (float(solver.Value(s)), float(solver.Value(s)) + m.mmap[mid].pm_duration_min)
    job_end = {j.id: max(ops_out[o.id][2] for o in j.remaining_ops) for j in m.jobs}
    sch = FSchedule(ops_out, pm_out, m._terms(ops_out, pm_out, job_end), job_end)
    sch.cost = m.cost(sch, weights)
    return sch
