"""Twin-guided local search (simulation-optimisation), domain-agnostic.

Why: experiments/port_model_validation.py shows deterministic planning models rank plans only moderately
well against the stochastic twin (Spearman ~0.7-0.8). So instead of trusting the planner's objective, we
let the planner *propose* neighbours and the twin *judge* them:

  1. evaluate the start plan on ``search_seeds`` (common random numbers)
  2. each round: ask the domain for ``batch`` neighbour plans, simulate them on the same seeds in parallel
  3. accept the best neighbour if its profile score beats the current plan by ``min_gain``
  4. stop after ``rounds`` or when a round brings no improvement ``patience`` times

Search seeds must be disjoint from the evaluation seeds the orchestrator later uses (default: 1000+),
otherwise the final numbers are optimistically biased by selection on the same noise.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

from .evaluator import simulate_matrix
from .pareto import profile_score
from .types import KPISpec, Plan, Profile


def twin_search(
    domain,
    state,
    start: Plan,
    reference_means: dict[str, float] | None,
    profile: Profile,
    neighbor_fn: Callable[[object, Plan, np.random.Generator, int], list[Plan]],
    rounds: int = 6,
    batch: int = 6,
    search_seeds: list[int] | None = None,
    workers: int | None = None,
    min_gain: float = 0.005,
    patience: int = 2,
    seed: int = 0,
    time_limit: float | None = None,
) -> tuple[Plan, list[dict]]:
    specs: dict[str, KPISpec] = {k.name: k for k in domain.kpis}
    seeds = search_seeds or [1000 + i for i in range(4)]
    rng = np.random.default_rng(seed)
    t0 = time.perf_counter()

    def means(rows):
        return {k: float(np.mean([r[k] for r in rows])) for k in specs}

    cur = start
    cur_m = means(simulate_matrix(domain, state, [cur], seeds, workers)[0])
    ref = reference_means or cur_m
    cur_s = profile_score(cur_m, ref, profile, specs)
    history = [{"round": 0, "score": cur_s, "plan": cur.id}]
    stale = 0
    for r in range(1, rounds + 1):
        if time_limit and time.perf_counter() - t0 > time_limit:
            break
        cands = neighbor_fn(state, cur, rng, batch)
        if not cands:
            break
        res = simulate_matrix(domain, state, cands, seeds, workers)
        scored = [(profile_score(means(rows), ref, profile, specs), p, means(rows)) for p, rows in zip(cands, res, strict=True)]
        best_s, best_p, best_m = max(scored, key=lambda x: x[0])
        if best_s > cur_s + min_gain:
            cur, cur_s, cur_m = best_p, best_s, best_m
            stale = 0
        else:
            stale += 1
        history.append({"round": r, "score": cur_s, "best_neighbour": best_s, "plan": cur.id})
        if stale >= patience:
            break
    return cur, history
