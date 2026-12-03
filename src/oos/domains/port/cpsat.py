"""Exact CP-SAT formulation of the port planning model (optional dependency: ``pip install ortools``).

Formulation (replaces the deck's time-indexed x(v,b,t) binaries):
  * one start variable S_v per vessel (slot units) and one presence literal per option
    o = (berth, cranes, yard), with ExactlyOne over options
  * optional fixed-size intervals sharing S_v:
      - per berth: NoOverlap over [S_v, S_v + dur + gap)
      - per QC zone: Cumulative(demand = cranes) <= zone size, with fixed blocker intervals for
        cranes that are down or held for inspection
      - AGV fleet: Cumulative(demand = cranes x AGVs-per-crane(berth, yard)) <= fleet, minus a charging
        reserve modelled as blockers. This is the cross-resource coupling: a far yard block needs more
        AGVs per crane.
      - per yard block: Cumulative over [S_v, H) with demand = import TEU <= remaining capacity, with
        background gate inflow as hourly step blockers
  * objective = profile-weighted, scale-normalised sum of priority-weighted tardiness, waiting,
    AGV km, crane risk and changes vs the incumbent (yard-peak is evaluated in simulation only)
  * warm start: AddHint from the incumbent; frozen vessels are fixed
"""

from __future__ import annotations

import math
import time

from .planning import TERM_SCALE, PortPlanningModel, Schedule

LAST: dict = {}  # diagnostics of the last solve (status, model validation, stats)


def available() -> bool:
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except Exception:
        return False
    return True


