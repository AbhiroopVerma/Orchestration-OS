"""Deterministic planning model for berth + crane-count + yard-block allocation (BACAP variant).

This is the optimiser's *view* of the terminal: aggregate rates, a 5-minute time grid, AGVs as a
capacity pool, yard blocks as stock capacities. The simulator (``sim.py``) is deliberately richer
(individual AGV trips, congestion, yard-crane queues, batteries, breakdowns), so the gap between the two
is measurable instead of hidden.

Three planners run on this model:
  * ``rule_plan``      FCFS by ETA, fixed crane count, nearest yard block, ignores AGVs (the "rule-based" baseline)
  * ``anneal``         simulated annealing over (sequence, option per vessel), serial schedule generation
  * ``cpsat.solve``    exact CP-SAT on the same option tables (optional dependency)

The ``isolated`` flag switches off AGV + yard coupling to reproduce the single-resource baseline.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from ...kernel.types import Assignment, Plan
from .model import TerminalState, Vessel

# planning terms -> KPI names (so profiles can weight both with one dict)
TERM_TO_KPI = {
    "tard_w": "tardiness_wmin",
    "wait": "wait_min",
    "agv_km": "agv_empty_km",
    "risk": "qc_failure_risk",
    "changes": "changes",
    "yard_peak": "yard_peak_util",
}
# materiality scales for the planning objective (same idea as KPISpec.scale)
TERM_SCALE = {"tard_w": 60.0, "wait": 60.0, "agv_km": 50.0, "risk": 0.1, "changes": 1.0, "yard_peak": 0.05,
              "agv_over": 20.0}


def free_flow_cycle_min(d_m: float, p) -> float:
    """AGV round trip for one move with no congestion: drive there and back, one yard-crane cycle, handovers."""
    return 2 * d_m / p.agv_speed_mps / 60.0 + 60.0 / 22.0 + 2 * p.agv_handover_min


@dataclass(frozen=True)
class Option:
    vessel: str
    berth: str
    zone: str
    cranes: int
    yard: str
    dur: int  # slots (incl. mooring/unmooring)
    dur_min: float
    agv_per_crane: int
    agv_demand: int
    import_teu: float
    agv_km: float
    risk: float  # expected QC failures during the call (Weibull hazard x crane-hours)
    agv_level: float = 1.0  # share of the AGVs the cranes need; < 1 means AGV-limited, longer call
    export_block: str = ""
    asc_imp: int = 0  # yard-crane load on the import block (moves/h, averaged over the call)
    asc_exp: int = 0  # yard-crane load on the export block

    @property
    def key(self) -> tuple:
        return (self.berth, self.cranes, self.yard, self.agv_level)

    def as_dict(self) -> dict:
        return {"berth": self.berth, "cranes": self.cranes, "yard": self.yard, "agv_level": self.agv_level}


@dataclass
class Schedule:
    placed: dict[str, tuple[Option, int]]  # vessel -> (option, start slot)
    terms: dict[str, float]
    infeasible: list[str]
    agv_profile: np.ndarray
    cost: float = math.inf


@dataclass
class PlanningConfig:
    use_agv: bool = True
    agv_hard: bool = False  # False: AGV overload is a soft cost (AGV-hours over capacity), cranes slow down
    agv_over_weight: float = 0.5
    use_yard: bool = True
    holds: tuple[str, ...] = ()  # QCs pulled for inspection at t=now
    eta_buffer_z: float = 0.0  # plan with ETA + z * sd (robustness knob)
    yard_candidates: int = 4  # nearest blocks per berth considered
    crane_choices: tuple[int, ...] | None = None  # None -> min_qc..max_qc
    fixed_cranes: int | None = None
    nearest_yard_only: bool = False
    freeze_min: float = 30.0
    start_tol_min: float = 30.0
    agv_levels: tuple[float, ...] = (1.0, 0.75, 0.5)
    extra: dict = field(default_factory=dict)


class PortPlanningModel:
    def __init__(self, st: TerminalState, incumbent: Plan | None, cfg: PlanningConfig | None = None):
        self.st, self.cfg, self.p = st, cfg or PlanningConfig(), st.params
        p = self.p
        self.dt = p.dt_min
        self.T = int(math.ceil((p.sim_cap_min + 2 * 24 * 60) / self.dt))  # grid longer than the sim cap
        self.now = st.now
        self.inc = incumbent.by_key() if incumbent else {}
        self.vessels: list[Vessel] = [v for v in st.vessels if v.status != "done"]
        self.vmap = {v.id: v for v in self.vessels}
        self._capacities()
        self.opts: dict[str, list[Option]] = {}
        self.fixed: dict[str, tuple[Option, int]] = {}
        for v in self.vessels:
            self.opts[v.id] = self._options(v)
        self._freeze()
        self.opt_index = {vid: {o.key: o for o in os_} for vid, os_ in self.opts.items()}

    # ---------------------------------------------------------------------------------------------
    def slot(self, t: float) -> int:
        return max(0, int(math.ceil((t - self.now) / self.dt - 1e-9)))

    def _capacities(self):
        st, p, T = self.st, self.p, self.T
        self.qc_cap: dict[str, np.ndarray] = {}
        for z in st.zones:
            cap = np.zeros(T, dtype=np.int32)
            for q in st.zone_qcs(z):
                avail = np.ones(T, dtype=bool)
                if q.down_until is not None and q.down_until > self.now:
                    avail[: self.slot(q.down_until)] = False
                if q.id in self.cfg.holds:
                    avail[: self.slot(self.now + q.inspection_min)] = False
                cap += avail
            self.qc_cap[z] = cap
        fleet = len(st.agvs)
        reserve = np.full(T, int(round(p.charging_reserve_frac * fleet)), dtype=np.int32)
        low = sum(a.battery < p.battery_low + 0.1 for a in st.agvs)  # must charge soon
        reserve[: self.slot(self.now + 90)] += low // 2
        self.agv_cap = fleet - reserve
        tgrid = np.arange(T) * self.dt / 60.0
        self.yard_cap = {
            b.id: (b.capacity_teu * p.yard_max_util - b.occupancy_teu - np.maximum(0, b.bg_teu_per_h) * tgrid)
            for b in st.blocks
        }
        # zone hazard (per crane-hour) of currently usable cranes, after holds renew held cranes
        self.zone_hazard = {}
        for z in st.zones:
            hs = [0.0 if q.id in self.cfg.holds else q.hazard_per_h() for q in st.zone_qcs(z)]
            self.zone_hazard[z] = float(np.mean(hs)) if hs else 0.0
        self.zone_rate = {z: float(np.mean([q.rate_mph for q in st.zone_qcs(z)])) for z in st.zones}
        # yard-crane throughput per block (moves/h); 85% usable before queues explode
        self.asc_cap = {b.id: np.full(T, int(b.n_asc * b.asc_mph * 0.85), dtype=np.int32) for b in st.blocks}

    def _agv_cycle_min(self, d_m: float) -> float:
        p = self.p
        return free_flow_cycle_min(d_m, p) * p.plan_agv_cycle_factor

    def _options(self, v: Vessel) -> list[Option]:
        st, p, cfg = self.st, self.p, self.cfg
        levels = cfg.agv_levels if cfg.use_agv else (1.0,)
        out = []
        berths = [st.berth(v.berth)] if v.status == "berthed" else [b for b in st.berths if st.compatible(v, b)]
        for b in berths:
            zsize = len(st.zone_qcs(b.zone))
            if cfg.fixed_cranes is not None:
                ks = [min(cfg.fixed_cranes, v.max_qc, zsize)]
            elif cfg.crane_choices is not None:
                ks = [k for k in cfg.crane_choices if p.min_qc <= k <= min(v.max_qc, zsize)]
            else:
                ks = list(range(p.min_qc, min(v.max_qc, zsize) + 1))
            if v.status == "berthed":
                ks = sorted(set(ks) | {v.cranes_now})
            blocks = sorted(st.blocks, key=lambda y: st.dist_berth_block(b.id, y.id))
            ys = blocks[:1] if cfg.nearest_yard_only else blocks[: cfg.yard_candidates]
            roomiest = max(st.blocks, key=lambda y: y.capacity_teu * p.yard_max_util - y.occupancy_teu)
            if not cfg.nearest_yard_only and roomiest not in ys:
                ys = [*ys, roomiest]  # always keep an escape block with the most spare capacity
            if v.status == "berthed" and v.yard_now:
                ys = [st.block(v.yard_now)]
            d_exp = st.dist_berth_block(b.id, v.export_block) if v.export_block else 500.0
            rate = self.zone_rate[b.zone]
            for k in ks:
                eff_rate = k * rate * (1 - p.qc_interference * (k - 1))
                qc_cycle = 60.0 / (rate * (1 - p.qc_interference * (k - 1)))
                for y in ys:
                    d_imp = st.dist_berth_block(b.id, y.id)
                    rem = v.moves_remaining
                    disc_rem = max(0, v.moves_discharge - v.moves_done)
                    load_rem = rem - disc_rem
                    work = rem / eff_rate * 60.0
                    fixed = p.unmooring_min + (0 if v.status == "berthed" else p.mooring_min)
                    cyc = (disc_rem * self._agv_cycle_min(d_imp) + load_rem * self._agv_cycle_min(d_exp)) / max(rem, 1)
                    apc = int(math.ceil(cyc / qc_cycle))
                    km = (disc_rem * 2 * d_imp + load_rem * 2 * d_exp) / 1000.0
                    risk = k * (work / 60.0) * self.zone_hazard[b.zone]  # per move, independent of AGV level
                    for lvl in levels:
                        dem = max(k, int(math.ceil(k * apc * lvl)))
                        real_lvl = min(1.0, dem / (k * apc))
                        dur_min = work / real_lvl + fixed  # AGV-limited cranes slow down proportionally
                        mph = rem / max(dur_min - fixed, 1e-6) * 60.0
                        a_imp = int(math.ceil(mph * disc_rem / max(rem, 1)))
                        a_exp = int(math.ceil(mph * load_rem / max(rem, 1)))
                        o = Option(v.id, b.id, b.zone, k, y.id, int(math.ceil(dur_min / self.dt)), dur_min,
                                   apc, dem, disc_rem * p.teu_per_move, km, risk, lvl,
                                   v.export_block or y.id, a_imp, a_exp)
                        if lvl == 1.0 or o.agv_demand < k * apc:
                            out.append(o)
        return out

    def _freeze(self):
        """Berthed vessels are fixed; incumbent tasks starting within the freeze window stay fixed
        unless new information (ETA later than planned start) makes the incumbent start impossible."""
        cfg = self.cfg
        for v in self.vessels:
            if v.status == "berthed":
                key = (v.berth, v.cranes_now, v.yard_now)
                cands = [o for o in self.opts[v.id] if (o.berth, o.cranes, o.yard) == key]
                lvl = None
                if v.id in self.inc:
                    lvl = self.inc[v.id].option.get("agv_level", 1.0)
                o = next((o for o in cands if o.agv_level == lvl), cands[0])
                self.fixed[v.id] = (o, 0)
                self.opts[v.id] = [o]
                continue
            a = self.inc.get(v.id)
            if a is None:
                continue
            if a.start < self.now + cfg.freeze_min and v.eta <= a.start + 1e-6:
                key = (a.option["berth"], a.option["cranes"], a.option["yard"], a.option.get("agv_level", 1.0))
                o = next((o for o in self.opts[v.id] if o.key == key), None)
                if o is not None:
                    self.fixed[v.id] = (o, self.slot(a.start))
                    self.opts[v.id] = [o]

    def est(self, v: Vessel) -> int:
        if v.status == "berthed":
            return 0
        return self.slot(max(self.now, v.eta + self.cfg.eta_buffer_z * v.eta_sd_min))

    # ---------------------------------------------------------------------------------------------
    def _fresh(self):
        self._asc = {y: c.copy() for y, c in self.asc_cap.items()}
        return (
            {b.id: np.ones(self.T, dtype=bool) for b in self.st.berths},
            {z: c.copy() for z, c in self.qc_cap.items()},
            self.agv_cap.copy(),
            {y: c.copy() for y, c in self.yard_cap.items()},
        )

    def _earliest(self, o: Option, est: int, bf, qr, ar, yr) -> int | None:
        T, d = self.T, o.dur
        gap = int(math.ceil(self.p.berth_gap_min / self.dt))
        if est + d > T:
            return None
        # berth must be free for the call plus the clearance gap after it (gaps before it are reserved by
        # the earlier call's own placement)
        bfree = bf[o.berth]
        bad_b = np.concatenate(([0], np.cumsum(~bfree)))
        ok = qr[o.zone] >= o.cranes
        if self.cfg.use_agv:
            if self.cfg.agv_hard:
                ok = ok & (ar >= o.agv_demand)
            if o.export_block == o.yard:
                ok = ok & (self._asc[o.yard] >= o.asc_imp + o.asc_exp)
            else:
                ok = ok & (self._asc[o.yard] >= o.asc_imp) & (self._asc[o.export_block] >= o.asc_exp)
        bad = np.concatenate(([0], np.cumsum(~ok)))
        ts = np.arange(est, T - d + 1)
        good = (bad[ts + d] - bad[ts]) == 0
        te = np.minimum(ts + d + gap, T)
        good &= (bad_b[te] - bad_b[ts]) == 0
        if self.cfg.use_yard and o.import_teu > 0:
            # imports accumulate over the call; require room from the end of the call onwards
            suf = np.minimum.accumulate(yr[o.yard][::-1])[::-1]
            good &= suf[np.minimum(ts + d, T - 1)] >= o.import_teu
        if not good.any():
            return None
        return int(ts[np.argmax(good)])

    def _place(self, o: Option, s: int, bf, qr, ar, yr):
        gap = int(math.ceil(self.p.berth_gap_min / self.dt))
        bf[o.berth][s : s + o.dur + gap] = False
        qr[o.zone][s : s + o.dur] -= o.cranes
        ar[s : s + o.dur] -= o.agv_demand
        self._asc[o.yard][s : s + o.dur] -= o.asc_imp
        self._asc[o.export_block][s : s + o.dur] -= o.asc_exp
        if o.import_teu > 0:  # linear ramp during the call, full import stock afterwards
            ramp = np.linspace(0.0, o.import_teu, o.dur, endpoint=False)
            e = min(s + o.dur, self.T)
            yr[o.yard][s:e] -= ramp[: e - s]
            yr[o.yard][e:] -= o.import_teu

    def schedule(self, order: list[str], choice: dict[str, Option], weights: dict[str, float] | None = None) -> Schedule:
        bf, qr, ar, yr = self._fresh()
        placed: dict[str, tuple[Option, int]] = {}
        infeasible = []
        for vid, (o, s) in self.fixed.items():
            self._place(o, s, bf, qr, ar, yr)
            placed[vid] = (o, s)
        for vid in order:
            if vid in self.fixed:
                continue
            o = choice[vid]
            s = self._earliest(o, self.est(self.vmap[vid]), bf, qr, ar, yr)
            if s is None:
                # relax coupling constraints rather than drop the vessel; flag it (big cost penalty)
                infeasible.append(vid)
                s = self._relaxed(o, self.est(self.vmap[vid]), bf, qr, ar, yr)
            self._place(o, s, bf, qr, ar, yr)
            placed[vid] = (o, s)
        sch = Schedule(placed, self._terms(placed, ar, yr), infeasible, (self.agv_cap - ar))
        sch.cost = self.cost(sch, weights or {})
        return sch

    def _relaxed(self, o: Option, est: int, bf, qr, ar, yr) -> int:
        """Fallback chain: drop yard check, then AGV check, then crane check; berth is never relaxed."""
        saved = (self.cfg.use_yard, self.cfg.use_agv)
        try:
            self.cfg.use_yard = False
            s = self._earliest(o, est, bf, qr, ar, yr)
            if s is None:
                self.cfg.use_agv = False
                s = self._earliest(o, est, bf, qr, ar, yr)
        finally:
            self.cfg.use_yard, self.cfg.use_agv = saved
        return s if s is not None else self._earliest_berth_only(o, est, bf)

    def _earliest_berth_only(self, o: Option, est: int, bf) -> int:
        free = bf[o.berth]
        bad = np.concatenate(([0], np.cumsum(~free)))
        d = o.dur + int(math.ceil(self.p.berth_gap_min / self.dt))
        ts = np.arange(est, max(est + 1, self.T - d + 1))
        ts = ts[ts + d <= self.T]
        good = (bad[ts + d] - bad[ts]) == 0
        return int(ts[np.argmax(good)]) if good.any() else max(0, self.T - d)

    def _terms(self, placed, ar, yr) -> dict[str, float]:
        tard = tmax = wait = km = risk = 0.0
        changes = 0
        for vid, (o, s) in placed.items():
            v = self.vmap[vid]
            start = self.now + s * self.dt
            end = start + o.dur_min
            t = max(0.0, end - v.etd)
            tard += v.priority * t
            tmax = max(tmax, t)
            if v.status != "berthed":
                wait += max(0.0, start - max(self.now, v.eta))
            km += o.agv_km
            risk += o.risk
            a = self.inc.get(vid)
            opt_changed = a is not None and (a.option.get("berth"), a.option.get("cranes"),
                                             a.option.get("yard")) != (o.berth, o.cranes, o.yard)
            if a is not None and v.status != "berthed" and (opt_changed or abs(a.start - start) > self.cfg.start_tol_min):
                changes += 1
        horizon_slots = self.slot(self.now + self.p.horizon_min)
        peak = 0.0
        for b in self.st.blocks:
            used = b.capacity_teu * self.p.yard_max_util - yr[b.id][:horizon_slots]
            peak = max(peak, float(used.max()) / b.capacity_teu)
        over = float(np.maximum(0, -ar[:horizon_slots]).sum()) * self.dt / 60.0  # AGV-hours short
        return {"tard_w": tard, "tard_max": tmax, "wait": wait, "agv_km": km, "risk": risk,
                "changes": float(changes), "yard_peak": peak, "agv_over": over,
                "agv_peak": float(((self.agv_cap - ar)[:horizon_slots]).max() / max(1, len(self.st.agvs)))}

    def set_reference(self, sch: Schedule) -> None:
        """Normalise each objective term by a reference schedule (e.g. the warm start), floored by
        TERM_SCALE, so the weights act on *relative* change and units never add (minutes vs km)."""
        self.ref = {t: max(abs(sch.terms.get(t, 0.0)), sc) for t, sc in TERM_SCALE.items()}

    def cost(self, sch: Schedule, weights: dict[str, float]) -> float:
        w = weights or {"tard_w": 1.0, "wait": 0.3}
        ref = getattr(self, "ref", TERM_SCALE)
        c = sum(wt * sch.terms[t] / ref[t] for t, wt in w.items() if t in sch.terms)
        if self.cfg.use_agv and not self.cfg.agv_hard:
            c += self.cfg.agv_over_weight * sch.terms.get("agv_over", 0.0) / TERM_SCALE["agv_over"]
        return c + 100.0 * len(sch.infeasible)

    # ---------------------------------------------------------------------------------------------
    def to_plan(self, sch: Schedule, pid: str, source: str, extras: dict | None = None, meta: dict | None = None) -> Plan:
        asg = []
        for vid, (o, s) in sorted(sch.placed.items(), key=lambda kv: (kv[1][1], kv[0])):
            start = self.now + s * self.dt  # slot = ceil(ETA) so start >= ETA; keeps grid gaps exact
            asg.append(Assignment(vid, o.as_dict(), round(start, 2), round(start + o.dur_min, 2)))
        ex = {"holds": list(self.cfg.holds), "charging": {"policy": "threshold"}}
        ex.update(extras or {})
        hs = self.slot(self.now + self.p.horizon_min)
        ex["agv_demand"] = {"dt": self.dt, "t0": self.now,
                            "profile": sch.agv_profile[:hs].astype(int).tolist(),  # AGVs committed per slot
                            "capacity": self.agv_cap[:hs].astype(int).tolist()}
        m = {"predicted": {k: round(v, 3) for k, v in sch.terms.items()}, "infeasible": sch.infeasible,
             "planning_cost": round(sch.cost, 4)}
        m.update(meta or {})
        return Plan(pid, source, asg, ex, m)

    def choice_from_plan(self, plan: Plan) -> tuple[list[str], dict[str, Option]] | None:
        """Map an existing plan onto this model's options (used for warm starts)."""
        by = plan.by_key()
        order = sorted(self.vmap, key=lambda vid: by[vid].start if vid in by else self.vmap[vid].eta)
        choice = {}
        for vid in self.vmap:
            a = by.get(vid)
            o = None
            if a is not None:
                o = self.opt_index[vid].get((a.option.get("berth"), a.option.get("cranes"), a.option.get("yard"),
                                             a.option.get("agv_level", 1.0)))
            choice[vid] = o or self.default_option(vid)
        return order, choice

    def default_option(self, vid: str) -> Option:
        v = self.vmap[vid]
        std = min(4, v.max_qc)
        os_ = self.opts[vid]
        return min(os_, key=lambda o: (abs(o.cranes - std), -o.agv_level, self.st.dist_berth_block(o.berth, o.yard),
                                       o.berth))


