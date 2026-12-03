"""FactoryDomain: the factory pack behind the same kernel ``Domain`` protocol as the port."""

from __future__ import annotations

import time

import numpy as np

from ...kernel.simopt import twin_search
from ...kernel.types import Event, KPISpec, Plan, Profile, Violation, plan_diff
from . import cpsat
from .disruptions import apply_event
from .model import FactoryState
from .planning import PM_CHOICES, FactoryPlanningModel, FPlanningConfig, anneal, dispatch_plan
from .sim import simulate
from .validator import validate

KPIS = [
    KPISpec("tard_cost", "$", "min", "Lateness penalty on customer orders", primary=True, scale=200.0),
    KPISpec("late_jobs", "jobs", "min", "Orders delivered late", scale=1.0),
    KPISpec("max_late_h", "h", "min", "Worst order lateness", scale=4.0),
    KPISpec("makespan_h", "h", "min", "Time to finish all open orders", scale=4.0),
    KPISpec("mean_flow_h", "h", "min", "Mean order flow time", scale=4.0),
    KPISpec("failures", "breakdowns", "min", "Machine breakdowns", scale=0.5),
    KPISpec("unplanned_down_h", "h", "min", "Unplanned downtime", scale=2.0),
    KPISpec("pm_down_h", "h", "min", "Planned maintenance time", scale=2.0),
    KPISpec("utilisation", "frac", "max", "Machine utilisation", scale=0.05),
    KPISpec("total_cost", "$", "min", "Lateness + breakdown + PM cost", scale=300.0),
    KPISpec("changes", "ops", "min", "Plan changes vs current plan", scale=10.0),
]

PROFILES = [
    Profile("balanced", {"tard_cost": 1.0, "total_cost": 0.6, "failures": 0.2, "changes": 0.15},
            "Delivery first, then total cost incl. breakdown risk, then stability"),
    Profile("delivery", {"tard_cost": 1.0, "late_jobs": 0.5, "changes": 0.05}, "Customer promises dominate"),
    Profile("cost", {"total_cost": 1.0, "tard_cost": 0.3}, "Minimise total cost"),
    Profile("stability", {"tard_cost": 0.6, "changes": 1.0}, "Change as little as possible"),
]


def planning_weights(profile: Profile) -> dict[str, float]:
    w: dict[str, float] = {}
    for k, v in profile.weights.items():
        if k == "total_cost":
            for t in ("tard_cost", "risk_cost", "pm_cost"):
                w[t] = w.get(t, 0.0) + v
        elif k == "failures":
            w["risk_cost"] = w.get("risk_cost", 0.0) + v
        elif k in ("tard_cost", "changes", "late_jobs", "makespan_h"):
            w[k] = w.get(k, 0.0) + v
    w.setdefault("risk_cost", 0.3)
    w.setdefault("pm_cost", 0.3)
    return w


