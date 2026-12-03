"""Domain-agnostic core types shared by every domain pack.

Times are minutes relative to the state's clock origin (``State.t0`` maps to wall-clock).
Everything here is plain dataclasses so it is cheap to copy into simulator workers and
easy to serialise to JSON for the API / audit log.
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, Literal


class Severity(StrEnum):
    ERROR = "error"  # hard constraint broken: plan may not be recommended
    WARNING = "warning"  # soft / planning-model concern: shown to the operator


@dataclass(slots=True)
class Violation:
    code: str
    severity: Severity
    message: str
    task_id: str | None = None
    time: float | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = str(self.severity)
        return d


@dataclass(slots=True)
class Assignment:
    """One task (vessel call / job operation) placed on resources over [start, end)."""

    task_id: str
    option: dict[str, Any]
    start: float
    end: float
    sub_id: str | None = None  # e.g. operation id inside a factory job

    @property
    def key(self) -> str:
        return self.task_id if self.sub_id is None else f"{self.task_id}/{self.sub_id}"


@dataclass
class Plan:
    id: str
    source: str  # "incumbent", "rule:fcfs", "sa:balanced", "cpsat:balanced", "manual" ...
    assignments: list[Assignment]
    extras: dict[str, Any] = field(default_factory=dict)  # charging policy, PM windows, holds ...
    meta: dict[str, Any] = field(default_factory=dict)  # solver status, predicted KPIs, timings

    def by_key(self) -> dict[str, Assignment]:
        return {a.key: a for a in self.assignments}

    def copy(self, new_id: str | None = None, source: str | None = None) -> Plan:
        p = copy.deepcopy(self)
        if new_id:
            p.id = new_id
        if source:
            p.source = source
        return p

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "assignments": [asdict(a) for a in self.assignments],
            "extras": self.extras,
            "meta": self.meta,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), default=str)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Plan:
        return Plan(
            id=d["id"],
            source=d["source"],
            assignments=[Assignment(**a) for a in d["assignments"]],
            extras=d.get("extras", {}),
            meta=d.get("meta", {}),
        )


def plan_diff(a: Plan, b: Plan, option_keys: tuple[str, ...] | None = None, start_tol: float = 15.0) -> dict:
    """Structural difference between two plans (used for the stability KPI and explanations).

    A task counts as *changed* if its option differs (restricted to ``option_keys`` if given) or its
    start moved by more than ``start_tol`` minutes.
    """
    ka, kb = a.by_key(), b.by_key()
    changed, moved, added, removed = [], [], [], []
    for k, x in kb.items():
        if k not in ka:
            added.append(k)
            continue
        y = ka[k]
        ox = {kk: x.option.get(kk) for kk in (option_keys or x.option.keys())}
        oy = {kk: y.option.get(kk) for kk in (option_keys or y.option.keys())}
        if ox != oy:
            changed.append({"task": k, "from": oy, "to": ox})
        elif abs(x.start - y.start) > start_tol:
            moved.append({"task": k, "shift_min": round(x.start - y.start, 1)})
    removed = [k for k in ka if k not in kb]
    return {
        "changed": changed,
        "moved": moved,
        "added": added,
        "removed": removed,
        "n_changed": len(changed) + len(moved),
    }


@dataclass(frozen=True, slots=True)
class KPISpec:
    name: str
    unit: str
    direction: Literal["min", "max"]
    description: str = ""
    primary: bool = False
    # "Materiality unit": relative change is improvement / max(|baseline|, scale). Stops a KPI whose
    # baseline is ~0 (e.g. zero tardiness) from producing infinite relative changes.
    scale: float = 1.0

    def better(self, a: float, b: float) -> bool:
        """True if value ``a`` is strictly better than ``b``."""
        return a < b if self.direction == "min" else a > b

    def improvement(self, value: float, baseline: float) -> float:
        """Signed improvement (positive = better) in the KPI's own unit."""
        return baseline - value if self.direction == "min" else value - baseline


@dataclass(frozen=True)
class Profile:
    """An operator priority profile. Weights are over KPI names and apply to *relative* change
    vs. the baseline, so units never get added together (fixes the deck's w1D+...+w6S issue)."""

    name: str
    weights: dict[str, float]
    description: str = ""


@dataclass(slots=True)
class Event:
    """A disruption or new information (vessel delay, crane hazard, RFQ arrival...)."""

    kind: str
    target: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    time: float = 0.0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