# =================================================================================================
def rule_plan(st: TerminalState, incumbent: Plan | None = None, pid: str = "rule", std_cranes: int = 4,
              freeze_min: float = 30.0) -> Plan:
    """FCFS by ETA; each vessel to the compatible berth that finishes it earliest with a fixed crane count
    and the nearest yard block that still has space. AGV coupling is ignored (that is the point of this
    baseline): it never trades crane count or yard distance against AGV load."""
    t0 = time.perf_counter()
    m = PortPlanningModel(st, incumbent, PlanningConfig(use_agv=False, use_yard=True, fixed_cranes=std_cranes,
                                                        freeze_min=freeze_min))
    bf, qr, ar, yr = m._fresh()
    placed = {}
    infeasible = []
    for vid, (o, s) in m.fixed.items():
        m._place(o, s, bf, qr, ar, yr)
        placed[vid] = (o, s)
    for v in sorted(m.vessels, key=lambda v: (v.eta, v.id)):
        if v.id in m.fixed:
            continue
        best = None
        for o in m.opts[v.id]:
            s = m._earliest(o, m.est(v), bf, qr, ar, yr)
            if s is None:
                continue
            key = (s + o.dur, st.dist_berth_block(o.berth, o.yard))
            if best is None or key < best[2]:
                best = (o, s, key)
        if best is None:
            o = m.opts[v.id][0]
            infeasible.append(v.id)
            best = (o, m._relaxed(o, m.est(v), bf, qr, ar, yr), None)
        m._place(best[0], best[1], bf, qr, ar, yr)
        placed[v.id] = (best[0], best[1])
    sch = Schedule(placed, m._terms(placed, ar, yr), infeasible, m.agv_cap - ar)
    sch.cost = m.cost(sch, {})
    return m.to_plan(sch, pid, "rule:fcfs", meta={"solve_time_s": round(time.perf_counter() - t0, 3)})


