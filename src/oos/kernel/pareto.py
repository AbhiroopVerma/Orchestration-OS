"""Pareto filtering and profile-based ranking over *simulated* KPI means.

The deck's weighted sum ``w1D + w2Q + ...`` mixed minutes, kWh and probabilities. Here:
  * the Pareto front is computed on raw KPI means (no weights at all)
  * a profile then scores plans by weighted *relative improvement vs. baseline*, each KPI scaled by
    ``max(|baseline|, spec.scale)``. Weights are an explicit operator choice shown in the UI, and the
    explanation reports what the recommendation would be under the other profiles.
"""

from __future__ import annotations

from .types import KPISpec, Profile


def dominates(a: dict[str, float], b: dict[str, float], specs: list[KPISpec], eps: float = 1e-9) -> bool:
    no_worse = all(
        (a[s.name] <= b[s.name] + eps) if s.direction == "min" else (a[s.name] >= b[s.name] - eps) for s in specs
    )
    strictly = any(
        (a[s.name] < b[s.name] - eps) if s.direction == "min" else (a[s.name] > b[s.name] + eps) for s in specs
    )
    return no_worse and strictly


def pareto_front(means: dict[str, dict[str, float]], specs: list[KPISpec]) -> list[str]:
    ids = list(means)
    return [i for i in ids if not any(dominates(means[j], means[i], specs) for j in ids if j != i)]


def relative_improvement(value: float, baseline: float, spec: KPISpec) -> float:
    return spec.improvement(value, baseline) / max(abs(baseline), spec.scale)


def profile_score(
    means: dict[str, float], baseline: dict[str, float], profile: Profile, specs: dict[str, KPISpec]
) -> float:
    """Weighted relative improvement vs. baseline (positive = better). Baseline scores exactly 0."""
    tot_w = sum(abs(w) for w in profile.weights.values()) or 1.0
    s = 0.0
    for name, w in profile.weights.items():
        spec = specs[name]
        s += w * relative_improvement(means[name], baseline[name], spec)
    return s / tot_w


def score_breakdown(
    means: dict[str, float], baseline: dict[str, float], profile: Profile, specs: dict[str, KPISpec]
) -> dict[str, float]:
    tot_w = sum(abs(w) for w in profile.weights.values()) or 1.0
    return {
        n: w * relative_improvement(means[n], baseline[n], specs[n]) / tot_w for n, w in profile.weights.items()
    }
