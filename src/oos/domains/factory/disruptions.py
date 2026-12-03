"""Factory events: machine health/availability, orders, RFQs, rush and material delays."""

from __future__ import annotations

from ...kernel.types import Event
from .model import FactoryState, Job


def apply_event(st: FactoryState, ev: Event) -> FactoryState:
    s = st.clone()
    k, prm = ev.kind, ev.params
    if k == "machine_hazard":  # e.g. vibration trend: hazard x factor
        m = s.machine(ev.target)
        m.weibull_scale_h /= float(prm.get("factor", 2.0)) ** (1.0 / m.weibull_k)
    elif k == "machine_age":
        s.machine(ev.target).age_h = float(prm["age_h"])
    elif k == "machine_down":
        s.machine(ev.target).down_until = s.now + float(prm.get("duration_min", 240.0))
    elif k in ("new_order", "rfq"):
        j = prm["job"]
        j = j if isinstance(j, Job) else Job(**j)
        if k == "rfq":
            j.is_rfq = True
        s.jobs.append(j)
    elif k == "rush":
        j = s.job(ev.target)
        j.due = float(prm.get("due", j.due - float(prm.get("advance_min", 1440))))
        j.weight = float(prm.get("weight", j.weight))
    elif k == "material_delay":
        j = s.job(ev.target)
        j.release = max(j.release, s.now) + float(prm.get("delay_min", 480))
    elif k == "cancel":
        s.job(ev.target).status = "done"
    elif k == "batch":
        for sub in prm["events"]:
            s = apply_event(s, sub if isinstance(sub, Event) else Event(**sub))
    else:
        raise ValueError(f"unknown factory event kind {k!r}")
    return s


def first_build_events() -> Event:
    return Event("batch", note="M3 vibration trend raises failure hazard; J05 becomes a rush order", params={
        "events": [
            Event("machine_hazard", "M3", {"factor": 3.0}, note="M3 hazard x3 (vibration trend)"),
            Event("rush", "J05", {"advance_min": 720, "weight": 80.0}, note="customer pulls J05 forward 12 h"),
        ]})