def anneal(model: PortPlanningModel, weights: dict[str, float], init: tuple[list[str], dict[str, Option]],
           iters: int = 3000, seed: int = 0, time_limit: float | None = None) -> Schedule:
    rng = np.random.default_rng(seed)
    order, choice = list(init[0]), dict(init[1])
    free = [vid for vid in order if vid not in model.fixed and len(model.opts[vid]) > 0]
    model.set_reference(model.schedule(order, choice, weights))
    cur = model.schedule(order, choice, weights)
    best = cur
    if not free:
        return best
    t_start = time.perf_counter()
    T0 = max(1e-3, 0.05 * cur.cost if math.isfinite(cur.cost) else 1.0)
    for it in range(iters):
        if time_limit and time.perf_counter() - t_start > time_limit:
            break
        temp = T0 * (0.001 ** (it / max(1, iters - 1)))
        new_order, new_choice = order, choice
        r = rng.random()
        vid = free[int(rng.integers(len(free)))]
        if r < 0.30 and len(free) > 1:  # swap two vessels in the sequence
            i, j = sorted(rng.choice(len(order), 2, replace=False))
            new_order = order.copy()
            new_order[i], new_order[j] = new_order[j], new_order[i]
        elif r < 0.50:  # change berth (keep cranes / AGV level if possible)
            o = choice[vid]
            alts = [x for x in model.opts[vid] if x.berth != o.berth and x.cranes == o.cranes
                    and x.agv_level == o.agv_level]
            if not alts:
                continue
            new_choice = dict(choice)
            new_choice[vid] = alts[int(rng.integers(len(alts)))]
        elif r < 0.65:  # AGV allocation level
            o = choice[vid]
            alts = [x for x in model.opts[vid] if (x.berth, x.cranes, x.yard) == (o.berth, o.cranes, o.yard)
                    and x.agv_level != o.agv_level]
            if not alts:
                continue
            new_choice = dict(choice)
            new_choice[vid] = alts[int(rng.integers(len(alts)))]
        elif r < 0.85:  # crane count +-1
            o = choice[vid]
            k = o.cranes + (1 if rng.random() < 0.5 else -1)
            alt = model.opt_index[vid].get((o.berth, k, o.yard, o.agv_level)) or model.opt_index[vid].get(
                (o.berth, k, o.yard, 1.0))
            if alt is None:
                continue
            new_choice = dict(choice)
            new_choice[vid] = alt
        else:  # change yard block
            o = choice[vid]
            alts = [x for x in model.opts[vid] if x.berth == o.berth and x.cranes == o.cranes and x.yard != o.yard
                    and x.agv_level == o.agv_level]
            if not alts:
                continue
            new_choice = dict(choice)
            new_choice[vid] = alts[int(rng.integers(len(alts)))]
        cand = model.schedule(new_order, new_choice, weights)
        dc = cand.cost - cur.cost
        if dc <= 0 or rng.random() < math.exp(-dc / max(temp, 1e-9)):
            order, choice, cur = new_order, new_choice, cand
            if cur.cost < best.cost - 1e-12:
                best = cur
    return best
