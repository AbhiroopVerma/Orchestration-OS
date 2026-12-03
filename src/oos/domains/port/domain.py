"""PortDomain: wires the port pack into the kernel's ``Domain`` protocol."""

from __future__ import annotations

import time

import numpy as np

from ...kernel.simopt import twin_search
from ...kernel.types import Event, KPISpec, Plan, Profile, Violation, plan_diff
from . import cpsat
from .disruptions import apply_event
from .model import TerminalState
from .planning import TERM_TO_KPI, PlanningConfig, PortPlanningModel, anneal, rule_plan
from .sim import simulate
from .validator import validate

KPIS = [
    KPISpec("tardiness_wmin", "wmin", "min", "Priority-weighted departure lateness", primary=True, scale=60.0),
    KPISpec("tardiness_max_min", "min", "min", "Worst vessel lateness", scale=30.0),
    KPISpec("vessels_late", "vessels", "min", "Vessels departing late", scale=1.0),
    KPISpec("wait_min", "min", "min", "Total vessel waiting for berth", scale=60.0),
    KPISpec("turnaround_h", "h", "min", "Mean vessel turnaround", scale=1.0),
    KPISpec("makespan_h", "h", "min", "Time to clear all planned calls", scale=1.0),
    KPISpec("qc_idle_h", "crane-h", "min", "Crane time waiting for AGVs", scale=5.0),
    KPISpec("agv_empty_km", "km", "min", "AGV empty travel", scale=50.0),
    KPISpec("yard_peak_util", "frac", "min", "Peak yard block utilisation", scale=0.05),
    KPISpec("rehandles", "moves", "min", "Extra yard-crane work from congestion", scale=50.0),
    KPISpec("energy_mwh", "MWh", "min", "Energy use", scale=1.0),
    KPISpec("charge_peak_kw", "kW", "min", "Peak charging load", scale=300.0),
    KPISpec("qc_failures", "failures", "min", "Crane breakdowns", scale=1.0),
    KPISpec("qc_failure_risk", "exp. failures", "min", "Expected crane failures (hazard x use)", scale=0.1),
    KPISpec("changes", "tasks", "min", "Plan changes vs current plan", scale=10.0),
]
KPI_NAMES = [k.name for k in KPIS]

PROFILES = [
    Profile("balanced", {"tardiness_wmin": 1.0, "wait_min": 0.3, "agv_empty_km": 0.15, "yard_peak_util": 0.3,
                         "charge_peak_kw": 0.2, "qc_failure_risk": 0.3, "changes": 0.15},
            "Default: lateness first, then congestion, risk and stability"),
    Profile("throughput", {"tardiness_wmin": 1.0, "wait_min": 0.6, "changes": 0.05},
            "Vessel turnaround dominates"),
    Profile("stability", {"tardiness_wmin": 0.6, "changes": 1.0, "wait_min": 0.1},
            "Change as little as possible"),
    Profile("resilience", {"tardiness_wmin": 0.6, "qc_failure_risk": 0.8, "yard_peak_util": 0.5,
                           "charge_peak_kw": 0.4, "energy_mwh": 0.2},
            "Risk, yard and energy peaks first"),
]

KPI_TO_TERM = {v: k for k, v in TERM_TO_KPI.items()}


def planning_weights(profile: Profile) -> dict[str, float]:
    w = {KPI_TO_TERM[k]: v for k, v in profile.weights.items() if k in KPI_TO_TERM}
    w.setdefault("tard_w", 1.0)
    return w


