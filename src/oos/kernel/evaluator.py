"""Multi-seed evaluation of candidate plans with common random numbers and paired statistics.

For every seed, *every* plan is simulated in the same random world (see ``rng.Streams``). We then look
at paired differences vs. the baseline plan, which removes most of the world-to-world noise:

* mean and 95% bootstrap CI of each KPI and of its paired difference vs. baseline
* worst case (90th percentile in the bad direction)
* ``p_better`` = P(plan improves the primary KPI vs. baseline) over seeds, with a Wilson interval.
  This is the computable replacement for the deck's undefined "Confidence 78%".
"""

from __future__ import annotations

import math
import multiprocessing as mp
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from .types import KPISpec, Plan


@dataclass
class KPIStat:
    mean: float
    std: float
    ci_low: float
    ci_high: float
    worst: float  # 90th percentile in the bad direction
    diff_mean: float = 0.0  # improvement vs baseline (positive = better), paired
    diff_ci_low: float = 0.0
    diff_ci_high: float = 0.0


@dataclass
class PlanEval:
    plan_id: str
    kpis: dict[str, KPIStat]
    p_better: float
    p_better_ci: tuple[float, float]
    n_seeds: int
    raw: dict[str, list[float]] = field(default_factory=dict)

    def means(self) -> dict[str, float]:
        return {k: v.mean for k, v in self.kpis.items()}


@dataclass
class EvalReport:
    baseline_id: str
    primary: str
    seeds: list[int]
    plans: dict[str, PlanEval]
    wall_time_s: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_id": self.baseline_id,
            "primary": self.primary,
            "seeds": self.seeds,
            "wall_time_s": self.wall_time_s,
            "plans": {
                pid: {
                    "kpis": {k: asdict(s) for k, s in pe.kpis.items()},
                    "p_better": pe.p_better,
                    "p_better_ci": list(pe.p_better_ci),
                    "n_seeds": pe.n_seeds,
                }
                for pid, pe in self.plans.items()
            },
        }


def bootstrap_ci(x: np.ndarray, n_boot: int = 2000, alpha: float = 0.05, seed: int = 0) -> tuple[float, float]:
    x = np.asarray(x, dtype=float)
    if len(x) < 2 or np.allclose(x, x[0]):
        m = float(x.mean()) if len(x) else 0.0
        return m, m
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    means = x[idx].mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return float(lo), float(hi)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


# --- worker plumbing (fork-based pool shares domain/state/plans without re-pickling per task) ---
_G: dict[str, Any] = {}


def _init(domain, state, plans):
    _G["domain"], _G["state"], _G["plans"] = domain, state, plans


def _run(task: tuple[int, int]) -> tuple[int, int, dict[str, float]]:
    pi, seed = task
    return pi, seed, _G["domain"].simulate(_G["state"], _G["plans"][pi], seed)


def simulate_matrix(domain, state, plans: list[Plan], seeds: list[int], workers: int | None = None):
    """Returns results[plan_index][seed_index] = kpi dict."""
    tasks = [(pi, s) for pi in range(len(plans)) for s in seeds]
    workers = workers if workers is not None else min(os.cpu_count() or 1, 8)
    out: dict[tuple[int, int], dict[str, float]] = {}
    if workers > 1 and len(tasks) > 4 and "fork" in mp.get_all_start_methods():
        ctx = mp.get_context("fork")
        with ctx.Pool(workers, initializer=_init, initargs=(domain, state, plans)) as pool:
            for pi, s, k in pool.imap_unordered(_run, tasks, chunksize=max(1, len(tasks) // (workers * 4))):
                out[(pi, s)] = k
    else:
        for pi, s in tasks:
            out[(pi, s)] = domain.simulate(state, plans[pi], s)
    return [[out[(pi, s)] for s in seeds] for pi in range(len(plans))]


def evaluate(
    domain,
    state,
    plans: list[Plan],
    seeds: list[int] | int = 30,
    baseline_id: str | None = None,
    workers: int | None = None,
    tie_tol: float = 1e-6,
) -> EvalReport:
    t0 = time.perf_counter()
    if isinstance(seeds, int):
        seeds = list(range(seeds))
    specs: dict[str, KPISpec] = {k.name: k for k in domain.kpis}
    primary = next((k.name for k in domain.kpis if k.primary), domain.kpis[0].name)
    baseline_id = baseline_id or plans[0].id
    bi = next(i for i, p in enumerate(plans) if p.id == baseline_id)
    res = simulate_matrix(domain, state, plans, seeds, workers)

    arr = {
        name: np.array([[r[name] for r in res[pi]] for pi in range(len(plans))], dtype=float) for name in specs
    }
    out: dict[str, PlanEval] = {}
    for pi, plan in enumerate(plans):
        stats: dict[str, KPIStat] = {}
        for name, spec in specs.items():
            x = arr[name][pi]
            base = arr[name][bi]
            imp = (base - x) if spec.direction == "min" else (x - base)
            lo, hi = bootstrap_ci(x)
            dlo, dhi = bootstrap_ci(imp, seed=1)
            worst = float(np.quantile(x, 0.9 if spec.direction == "min" else 0.1))
            stats[name] = KPIStat(
                mean=float(x.mean()),
                std=float(x.std(ddof=1)) if len(x) > 1 else 0.0,
                ci_low=lo,
                ci_high=hi,
                worst=worst,
                diff_mean=float(imp.mean()),
                diff_ci_low=dlo,
                diff_ci_high=dhi,
            )
        spec = specs[primary]
        x, base = arr[primary][pi], arr[primary][bi]
        imp = (base - x) if spec.direction == "min" else (x - base)
        k = int((imp > tie_tol).sum())
        out[plan.id] = PlanEval(
            plan_id=plan.id,
            kpis=stats,
            p_better=k / len(seeds),
            p_better_ci=wilson(k, len(seeds)),
            n_seeds=len(seeds),
            raw={n: arr[n][pi].tolist() for n in specs},
        )
    return EvalReport(baseline_id, primary, list(seeds), out, time.perf_counter() - t0)
