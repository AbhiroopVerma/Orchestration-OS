"""Synthetic make-to-order factories (precision-engineering shop) and the first-build scenario.

Plant: CNC mills, lathes, a grinder, a heat-treat oven and inspection. Products have 3-5 step routings;
operations are eligible on 1-3 machines with different times (older/faster machines). All numbers are
plausible but made up.
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel

from .model import FactoryParams, FactoryState, Job, Machine, Operation

WORK_CENTERS = {
    #   wc        machines               scale_h  speed factors
    "MILL": (["M1", "M2", "M3"], 320.0, [1.0, 1.1, 0.9]),
    "LATHE": (["L1", "L2"], 360.0, [1.0, 1.15]),
    "GRIND": (["G1"], 420.0, [1.0]),
    "HEAT": (["H1"], 900.0, [1.0]),
    "INSP": (["Q1", "Q2"], 2000.0, [1.0, 1.2]),
}

# product -> routing as list of (work centre, base minutes per unit, setup minutes)
PRODUCTS = {
    "shaft": [("LATHE", 4.0, 45), ("MILL", 3.0, 40), ("HEAT", 1.0, 60), ("GRIND", 2.5, 30), ("INSP", 0.8, 15)],
    "bracket": [("MILL", 5.0, 50), ("INSP", 0.6, 10)],
    "housing": [("MILL", 9.0, 60), ("LATHE", 3.0, 40), ("INSP", 1.2, 20)],
    "gear": [("LATHE", 3.5, 40), ("MILL", 6.0, 60), ("HEAT", 1.2, 60), ("GRIND", 3.0, 35), ("INSP", 1.0, 15)],
    "flange": [("LATHE", 2.5, 30), ("MILL", 2.0, 30), ("INSP", 0.5, 10)],
}
MATERIAL = {"shaft": 18.0, "bracket": 6.0, "housing": 35.0, "gear": 22.0, "flange": 9.0}
CUSTOMERS = ["Aerotek", "Marina Pumps", "Sunda Robotics", "Keppel Fab", "Orchid Medical", "Tanjong Drives"]


class FactoryConfig(BaseModel):
    n_jobs: int = 18
    qty_range: tuple[int, int] = (20, 120)
    due_slack_h: tuple[float, float] = (24.0, 110.0)
    n_in_progress: int = 3


def make_machines(rng: np.random.Generator) -> list[Machine]:
    ms = []
    for wc, (ids, scale, _) in WORK_CENTERS.items():
        for mid in ids:
            s = float(scale * rng.uniform(0.85, 1.15))
            ms.append(Machine(mid, wc, weibull_scale_h=s, age_h=float(rng.uniform(0.05, 0.55) * s),
                              failure_cost=float(rng.uniform(1500, 4000)), cost_per_h=float(rng.uniform(60, 120))))
    return ms


def make_job(rng: np.random.Generator, jid: str, product: str, qty: int, release: float, due: float,
             weight: float, customer: str) -> Job:
    ops = []
    for i, (wc, per_unit, setup) in enumerate(PRODUCTS[product]):
        ids, _, speeds = WORK_CENTERS[wc]
        base = setup + per_unit * qty
        durs = {mid: float(round(base * sp * rng.uniform(0.95, 1.05), 1)) for mid, sp in zip(ids, speeds, strict=True)}
        ops.append(Operation(f"{jid}.{i + 1}", jid, i, durs))
    return Job(jid, customer, product, qty, release, due, weight, ops, material_cost=MATERIAL[product] * qty)


def make_factory(seed: int = 0, cfg: FactoryConfig | None = None, clock0: str = "08:00") -> FactoryState:
    cfg = cfg or FactoryConfig()
    rng = np.random.default_rng(seed)
    machines = make_machines(rng)
    jobs = []
    prods = list(PRODUCTS)
    for i in range(cfg.n_jobs):
        prod = str(rng.choice(prods))
        qty = int(rng.integers(*cfg.qty_range))
        work_h = sum(s + pu * qty for _, pu, s in PRODUCTS[prod]) / 60.0
        release = float(max(0.0, rng.normal(0, 240)))
        due = release + (work_h + rng.uniform(*cfg.due_slack_h)) * 60.0
        weight = float(rng.choice([20.0, 40.0, 80.0], p=[0.5, 0.35, 0.15]))
        jobs.append(make_job(rng, f"J{i + 1:02d}", prod, qty, release, due, weight, str(rng.choice(CUSTOMERS))))
    # a few jobs already in progress at t=0 (first op running on a specific machine)
    busy: set[str] = set()
    for j in jobs:
        if sum(x.in_progress is not None for x in jobs) >= cfg.n_in_progress:
            break
        op = j.ops[0]
        free = [m for m in sorted(op.durations, key=op.durations.get) if m not in busy]
        if not free:
            continue
        m = free[0]
        busy.add(m)  # one running operation per machine
        j.release = 0.0
        j.in_progress = (m, float(op.durations[m] * rng.uniform(0.2, 0.7)))
    return FactoryState(clock0, 0.0, machines, jobs, FactoryParams(), name=f"factory-{seed}")


def first_build_scenario(seed: int = 3) -> FactoryState:
    """The proposal's 'immediate first build': mill M3 develops a higher failure risk while a new RFQ
    arrives. Compare PM now / after current job / no PM, then quote the RFQ (see ``quote.py``)."""
    st = make_factory(seed)
    m3 = st.machine("M3")
    m3.age_h = 0.8 * m3.weibull_scale_h
    st.name = "first-build"
    return st


def sample_rfq(seed: int = 11, qty: int = 80, product: str = "gear") -> Job:
    rng = np.random.default_rng(seed)
    j = make_job(rng, "RFQ1", product, qty, 0.0, 10 ** 9, 40.0, "Orchid Medical")
    j.is_rfq = True
    return j
