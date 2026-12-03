"""Planning model for the flexible job shop with preventive maintenance (FactoryOS).

Decisions: job priority sequence, machine per operation, and for each risky machine a PM slot from
{none, asap, +8h, +24h}. A job-insertion serial schedule generator places each job's remaining operations
in order, inserting into the earliest machine gap that fits (active schedule).

Risk is computed exactly from each machine's Weibull clock: expected failures = sum over operations of
(age_end/scale)^k - (age_start/scale)^k, with age reset at PM. This is what makes "PM now vs later vs
never" a real trade-off against lateness.
"""

from __future__ import annotations

import bisect
import math
import time
from dataclasses import dataclass, field

import numpy as np

from ...kernel.types import Assignment, Plan
from .model import FactoryState, Job, Operation

PM_CHOICES = ("none", "asap", "+8h", "+24h")
TERM_SCALE = {"tard_cost": 200.0, "risk_cost": 200.0, "pm_cost": 200.0, "changes": 1.0, "makespan_h": 4.0,
              "late_jobs": 1.0}


@dataclass
class FSchedule:
    ops: dict[str, tuple[str, float, float]]  # op id -> (machine, start, end)
    pm: dict[str, tuple[float, float]]  # machine -> (start, end)
    terms: dict[str, float]
    job_end: dict[str, float]
    cost: float = math.inf


@dataclass
class FPlanningConfig:
    pm_machines: tuple[str, ...] = ()  # machines for which PM is a decision
    freeze_min: float = 60.0
    start_tol_min: float = 60.0
    downtime_cost_per_h: float = 150.0  # capacity loss per hour of breakdown, added to failure cost
    extra: dict = field(default_factory=dict)


