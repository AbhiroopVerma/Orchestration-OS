"""Stochastic twin of the job shop.

* each machine executes its planned operation sequence (plan order), each operation waits for its job's
  previous operation (precedence) and the job's release
* operation times ~ lognormal around the machine-specific nominal time, CRN-keyed by operation (a slow
  "hard batch" is slow on whichever machine runs it)
* breakdowns from conditional Weibull clocks on operating hours; repair interrupts the running operation,
  which resumes afterwards (preempt-resume); repairs are imperfect (age halves)
* PM occupies its slot and renews the clock
"""

from __future__ import annotations

import math

import numpy as np

from ...kernel.des import Environment, Event
from ...kernel.rng import Streams, lognormal_from_mean_cv, weibull_residual
from ...kernel.types import Plan
from .model import FactoryState


class FactorySim:
    def __init__(self, st: FactoryState, plan: Plan, seed: int, log: bool = False):
        self.st, self.plan, self.p = st, plan, st.params
        # optional segments log: (machine, kind run|down|pm, start, end, op id) for replay / dashboards
        self.segments: list[tuple] | None = [] if log else None
        self.S = Streams(seed)
        self.env = Environment(start=st.now)
        self.done: dict[str, Event] = {}
        self.finish: dict[str, float] = {}
        self.k = {"failures": 0, "down_min": 0.0, "pm_min": 0.0, "busy_min": 0.0, "n_pm": 0, "fail_cost": 0.0}
        self._build()

    def _build(self):
        st, env = self.st, self.env
        self.jobs = {j.id: j for j in st.open_jobs() if j.remaining_ops}
        self.ops = {o.id: o for j in self.jobs.values() for o in j.remaining_ops}
        for oid in self.ops:
            self.done[oid] = env.event()
        seqs: dict[str, list] = {m.id: [] for m in st.machines}
        for a in self.plan.assignments:
            if a.sub_id in self.ops:
                seqs[a.option["machine"]].append((a.start, 0, "op", a.sub_id))
        for d in self.plan.extras.get("pm", []):
            seqs[d["machine"]].append((d["start"], 1, "pm", None))
        # in-progress ops go first on their machine
        self.remaining_first = {}
        for j in self.jobs.values():
            if j.in_progress:
                m, rem = j.in_progress
                oid = j.ops[j.ops_done].id
                self.remaining_first[oid] = rem
                seqs[m] = [x for x in seqs[m] if x[3] != oid]
                seqs[m].insert(0, (st.now - 1, 0, "op", oid))
        for mid, seq in seqs.items():
            seq.sort(key=lambda x: (x[0], x[1]))
            env.process(self._machine(mid, seq))

    def _pred_event(self, oid: str) -> Event | None:
        o = self.ops[oid]
        j = self.jobs[o.job_id]
        idx = o.seq - 1
        if idx < j.ops_done:
            return None
        return self.done[j.ops[idx].id]

    def _machine(self, mid: str, seq):
        env, st = self.env, self.st
        mc = st.machine(mid)
        frng = self.S.get("fail", mid)
        age = mc.age_h
        ttf_age = age + weibull_residual(frng, mc.weibull_k, mc.weibull_scale_h, age)
        if mc.down_until is not None and mc.down_until > st.now:
            yield env.timeout(mc.down_until - st.now)
        for planned_start, _, kind, oid in seq:
            if kind == "pm":
                # PM waits until its planned time (it is a booked slot), then renews the clock
                if planned_start > env.now:
                    yield env.timeout(planned_start - env.now)
                if self.segments is not None:
                    self.segments.append((mid, "pm", env.now, env.now + mc.pm_duration_min, None))
                yield env.timeout(mc.pm_duration_min)
                self.k["pm_min"] += mc.pm_duration_min
                self.k["n_pm"] += 1
                age = mc.pm_restore
                ttf_age = age + weibull_residual(frng, mc.weibull_k, mc.weibull_scale_h, age)
                continue
            pred = self._pred_event(oid)
            if pred is not None and not pred.processed:
                yield pred
            j = self.jobs[self.ops[oid].job_id]
            if j.release > env.now:
                yield env.timeout(j.release - env.now)
            nominal = self.remaining_first.get(oid, self.ops[oid].durations[mid])
            mult = float(lognormal_from_mean_cv(self.S.get("op", oid), 1.0, self.p.op_time_cv))
            work = nominal * mult
            while work > 1e-9:
                to_fail = (ttf_age - age) * 60.0
                if to_fail >= work:
                    if self.segments is not None:
                        self.segments.append((mid, "run", env.now, env.now + work, oid))
                    yield env.timeout(work)
                    age += work / 60.0
                    self.k["busy_min"] += work
                    work = 0.0
                else:
                    if self.segments is not None:
                        self.segments.append((mid, "run", env.now, env.now + max(0.0, to_fail), oid))
                    yield env.timeout(max(0.0, to_fail))
                    age = ttf_age
                    self.k["busy_min"] += max(0.0, to_fail)
                    work -= max(0.0, to_fail)
                    rep = float(lognormal_from_mean_cv(self.S.get("repair", mid), mc.repair_mean_min, 0.5))
                    self.k["failures"] += 1
                    self.k["fail_cost"] += mc.failure_cost
                    self.k["down_min"] += rep
                    if self.segments is not None:
                        self.segments.append((mid, "down", env.now, env.now + rep, oid))
                    yield env.timeout(rep)
                    age *= 0.5
                    ttf_age = age + weibull_residual(frng, mc.weibull_k, mc.weibull_scale_h, age)
            self.finish[oid] = env.now
            self.done[oid].succeed()

    def run(self) -> dict[str, float]:
        cap = self.st.now + self.p.sim_cap_min
        self.env.run(until=cap)
        return self._kpis(cap)

    def _kpis(self, cap: float) -> dict[str, float]:
        st = self.st
        tard = 0.0
        late = 0
        max_late = 0.0
        flows, ends = [], []
        rfq_c = math.nan
        unfinished = 0
        for j in self.jobs.values():
            last = j.ops[-1].id
            c = self.finish.get(last)
            if c is None:
                unfinished += 1
                c = cap
            ends.append(c)
            if j.is_rfq:
                rfq_c = (c - st.now) / 60.0
                continue
            lh = max(0.0, c - j.due) / 60.0
            tard += j.weight * lh
            late += lh > 0
            max_late = max(max_late, lh)
            flows.append((c - max(st.now, j.release)) / 60.0)
        pm_cost = sum(st.machine(d["machine"]).pm_cost for d in self.plan.extras.get("pm", []))
        mk = (max(ends, default=st.now) - st.now) / 60.0
        n_m = len(st.machines)
        return {
            "tard_cost": tard,
            "late_jobs": float(late),
            "max_late_h": max_late,
            "makespan_h": mk,
            "mean_flow_h": float(np.mean(flows)) if flows else 0.0,
            "failures": float(self.k["failures"]),
            "unplanned_down_h": self.k["down_min"] / 60.0,
            "pm_down_h": self.k["pm_min"] / 60.0,
            "utilisation": self.k["busy_min"] / max(1e-9, mk * 60.0 * n_m),
            "total_cost": tard + self.k["fail_cost"] + pm_cost,
            "changes": float(self.plan.meta.get("n_changed", 0)),
            "rfq_completion_h": rfq_c,
            "unfinished_jobs": float(unfinished),
        }


def simulate(st: FactoryState, plan: Plan, seed: int) -> dict[str, float]:
    return FactorySim(st, plan, seed).run()
