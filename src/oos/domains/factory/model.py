"""Make-to-order factory state (FactoryOS domain pack).

Scope (v1): one plant, machines grouped into work centres, jobs with routings (ordered operations, each
eligible on one or more machines with machine-specific times), machine health as Weibull clocks, and
preventive maintenance (PM) as a schedulable task. Shifts, labour and material shortages enter as
release times / machine availability (signals), not decisions.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Literal

from ...kernel.rng import weibull_hazard, weibull_prob_fail


@dataclass
class Machine:
    id: str
    work_center: str
    weibull_k: float = 2.0
    weibull_scale_h: float = 320.0  # characteristic operating hours between failures
    age_h: float = 0.0  # operating hours since last renewal (PM or major repair)
    pm_duration_min: float = 120.0
    pm_cost: float = 400.0
    repair_mean_min: float = 300.0
    failure_cost: float = 2500.0  # parts + scrap + overtime per breakdown (excl. lateness)
    cost_per_h: float = 85.0  # machine-hour rate for costing quotes
    down_until: float | None = None
    pm_restore: float = 0.0  # age after PM (0 = as good as new)

    def hazard_per_h(self) -> float:
        return weibull_hazard(self.weibull_k, self.weibull_scale_h, self.age_h)

    def p_fail(self, hours: float) -> float:
        return weibull_prob_fail(self.weibull_k, self.weibull_scale_h, self.age_h, hours)


@dataclass
class Operation:
    id: str
    job_id: str
    seq: int
    durations: dict[str, float]  # machine id -> minutes


@dataclass
class Job:
    id: str
    customer: str
    product: str
    qty: int
    release: float
    due: float
    weight: float  # lateness penalty per hour (contractual / goodwill)
    ops: list[Operation]
    material_cost: float = 0.0
    price: float | None = None
    status: Literal["open", "done"] = "open"
    ops_done: int = 0
    # operation in progress at t=now: (machine, remaining minutes)
    in_progress: tuple[str, float] | None = None
    is_rfq: bool = False

    @property
    def remaining_ops(self) -> list[Operation]:
        return self.ops[self.ops_done:]


@dataclass
class FactoryParams:
    horizon_min: float = 5 * 24 * 60
    sim_cap_min: float = 30 * 24 * 60
    op_time_cv: float = 0.15
    freeze_min: float = 60.0
    start_tol_min: float = 60.0
    risky_p_fail_24h: float = 0.25  # flag machines above this for PM candidates


@dataclass
class FactoryState:
    clock0: str
    now: float
    machines: list[Machine]
    jobs: list[Job]
    params: FactoryParams = field(default_factory=FactoryParams)
    name: str = "factory"

    def machine(self, mid: str) -> Machine:
        return next(m for m in self.machines if m.id == mid)

    def job(self, jid: str) -> Job:
        return next(j for j in self.jobs if j.id == jid)

    def open_jobs(self) -> list[Job]:
        return [j for j in self.jobs if j.status != "done"]

    def clone(self) -> FactoryState:
        return copy.deepcopy(self)

    def clock(self, t: float) -> str:
        h0, m0 = (int(x) for x in self.clock0.split(":"))
        tot = h0 * 60 + m0 + int(round(t))
        day, rem = divmod(tot, 24 * 60)
        s = f"{rem // 60:02d}:{rem % 60:02d}"
        return s if day == 0 else f"day{day + 1} {s}"