def solve(m: PortPlanningModel, weights: dict[str, float], incumbent=None, time_limit: float = 10.0,
          seed: int = 0, workers: int = 8, avoid: list[Schedule] | None = None, min_diff: int = 2,
          hint: Schedule | None = None) -> Schedule | None:
    """``hint``: a full solution (e.g. from the annealer) used as warm start; strongly recommended."""
    from ortools.sat.python import cp_model

    t0 = time.perf_counter()
    st, p, dt, H = m.st, m.p, m.dt, m.T
    md = cp_model.CpModel()
    gap = int(math.ceil(p.berth_gap_min / dt))
    SCALE = 1e5  # integer objective precision: per-minute coefficients must not round to zero
    inc = m.inc

    FIXED: set = set()  # interval objects that belong to frozen vessels
    berth_iv: dict[str, list] = {b.id: [] for b in st.berths}
    zone_iv: dict[str, list] = {z: [] for z in st.zones}
    zone_dem: dict[str, list] = {z: [] for z in st.zones}
    agv_iv, agv_dem = [], []
    asc_iv: dict[str, list] = {y.id: [] for y in st.blocks}
    asc_dem: dict[str, list] = {y.id: [] for y in st.blocks}
    yard_iv: dict[str, list] = {y.id: [] for y in st.blocks}
    yard_dem: dict[str, list] = {y.id: [] for y in st.blocks}
    obj = []
    S, P, OPTS, BOUNDS = {}, {}, {}, {}

    if not hasattr(m, "ref") and incumbent is not None:
        init = m.choice_from_plan(incumbent)
        m.set_reference(m.schedule(*init, weights))
    ref = getattr(m, "ref", TERM_SCALE)

    def wcoef(term: str) -> float:
        return weights.get(term, 0.0) / ref[term] * SCALE

    for v in m.vessels:
        vid = v.id
        if not m.opts.get(vid):
            continue
        if vid in m.fixed:
            o, s0 = m.fixed[vid]
            opts, lb, ub = [o], s0, s0
        else:
            opts = m.opts[vid]
            lb = m.est(v)
            ub = max(lb, H - min(o.dur for o in opts) - gap)
        Sv = md.NewIntVar(lb, ub, f"S_{vid}")
        S[vid], OPTS[vid] = Sv, opts
        BOUNDS[vid] = (lb, ub)
        lits = []
        for i, o in enumerate(opts):
            lit = md.NewBoolVar(f"p_{vid}_{i}")
            lits.append(lit)
            berth_iv[o.berth].append(md.NewOptionalFixedSizeIntervalVar(Sv, o.dur + gap, lit, f"b_{vid}_{i}"))
            iv = md.NewOptionalFixedSizeIntervalVar(Sv, o.dur, lit, f"w_{vid}_{i}")
            if vid in m.fixed:
                FIXED.add(iv)
                md.Add(lit == 1)
            zone_iv[o.zone].append(iv)
            zone_dem[o.zone].append(o.cranes)
            if m.cfg.use_agv:
                agv_iv.append(iv)
                agv_dem.append(o.agv_demand)
                for blk, d in ((o.yard, o.asc_imp), (o.export_block, o.asc_exp)):
                    if d > 0:
                        asc_iv[blk].append(iv)
                        asc_dem[blk].append(d)
            if m.cfg.use_yard and o.import_teu > 0:
                # import stock counted from the end of the call (matches the SGS model)
                yiv = md.NewOptionalIntervalVar(Sv + o.dur, H - Sv - o.dur, H, lit, f"y_{vid}_{i}")
                yard_iv[o.yard].append(yiv)
                if vid in m.fixed:
                    FIXED.add(yiv)
                yard_dem[o.yard].append(int(math.ceil(o.import_teu)))
            # linear option costs
            c = wcoef("agv_km") * o.agv_km + wcoef("risk") * o.risk
            if c:
                obj.append(int(round(c)) * lit)
        md.AddExactlyOne(lits)
        P[vid] = lits
        # tardiness (minutes): end = now + dt*S + sum(lit * dur_min)
        end_min = dt * Sv + sum(int(round(o.dur_min)) * lit for o, lit in zip(opts, lits, strict=True))
        due = int(math.floor(v.etd - m.now))
        tard = md.NewIntVar(0, H * dt + 10000, f"T_{vid}")
        md.Add(tard >= end_min - due)
        if wcoef("tard_w"):
            obj.append(int(round(wcoef("tard_w") * v.priority)) * tard)
        if v.status != "berthed" and wcoef("wait"):
            obj.append(int(round(wcoef("wait") * dt)) * Sv)  # constant offset dropped
        # stability vs incumbent
        a = inc.get(vid)
        if a is not None and vid not in m.fixed and wcoef("changes"):
            key = (a.option.get("berth"), a.option.get("cranes"), a.option.get("yard"))
            same = [lit for o, lit in zip(opts, lits, strict=True) if (o.berth, o.cranes, o.yard) == key]
            # first match is the 100% AGV-level variant (options are generated with level 1.0 first)
            chg = md.NewBoolVar(f"chg_{vid}")
            if same:
                md.Add(chg >= 1 - same[0])
                s_inc = int(round(a.start - m.now))
                tol = int(m.cfg.start_tol_min)
                big = H * dt + 10000
                md.Add(dt * Sv - s_inc <= tol + big * chg)
                md.Add(s_inc - dt * Sv <= tol + big * chg)
                if hint is None:  # the full annealer hint (below) supersedes this partial one
                    md.AddHint(same[0], 1)
                    md.AddHint(Sv, max(lb, min(ub, m.slot(a.start))))
            else:
                md.Add(chg == 1)
            obj.append(int(round(wcoef("changes"))) * chg)

    def cumulative(ivs, dem, cap, name):
        """Frozen calls are already happening: if their demand alone exceeds capacity, shrink their demand
        to fit (the overload is a fact of the current state, not a decision) so the model stays feasible."""
        fixed_total = sum(d for iv, d in zip(ivs, dem, strict=True) if iv in FIXED)
        if fixed_total > cap and fixed_total > 0:
            f = cap / fixed_total
            dem = [int(d * f) if iv in FIXED else d for iv, d in zip(ivs, dem, strict=True)]
        md.AddCumulative(ivs, dem, int(cap))

    for ivs in berth_iv.values():
        if ivs:
            md.AddNoOverlap(ivs)
    for z in st.zones:
        n = len(st.zone_qcs(z))
        ivs, dem = list(zone_iv[z]), list(zone_dem[z])
        for q in st.zone_qcs(z):
            until = None
            if q.id in m.cfg.holds:
                until = m.now + q.inspection_min
            elif q.down_until is not None and q.down_until > m.now:
                until = q.down_until
            if until is not None:
                L = max(1, m.slot(until))
                ivs.append(md.NewIntervalVar(0, L, L, f"down_{q.id}"))
                dem.append(1)
        if ivs:
            cumulative(ivs, dem, n, f"qc_{z}")
    if m.cfg.use_agv and agv_iv:
        fleet = len(st.agvs)
        base = int(round(p.charging_reserve_frac * fleet))
        ivs, dem = list(agv_iv), list(agv_dem)
        if base:
            ivs.append(md.NewIntervalVar(0, H, H, "agv_reserve"))
            dem.append(base)
        low = sum(a.battery < p.battery_low + 0.1 for a in st.agvs) // 2
        if low:
            L = max(1, m.slot(m.now + 90))
            ivs.append(md.NewIntervalVar(0, L, L, "agv_low"))
            dem.append(low)
        cumulative(ivs, dem, fleet, "agv")
    if m.cfg.use_agv:
        for y in st.blocks:
            if asc_iv[y.id]:
                cumulative(asc_iv[y.id], asc_dem[y.id], int(m.asc_cap[y.id][0]), f"asc_{y.id}")
    if m.cfg.use_yard:
        # time-varying capacity cap(t) = C0 - bg*t (bg < 0: trucks clear imports, room grows), modelled as a
        # constant capacity Cmax plus hourly blocker intervals of demand Cmax - cap(t_hour_start)
        step = max(1, int(60 // dt))
        for y in st.blocks:
            ivs, dem = list(yard_iv[y.id]), list(yard_dem[y.id])
            if not ivs:
                continue
            C0 = y.capacity_teu * p.yard_max_util - y.occupancy_teu
            T_h = H * dt / 60.0
            Cmax = C0 + max(0.0, -y.bg_teu_per_h) * T_h
            if Cmax <= 0:
                continue  # never any room: SGS fallback flags it and the validator reports it
            for k, s0 in enumerate(range(0, H, step)):
                cap_t = C0 - y.bg_teu_per_h * (s0 * dt / 60.0)
                d = int(math.ceil(Cmax - max(0.0, cap_t)))
                if d > 0:
                    e0 = min(H, s0 + step)
                    ivs.append(md.NewIntervalVar(s0, e0 - s0, e0, f"cap_{y.id}_{k}"))
                    dem.append(d)
            cumulative(ivs, dem, int(math.floor(Cmax)), f"yard_{y.id}")

    # diversity: differ from earlier solutions in at least min_diff vessels' options
    for prev in avoid or []:
        diffs = []
        for vid, lits in P.items():
            po = prev.placed.get(vid)
            if po is None or vid in m.fixed:
                continue
            same = [lit for o, lit in zip(OPTS[vid], lits, strict=True) if o == po[0]]
            if same:
                diffs.append(same[0].Not())
        if diffs:
            md.Add(sum(diffs) >= min(min_diff, len(diffs)))

    if hint is not None:
        for vid, lits in P.items():
            po = hint.placed.get(vid)
            if po is None:
                continue
            for o, lit in zip(OPTS[vid], lits, strict=True):
                md.AddHint(lit, 1 if o == po[0] else 0)
            lo, hi = BOUNDS[vid]
            md.AddHint(S[vid], int(min(max(po[1], lo), hi)))
    md.Minimize(sum(obj) if obj else 0)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.num_workers = int(workers)
    solver.parameters.random_seed = int(seed)
    status = solver.Solve(md)
    LAST.clear()
    LAST.update({"status": solver.StatusName(status), "validation": md.Validate(),
                 "wall_s": solver.WallTime()})
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None
    placed = {}
    for vid, lits in P.items():
        i = next(i for i, lit in enumerate(lits) if solver.BooleanValue(lit))
        placed[vid] = (OPTS[vid][i], int(solver.Value(S[vid])))
    bf, qr, ar, yr = m._fresh()
    for o, s in placed.values():
        m._place(o, s, bf, qr, ar, yr)
    sch = Schedule(placed, m._terms(placed, ar, yr), [], m.agv_cap - ar)
    sch.cost = m.cost(sch, weights)
    sch.terms["solver_status"] = 1.0 if status == cp_model.OPTIMAL else 0.0
    sch.terms["solve_time_s"] = time.perf_counter() - t0
    return sch