class PortDomain:
    name = "port"
    kpis = KPIS
    option_keys = ("berth", "cranes", "yard")

    def __init__(self, agg: int = 1, sa_iters: int = 4000, seed: int = 0, hold_p_fail: float = 0.25,
                 auto_calibrate: bool = True, twin_rounds: int = 5, twin_batch: int = 4, twin_seeds: int = 4,
                 twin_profile: str = "balanced", workers: int | None = None):
        self.agg, self.sa_iters, self.seed, self.hold_p_fail = agg, sa_iters, seed, hold_p_fail
        self.auto_calibrate = auto_calibrate
        self.twin_rounds, self.twin_batch, self.twin_seeds = twin_rounds, twin_batch, twin_seeds
        self.twin_profile, self.workers = twin_profile, workers
        self.last_calibration: float | None = None
        self.last_twin_history: list[dict] = []

    def apply_event(self, state: TerminalState, event: Event) -> TerminalState:
        return apply_event(state, event)

    def validate(self, state: TerminalState, plan: Plan) -> list[Violation]:
        return validate(state, plan)

    def simulate(self, state: TerminalState, plan: Plan, seed: int) -> dict[str, float]:
        return simulate(state, plan, seed, agg=self.agg)

    # ---------------------------------------------------------------------------------------------
    def risky_cranes(self, st: TerminalState) -> list[str]:
        return [q.id for q in st.qcs if q.p_fail(12.0) > self.hold_p_fail and (q.down_until or 0) <= st.now]

    def calibrate(self, st: TerminalState, plan: Plan, seeds: int = 3) -> float:
        """Fit the planner's AGV-cycle factor to the twin: simulated AGV minutes per move divided by the
        free-flow cycle the planner assumes for the same plan. Returns the factor (clipped to [1, 2.5])."""
        from .planning import free_flow_cycle_min

        by = plan.by_key()
        num = den = 0.0
        for v in st.vessels:
            a = by.get(v.id)
            if a is None or v.status == "done":
                continue
            d_imp = st.dist_berth_block(a.option["berth"], a.option["yard"])
            d_exp = st.dist_berth_block(a.option["berth"], v.export_block) if v.export_block else d_imp
            disc = max(0, v.moves_discharge - v.moves_done)
            load = v.moves_remaining - disc
            num += disc * free_flow_cycle_min(d_imp, st.params) + load * free_flow_cycle_min(d_exp, st.params)
            den += v.moves_remaining
        planned = num / max(1.0, den)
        sim = sum(simulate(st, plan, s, agg=self.agg)["agv_cycle_min"] for s in range(seeds)) / seeds
        return float(min(2.5, max(1.0, sim / planned)))

    def _optimise(self, st, incumbent, profile: Profile, cfg: PlanningConfig, pid: str, solver: str,
                  time_limit: float, charging: str) -> Plan:
        t0 = time.perf_counter()
        m = PortPlanningModel(st, incumbent, cfg)
        w = planning_weights(profile)
        used = "sa"
        sch = None
        init = m.choice_from_plan(incumbent)
        sa = anneal(m, w, init, iters=self.sa_iters, seed=self.seed, time_limit=time_limit)
        sch = sa
        if solver in ("cpsat", "auto") and cpsat.available():
            cp = cpsat.solve(m, w, incumbent=incumbent, time_limit=time_limit, seed=self.seed, hint=sa)
            if cp is not None and cp.cost <= sa.cost:
                sch, used = cp, "cpsat"
        return m.to_plan(sch, pid, f"{used}:{profile.name}", extras={"charging": {"policy": charging}},
                         meta={"solve_time_s": round(time.perf_counter() - t0, 3), "profile": profile.name})

    def candidates(self, state: TerminalState, incumbent: Plan, profiles: list[Profile], *, solver: str = "auto",
                   time_limit: float = 10.0) -> list[Plan]:
        prof = {p.name: p for p in profiles}
        if self.auto_calibrate:
            factor = self.calibrate(state, incumbent)
            state = state.clone()
            state.params.plan_agv_cycle_factor = factor
            self.last_calibration = factor
        inc = incumbent.copy()
        inc.meta = {**inc.meta, "n_changed": 0}
        out = [inc]
        out.append(rule_plan(state, incumbent, pid="rule-fcfs"))
        iso = PlanningConfig(use_agv=False, use_yard=False, nearest_yard_only=True)
        out.append(self._optimise(state, incumbent, Profile("isolated", {"tardiness_wmin": 1.0, "wait_min": 0.3}),
                                  iso, "isolated-berth-qc", solver, time_limit, "threshold"))
        risky = tuple(self.risky_cranes(state))
        joint = PlanningConfig()
        hold = PlanningConfig(holds=risky)
        specs = [
            ("throughput", joint, "threshold", "joint-throughput"),
            ("balanced", joint, "lookahead", "joint-balanced+charging"),
            ("resilience", hold if risky else joint, "lookahead", "joint-resilience"),
        ]
        for pname, cfg, charging, pid in specs:
            if pname in prof:
                out.append(self._optimise(state, incumbent, prof[pname], cfg, pid, solver, time_limit, charging))
        for p in out:
            self._count_changes(incumbent, p)
        # twin-guided search from the incumbent: planner proposes, simulator judges (search seeds 1000+)
        if self.twin_rounds > 0 and self.twin_profile in prof:
            t0 = time.perf_counter()
            starts = [inc] + [p for p in out if p.id != inc.id and not any(
                v.severity == "error" for v in self.validate(state, p))]
            best, hist = twin_search(
                self, state, starts, None, prof[self.twin_profile],
                lambda st_, pl, rng, n: self.neighbors(st_, incumbent, pl, rng, n),
                rounds=self.twin_rounds, batch=self.twin_batch,
                search_seeds=[1000 + i for i in range(self.twin_seeds)], workers=self.workers, seed=self.seed,
            )
            self.last_twin_history = hist
            if best is not inc and best.source in ("twin-neighbour",):
                tw = best.copy(new_id=f"twin-{self.twin_profile}", source=f"twin:{self.twin_profile}")
                tw.meta.update({"solve_time_s": round(time.perf_counter() - t0, 2), "twin_history": hist})
                self._count_changes(incumbent, tw)
                out.append(tw)
        return out

    def _count_changes(self, incumbent: Plan, p: Plan) -> None:
        d = plan_diff(incumbent, p, self.option_keys, start_tol=30.0)
        extra = len(set(p.extras.get("holds", [])) ^ set(incumbent.extras.get("holds", [])))
        p.meta["n_changed"] = d["n_changed"] + extra

    # ---------------------------------------------------------------------------------------------
    def neighbors(self, st: TerminalState, incumbent: Plan, plan: Plan, rng: np.random.Generator, n: int) -> list[Plan]:
        """1-2 random moves from ``plan``, re-timed by the serial schedule generator. Moves: swap sequence,
        change berth, crane count +-1, yard block, toggle inspection hold on a risky crane, toggle charging."""
        risky = self.risky_cranes(st)
        models: dict[tuple, PortPlanningModel] = {}
        out = []
        for i in range(n):
            holds = set(plan.extras.get("holds", []))
            charging = plan.extras.get("charging", {}).get("policy", "threshold")
            n_moves = 1 + int(rng.random() < 0.4)
            pending = []
            for _ in range(n_moves):
                r = rng.random()
                if r < 0.08 and risky:
                    h = risky[int(rng.integers(len(risky)))]
                    holds ^= {h}
                elif r < 0.14:
                    charging = "lookahead" if charging == "threshold" else "threshold"
                else:
                    pending.append(r)
            key = tuple(sorted(holds))
            if key not in models:
                models[key] = PortPlanningModel(st, incumbent, PlanningConfig(use_agv=False, use_yard=True,
                                                                              agv_levels=(1.0,), holds=key))
            m = models[key]
            order, choice = m.choice_from_plan(plan)
            by = plan.by_key()
            order = sorted(order, key=lambda v: by[v].start if v in by else 1e9)
            free = [v for v in order if v not in m.fixed]
            for r in pending:
                if not free:
                    break
                vid = free[int(rng.integers(len(free)))]
                o = choice[vid]
                if r < 0.35 and len(free) > 1:
                    i1, i2 = order.index(vid), order.index(free[int(rng.integers(len(free)))])
                    order[i1], order[i2] = order[i2], order[i1]
                elif r < 0.60:
                    alts = [x for x in m.opts[vid] if x.berth != o.berth and x.cranes == o.cranes]
                    if alts:
                        choice[vid] = alts[int(rng.integers(len(alts)))]
                elif r < 0.85:
                    k = o.cranes + (1 if rng.random() < 0.5 else -1)
                    alt = m.opt_index[vid].get((o.berth, k, o.yard, 1.0))
                    if alt:
                        choice[vid] = alt
                else:
                    alts = [x for x in m.opts[vid] if x.berth == o.berth and x.cranes == o.cranes and x.yard != o.yard]
                    if alts:
                        choice[vid] = alts[int(rng.integers(len(alts)))]
            sch = m.schedule(order, choice)
            p = m.to_plan(sch, f"{plan.id}~{i}", "twin-neighbour", extras={"charging": {"policy": charging}})
            self._count_changes(incumbent, p)
            out.append(p)
        return out

    def describe_changes(self, state: TerminalState, incumbent: Plan, plan: Plan) -> list[str]:
        d = plan_diff(incumbent, plan, self.option_keys, start_tol=30.0)
        by_new, by_old = plan.by_key(), incumbent.by_key()
        lines = []
        for c in d["changed"]:
            v = state.vessel(c["task"])
            fr, to = c["from"], c["to"]
            parts = []
            if fr["berth"] != to["berth"]:
                parts.append(f"berth {fr['berth']} -> {to['berth']}")
            if fr["cranes"] != to["cranes"]:
                parts.append(f"cranes {fr['cranes']} -> {to['cranes']}")
            if fr["yard"] != to["yard"]:
                parts.append(f"yard {fr['yard']} -> {to['yard']}")
            a, b = by_new[c["task"]], by_old[c["task"]]
            when = "" if abs(a.start - b.start) < 1 else f"; start {state.clock(b.start)} -> {state.clock(a.start)}"
            lines.append(f"{v.id} {v.name}: " + ", ".join(parts) + when)
        for mv in d["moved"]:
            v = state.vessel(mv["task"])
            lines.append(f"{v.id} {v.name}: start {state.clock(by_old[mv['task']].start)} -> "
                         f"{state.clock(by_new[mv['task']].start)} ({mv['shift_min']:+.0f} min)")
        new_holds = sorted(set(plan.extras.get("holds", [])) - set(incumbent.extras.get("holds", [])))
        for h in new_holds:
            q = state.qc(h)
            lines.append(f"pull {h} for a {q.inspection_min:.0f}-min inspection (P(fail in 12h) {q.p_fail(12):.0%})")
        pol_new = plan.extras.get("charging", {}).get("policy")
        pol_old = incumbent.extras.get("charging", {}).get("policy", "threshold")
        if pol_new and pol_new != pol_old:
            lines.append(f"AGV charging policy {pol_old} -> {pol_new} (charge early in low-demand windows)")
        return lines