class FactoryDomain:
    name = "factory"
    kpis = KPIS
    option_keys = ("machine",)

    def __init__(self, sa_iters: int = 2500, seed: int = 0, twin_rounds: int = 10, twin_batch: int = 8,
                 twin_seeds: int = 6, twin_profile: str = "balanced", workers: int | None = None):
        self.sa_iters, self.seed = sa_iters, seed
        self.twin_rounds, self.twin_batch, self.twin_seeds = twin_rounds, twin_batch, twin_seeds
        self.twin_profile, self.workers = twin_profile, workers
        self.last_twin_history: list[dict] = []

    def apply_event(self, state: FactoryState, event: Event) -> FactoryState:
        return apply_event(state, event)

    def validate(self, state: FactoryState, plan: Plan) -> list[Violation]:
        return validate(state, plan)

    def simulate(self, state: FactoryState, plan: Plan, seed: int) -> dict[str, float]:
        return simulate(state, plan, seed)

    def risky(self, st: FactoryState) -> list[str]:
        return [m.id for m in st.machines if m.p_fail(24.0) > st.params.risky_p_fail_24h]

    def _count_changes(self, incumbent: Plan, p: Plan) -> None:
        d = plan_diff(incumbent, p, self.option_keys, start_tol=60.0)
        pm_a = {x["machine"] for x in incumbent.extras.get("pm", [])}
        pm_b = {x["machine"] for x in p.extras.get("pm", [])}
        p.meta["n_changed"] = d["n_changed"] + len(pm_a ^ pm_b)

    def _model(self, st, incumbent):
        return FactoryPlanningModel(st, incumbent, FPlanningConfig(pm_machines=tuple(self.risky(st))))

    def optimise(self, st: FactoryState, incumbent: Plan, profile: Profile, pid: str, solver: str = "auto",
                 time_limit: float = 10.0) -> tuple[Plan, FactoryPlanningModel, tuple]:
        t0 = time.perf_counter()
        m = self._model(st, incumbent)
        w = planning_weights(profile)
        state = None
        used = "sa"
        sch = None
        init = m.choice_from_plan(incumbent)
        sch, state = anneal(m, w, init, iters=self.sa_iters, seed=self.seed, time_limit=time_limit)
        if solver in ("cpsat", "auto") and cpsat.available():
            cp = cpsat.solve(m, w, time_limit=time_limit, seed=self.seed)
            if cp is not None and cp.cost < sch.cost:
                sch, state, used = cp, None, "cpsat"
        pm_choice = state[2] if state else {mid: "asap" for mid in sch.pm}
        plan = m.to_plan(sch, pid, f"{used}:{profile.name}", pm_choice,
                         meta={"solve_time_s": round(time.perf_counter() - t0, 3), "profile": profile.name})
        return plan, m, state or init

    def best_plan(self, st: FactoryState, incumbent: Plan, profile: str = "balanced", pid: str = "plan") -> Plan:
        prof = next(p for p in PROFILES if p.name == profile)
        plan, _, _ = self.optimise(st, incumbent, prof, pid, solver="sa", time_limit=5.0)
        self._count_changes(incumbent, plan)
        return plan

    def candidates(self, state: FactoryState, incumbent: Plan, profiles: list[Profile], *, solver: str = "auto",
                   time_limit: float = 10.0) -> list[Plan]:
        prof = {p.name: p for p in profiles}
        inc = incumbent.copy()
        inc.meta = {**inc.meta, "n_changed": 0}
        out = [inc]
        for rule in ("fifo", "edd", "wslack"):
            out.append(dispatch_plan(state, incumbent, rule))
        bal_state = None
        bal_model = None
        for pname in ("delivery", "balanced", "cost"):
            if pname in prof:
                p, mdl, st_ = self.optimise(state, incumbent, prof[pname], f"opt-{pname}", solver, time_limit)
                out.append(p)
                if pname == "balanced":
                    bal_state, bal_model = st_, mdl
        # explicit maintenance alternatives for the riskiest machine (the proposal's first-build question)
        risky = sorted(self.risky(state), key=lambda mid: -state.machine(mid).p_fail(24.0))
        if risky and bal_state is not None:
            mid = risky[0]
            order, mch, pm = bal_state
            for ch in PM_CHOICES:
                pm2 = dict(pm)
                pm2[mid] = ch
                sch = bal_model.schedule(order, mch, pm2, planning_weights(prof.get("balanced", PROFILES[0])))
                label = {"none": "no-PM", "asap": "PM-after-current-job", "+8h": "PM-in-8h", "+24h": "PM-in-24h"}[ch]
                out.append(bal_model.to_plan(sch, f"{mid}-{label}", "pm-variant", pm2))
        for p in out:
            self._count_changes(incumbent, p)
        if self.twin_rounds > 0 and self.twin_profile in prof:
            t0 = time.perf_counter()
            starts = [inc] + [p for p in out if p.id != inc.id and not any(
                v.severity == "error" for v in self.validate(state, p))]
            best, hist = twin_search(
                self, state, starts, None, prof[self.twin_profile],
                lambda st_, pl, rng, n: self.neighbors(st_, incumbent, pl, rng, n),
                rounds=self.twin_rounds, batch=self.twin_batch,
                search_seeds=[1000 + i for i in range(self.twin_seeds)], workers=self.workers, seed=self.seed)
            self.last_twin_history = hist
            if best is not inc and best.source in ("twin-neighbour",):
                tw = best.copy(new_id=f"twin-{self.twin_profile}", source=f"twin:{self.twin_profile}")
                tw.meta.update({"solve_time_s": round(time.perf_counter() - t0, 2), "twin_history": hist})
                self._count_changes(incumbent, tw)
                out.append(tw)
        # de-duplicate identical plans (same machines + same starts + same PM)
        seen, uniq = set(), []
        for p in out:
            sig = (tuple((a.key, a.option["machine"], round(a.start)) for a in sorted(p.assignments, key=lambda a: a.key)),
                   tuple(sorted((d["machine"], round(d["start"])) for d in p.extras.get("pm", []))))
            if sig in seen and p.id != inc.id:
                continue
            seen.add(sig)
            uniq.append(p)
        return uniq

    def neighbors(self, st: FactoryState, incumbent: Plan, plan: Plan, rng: np.random.Generator, n: int) -> list[Plan]:
        m = self._model(st, incumbent)
        out = []
        for i in range(n):
            order, mch, pm = m.choice_from_plan(plan)
            for _ in range(1 + int(rng.random() < 0.4)):
                r = rng.random()
                free = [oid for oid in m.ops if oid not in m.fixed and len(m.ops[oid].durations) > 1]
                if r < 0.45 and len(order) > 1:
                    a, b = rng.choice(len(order), 2, replace=False)
                    order[a], order[b] = order[b], order[a]
                elif r < 0.85 and free:
                    oid = free[int(rng.integers(len(free)))]
                    alts = [x for x in m.ops[oid].durations if x != mch[oid]]
                    mch[oid] = alts[int(rng.integers(len(alts)))]
                elif pm:
                    mid = list(pm)[int(rng.integers(len(pm)))]
                    pm[mid] = PM_CHOICES[int(rng.integers(len(PM_CHOICES)))]
            sch = m.schedule(order, mch, pm)
            p = m.to_plan(sch, f"{plan.id}~{i}", "twin-neighbour", pm)
            self._count_changes(incumbent, p)
            out.append(p)
        return out

    def describe_changes(self, state: FactoryState, incumbent: Plan, plan: Plan) -> list[str]:
        d = plan_diff(incumbent, plan, self.option_keys, start_tol=60.0)
        lines = []
        for c in d["changed"][:8]:
            lines.append(f"{c['task']}: machine {c['from']['machine']} -> {c['to']['machine']}")
        if len(d["changed"]) > 8:
            lines.append(f"... and {len(d['changed']) - 8} more machine changes")
        if d["moved"]:
            lines.append(f"{len(d['moved'])} operations re-timed by more than 60 min")
        pm_old = {x["machine"]: x for x in incumbent.extras.get("pm", [])}
        pm_new = {x["machine"]: x for x in plan.extras.get("pm", [])}
        for mid, x in pm_new.items():
            mc = state.machine(mid)
            if mid not in pm_old:
                lines.append(f"schedule PM on {mid} at {state.clock(x['start'])} ({mc.pm_duration_min:.0f} min, "
                             f"P(fail in 24h) now {mc.p_fail(24):.0%})")
        for mid in pm_old:
            if mid not in pm_new:
                lines.append(f"cancel PM on {mid}")
        return lines