class FactoryPlanningModel:
    def __init__(self, st: FactoryState, incumbent: Plan | None, cfg: FPlanningConfig | None = None):
        self.st, self.cfg, self.p = st, cfg or FPlanningConfig(), st.params
        self.now = st.now
        self.jobs: list[Job] = [j for j in st.open_jobs() if j.remaining_ops]
        self.jmap = {j.id: j for j in self.jobs}
        self.ops: dict[str, Operation] = {o.id: o for j in self.jobs for o in j.remaining_ops}
        self.mmap = {m.id: m for m in st.machines}
        self.inc = incumbent.by_key() if incumbent else {}
        self.inc_pm = {d["machine"]: d for d in (incumbent.extras.get("pm", []) if incumbent else [])}
        # fixed: in-progress operations (machine, now, now + remaining)
        self.fixed: dict[str, tuple[str, float, float]] = {}
        for j in self.jobs:
            if j.in_progress:
                m, rem = j.in_progress
                self.fixed[j.ops[j.ops_done].id] = (m, self.now, self.now + rem)

    # ---------------------------------------------------------------------------------------------
    def pm_start(self, mid: str, choice: str, busy_until: float) -> float | None:
        if choice == "none":
            return None
        base = max(self.now, busy_until)
        return {"asap": base, "+8h": max(base, self.now + 480), "+24h": max(base, self.now + 1440)}[choice]

    def default_choice(self) -> tuple[list[str], dict[str, str], dict[str, str]]:
        order = sorted(self.jmap, key=lambda j: (self.jmap[j].due, j))
        mch = {oid: min(o.durations, key=o.durations.get) for oid, o in self.ops.items()}
        pm = {m: "none" for m in self.cfg.pm_machines}
        return order, mch, pm

    def choice_from_plan(self, plan: Plan) -> tuple[list[str], dict[str, str], dict[str, str]]:
        order, mch, pm = self.default_choice()
        by = plan.by_key()
        starts = {}
        for oid, o in self.ops.items():
            a = by.get(f"{o.job_id}/{oid}")
            if a is not None and a.option.get("machine") in o.durations:
                mch[oid] = a.option["machine"]
                starts.setdefault(o.job_id, a.start)
        order = sorted(self.jmap, key=lambda j: (starts.get(j, 1e12), self.jmap[j].due))
        for d in plan.extras.get("pm", []):
            if d["machine"] in pm:
                pm[d["machine"]] = d.get("choice", "asap")
        return order, mch, pm

    # ---------------------------------------------------------------------------------------------
    @staticmethod
    def _insert(tl: list[tuple[float, float]], ready: float, dur: float) -> float:
        """Earliest start >= ready on a sorted, non-overlapping timeline where ``dur`` fits."""
        t = ready
        i = bisect.bisect_left(tl, (t, -1.0))
        if i > 0 and tl[i - 1][1] > t:
            t = tl[i - 1][1]
        while i < len(tl):
            s, e = tl[i]
            if t + dur <= s + 1e-9:
                return t
            t = max(t, e)
            i += 1
        return t

    def schedule(self, order: list[str], mch: dict[str, str], pm: dict[str, str],
                 weights: dict[str, float] | None = None) -> FSchedule:
        tl: dict[str, list[tuple[float, float]]] = {m.id: [] for m in self.st.machines}
        ops_out: dict[str, tuple[str, float, float]] = {}
        for oid, (m, s, e) in self.fixed.items():
            bisect.insort(tl[m], (s, e))
            ops_out[oid] = (m, s, e)
        for m in self.st.machines:
            if m.down_until is not None and m.down_until > self.now:
                bisect.insort(tl[m.id], (self.now, m.down_until))
        pm_out: dict[str, tuple[float, float]] = {}
        for mid, ch in pm.items():
            busy = max([e for (s, e) in tl[mid]] or [self.now])
            s = self.pm_start(mid, ch, busy if ch == "asap" else self.now)
            if s is None:
                continue
            s = self._insert(tl[mid], s, self.mmap[mid].pm_duration_min)
            e = s + self.mmap[mid].pm_duration_min
            bisect.insort(tl[mid], (s, e))
            pm_out[mid] = (s, e)
        job_end = {}
        for jid in order:
            j = self.jmap[jid]
            ready = max(self.now, j.release)
            for o in j.remaining_ops:
                if o.id in ops_out:
                    ready = ops_out[o.id][2]
                    continue
                m = mch[o.id]
                d = o.durations[m]
                s = self._insert(tl[m], ready, d)
                bisect.insort(tl[m], (s, s + d))
                ops_out[o.id] = (m, s, s + d)
                ready = s + d
            job_end[jid] = ready
        sch = FSchedule(ops_out, pm_out, self._terms(ops_out, pm_out, job_end), job_end)
        sch.cost = self.cost(sch, weights or {})
        return sch

    def machine_risk(self, ops_out, pm_out) -> dict[str, float]:
        """Expected failures per machine from its Weibull clock over the planned operating sequence."""
        per: dict[str, list[tuple[float, float, str]]] = {}
        for m, s, e in ops_out.values():
            per.setdefault(m, []).append((s, e, "op"))
        for m, (s, e) in pm_out.items():
            per.setdefault(m, []).append((s, e, "pm"))
        horizon_end = self.now + self.p.horizon_min
        out = {}
        for mid, items in per.items():
            mc = self.mmap[mid]
            k, lam, age = mc.weibull_k, mc.weibull_scale_h, mc.age_h
            ef = 0.0
            for s, e, kind in sorted(items):
                if s >= horizon_end:
                    break
                if kind == "pm":
                    age = mc.pm_restore
                    continue
                h = (min(e, horizon_end) - s) / 60.0
                ef += ((age + h) / lam) ** k - (age / lam) ** k
                age += h
            out[mid] = ef
        return out

    def _terms(self, ops_out, pm_out, job_end) -> dict[str, float]:
        tard = 0.0
        late = 0
        for jid, c in job_end.items():
            j = self.jmap[jid]
            if j.is_rfq and j.due >= 1e8:  # no promise target set: the RFQ only fills spare capacity
                continue
            lh = max(0.0, c - j.due) / 60.0
            tard += j.weight * lh
            late += (lh > 0) and not j.is_rfq
        risk = self.machine_risk(ops_out, pm_out)
        risk_cost = sum(r * (self.mmap[m].failure_cost + self.mmap[m].repair_mean_min / 60.0 * self.cfg.downtime_cost_per_h)
                        for m, r in risk.items())
        pm_cost = sum(self.mmap[m].pm_cost for m in pm_out)
        changes = 0
        for oid, (m, s, _) in ops_out.items():
            a = self.inc.get(f"{self.ops[oid].job_id}/{oid}") if oid in self.ops else None
            if a is not None and oid not in self.fixed and (
                a.option.get("machine") != m or abs(a.start - s) > self.cfg.start_tol_min
            ):
                changes += 1
        changes += len(set(pm_out) ^ set(self.inc_pm))
        mk = (max(job_end.values(), default=self.now) - self.now) / 60.0
        return {"tard_cost": tard, "late_jobs": float(late), "risk_cost": risk_cost, "exp_failures": sum(risk.values()),
                "pm_cost": pm_cost, "changes": float(changes), "makespan_h": mk}

    def cost(self, sch: FSchedule, weights: dict[str, float]) -> float:
        w = weights or {"tard_cost": 1.0, "risk_cost": 1.0, "pm_cost": 1.0}
        # money terms share one scale so $ trade off against $ directly
        money = sum(w.get(t, 0.0) * sch.terms[t] for t in ("tard_cost", "risk_cost", "pm_cost"))
        other = sum(w.get(t, 0.0) * sch.terms[t] / TERM_SCALE[t] for t in ("changes", "makespan_h", "late_jobs"))
        return money / TERM_SCALE["tard_cost"] + other

    def to_plan(self, sch: FSchedule, pid: str, source: str, pm_choice: dict[str, str] | None = None,
                meta: dict | None = None) -> Plan:
        asg = [Assignment(self.ops[oid].job_id, {"machine": m}, float(s), float(e), sub_id=oid)  # exact times (rounding broke release dates)
               for oid, (m, s, e) in sorted(ops_out_items(sch), key=lambda kv: (kv[1][1], kv[0]))]
        pms = [{"machine": m, "start": float(s), "end": float(e), "choice": (pm_choice or {}).get(m, "asap")}
               for m, (s, e) in sorted(sch.pm.items())]
        md = {"predicted": {k: round(v, 3) for k, v in sch.terms.items()}, "planning_cost": round(sch.cost, 4)}
        md.update(meta or {})
        return Plan(pid, source, asg, {"pm": pms}, md)


