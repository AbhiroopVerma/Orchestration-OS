"""Replanning policy: when is a new plan worth the disruption of changing the current one?

Rules (all explicit, all logged):
  1. If the incumbent has hard violations after the event, we *must* replan (pick the best valid plan).
  2. Otherwise a candidate is adoptable only if it has no hard violations, its profile score beats the
     incumbent by ``min_score_gain`` (relative units), and ``p_better >= min_p_better``.
  3. Among adoptable candidates on the Pareto front, take the best profile score.
  4. If nothing is adoptable, recommend keeping the current plan (the do-nothing baseline).
  5. Low confidence (p_better CI lower bound < ``review_p_low``) is flagged for human review.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .types import Severity, Violation


@dataclass
class ReplanPolicy:
    min_score_gain: float = 0.02
    min_p_better: float = 0.70
    review_p_low: float = 0.55
    freeze_min: float = 30.0  # tasks starting within this window (or running) are frozen
    max_changes: int | None = None  # optional cap on #changed tasks


@dataclass
class Selection:
    recommended_id: str
    reason: str
    must_replan: bool
    needs_review: bool
    adoptable: list[str] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)


def has_errors(vs: list[Violation]) -> bool:
    return any(v.severity == Severity.ERROR for v in vs)


def select(
    incumbent_id: str,
    scores: dict[str, float],
    p_better: dict[str, float],
    p_better_lo: dict[str, float],
    pareto: list[str],
    violations: dict[str, list[Violation]],
    n_changes: dict[str, int],
    policy: ReplanPolicy,
) -> Selection:
    must = has_errors(violations.get(incumbent_id, []))
    rejected: dict[str, str] = {}
    adopt: list[str] = []
    for pid, sc in scores.items():
        if pid == incumbent_id:
            continue
        if has_errors(violations.get(pid, [])):
            rejected[pid] = "hard constraint violation"
            continue
        if policy.max_changes is not None and n_changes.get(pid, 0) > policy.max_changes:
            rejected[pid] = f"changes {n_changes[pid]} > cap {policy.max_changes}"
            continue
        if not must:
            gain = sc - scores[incumbent_id]
            if gain < policy.min_score_gain:
                rejected[pid] = f"score gain {gain:+.3f} below threshold {policy.min_score_gain}"
                continue
            if p_better[pid] < policy.min_p_better:
                rejected[pid] = f"P(better) {p_better[pid]:.2f} below {policy.min_p_better}"
                continue
        adopt.append(pid)

    if not adopt:
        if must:
            return Selection(incumbent_id, "incumbent violates hard constraints and no valid alternative found",
                             True, True, [], rejected)
        return Selection(incumbent_id, "no candidate clears the replanning threshold; keep current plan",
                         False, False, [], rejected)

    pool = [p for p in adopt if p in pareto] or adopt
    best = max(pool, key=lambda p: scores[p])
    review = p_better_lo.get(best, 0.0) < policy.review_p_low
    reason = "incumbent infeasible; best valid plan" if must else "best Pareto plan under profile clearing threshold"
    return Selection(best, reason, must, review, adopt, rejected)
