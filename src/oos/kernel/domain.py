"""The contract every domain pack (port, factory, ...) implements so the kernel can orchestrate it."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from .types import Event, KPISpec, Plan, Profile, Violation


@runtime_checkable
class Domain(Protocol):
    name: str
    kpis: list[KPISpec]
    option_keys: tuple[str, ...]  # which option fields define a "change" for stability accounting

    def apply_event(self, state: Any, event: Event) -> Any:
        """Return a *new* state with the event applied (never mutate the input)."""

    def candidates(
        self,
        state: Any,
        incumbent: Plan,
        profiles: list[Profile],
        *,
        solver: str = "auto",
        time_limit: float = 10.0,
    ) -> list[Plan]:
        """Baselines + optimised plans. Must include the incumbent (do-nothing) as-is."""

    def validate(self, state: Any, plan: Plan) -> list[Violation]:
        """Independent constraint check. Must not share code paths with the optimiser's model."""

    def simulate(self, state: Any, plan: Plan, seed: int) -> dict[str, float]:
        """Run the stochastic twin once and return KPI values (names must match ``kpis``)."""

    def describe_changes(self, state: Any, incumbent: Plan, plan: Plan) -> list[str]:
        """Human-readable list of what this plan changes vs. the incumbent (for the explainer)."""