def ops_out_items(sch: FSchedule):
    return sch.ops.items()


# =================================================================================================
def dispatch_plan(st: FactoryState, incumbent: Plan | None, rule: str = "edd", pid: str | None = None) -> Plan:
    """Dispatching-rule baselines: 'fifo' (release order, fastest machine), 'edd' (due date order,
    machine with earliest finish), 'atc'-like weighted slack order. PM never scheduled (rules do not
    reason about machine health)."""
    t0 = time.perf_counter()
    m = FactoryPlanningModel(st, incumbent)
    order, mch, pm = m.default_choice()
    if rule == "fifo":
        order = sorted(m.jmap, key=lambda j: (m.jmap[j].release, j))
    elif rule == "wslack":
        order = sorted(m.jmap, key=lambda j: ((m.jmap[j].due - sum(min(o.durations.values()) for o in
                                                                     m.jmap[j].remaining_ops)) / m.jmap[j].weight, j))
    if rule in ("edd", "wslack"):
        # machine choice greedily by earliest finish, job by job
        tl_end: dict[str, float] = {mc.id: st.now for mc in st.machines}
        for mc, _, e in m.fixed.values():
            tl_end[mc] = max(tl_end[mc], e)
        for jid in order:
            ready = max(st.now, m.jmap[jid].release)
            for o in m.jmap[jid].remaining_ops:
                if o.id in m.fixed:
                    ready = m.fixed[o.id][2]
                    continue
                best = min(o.durations, key=lambda mc: max(tl_end[mc], ready) + o.durations[mc])
                mch[o.id] = best
                s = max(tl_end[best], ready)
                tl_end[best] = s + o.durations[best]
                ready = tl_end[best]
    sch = m.schedule(order, mch, pm)
    return m.to_plan(sch, pid or f"rule-{rule}", f"rule:{rule}", meta={"solve_time_s": round(time.perf_counter() - t0, 3)})


def anneal(model: FactoryPlanningModel, weights: dict[str, float], init, iters: int = 3000, seed: int = 0,
           time_limit: float | None = None) -> tuple[FSchedule, tuple]:
    rng = np.random.default_rng(seed)
    order, mch, pm = list(init[0]), dict(init[1]), dict(init[2])
    cur = model.schedule(order, mch, pm, weights)
    best, best_state = cur, (order, mch, pm)
    free_ops = [oid for oid in model.ops if oid not in model.fixed and len(model.ops[oid].durations) > 1]
    pm_m = list(pm)
    T0 = max(1e-3, 0.05 * cur.cost)
    t0 = time.perf_counter()
    for it in range(iters):
        if time_limit and time.perf_counter() - t0 > time_limit:
            break
        temp = T0 * (0.002 ** (it / max(1, iters - 1)))
        no, nm, npm = order, mch, pm
        r = rng.random()
        if r < 0.45 and len(order) > 1:
            i, j = rng.choice(len(order), 2, replace=False)
            no = order.copy()
            if rng.random() < 0.5:
                no[i], no[j] = no[j], no[i]
            else:
                x = no.pop(i)
                no.insert(j, x)
        elif r < 0.85 and free_ops:
            oid = free_ops[int(rng.integers(len(free_ops)))]
            alts = [x for x in model.ops[oid].durations if x != mch[oid]]
            nm = dict(mch)
            nm[oid] = alts[int(rng.integers(len(alts)))]
        elif pm_m:
            mid = pm_m[int(rng.integers(len(pm_m)))]
            npm = dict(pm)
            npm[mid] = PM_CHOICES[int(rng.integers(len(PM_CHOICES)))]
        else:
            continue
        cand = model.schedule(no, nm, npm, weights)
        dc = cand.cost - cur.cost
        if dc <= 0 or rng.random() < math.exp(-dc / max(temp, 1e-9)):
            order, mch, pm, cur = no, nm, npm, cand
            if cur.cost < best.cost - 1e-12:
                best, best_state = cur, (order, mch, pm)
    return best, best_state
