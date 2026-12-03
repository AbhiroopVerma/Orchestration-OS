"""Disruption / new-information events for the port domain. ``apply_event`` never mutates its input."""

from __future__ import annotations

from ...kernel.types import Event
from .model import TerminalState, Vessel


def apply_event(st: TerminalState, ev: Event) -> TerminalState:
    s = st.clone()
    k, prm = ev.kind, ev.params
    if k == "eta_update":
        v = s.vessel(ev.target)
        if "eta" in prm:
            v.eta = float(prm["eta"])
        else:
            v.eta += float(prm.get("delay_min", 0.0))
        if "eta_sd_min" in prm:
            v.eta_sd_min = float(prm["eta_sd_min"])
    elif k == "qc_hazard":  # hazard multiplied by factor at every age: scale /= factor^(1/k)
        q = s.qc(ev.target)
        q.weibull_scale_h /= float(prm.get("factor", 2.0)) ** (1.0 / q.weibull_k)
    elif k == "qc_down":
        q = s.qc(ev.target)
        q.down_until = s.now + float(prm.get("duration_min", 120.0))
    elif k == "yard_surge":
        b = s.block(ev.target)
        if "util" in prm:
            b.occupancy_teu = float(prm["util"]) * b.capacity_teu
        b.occupancy_teu += float(prm.get("teu", 0.0))
        if "bg_teu_per_h" in prm:
            b.bg_teu_per_h = float(prm["bg_teu_per_h"])
    elif k == "agv_battery":
        lo, hi = prm.get("range", (0.2, 0.3))
        n = int(prm.get("n", 10))
        for i, a in enumerate(s.agvs[:n]):
            a.battery = lo + (hi - lo) * (i / max(1, n - 1))
    elif k == "agv_down":
        n = int(prm.get("n", 5))
        s.agvs = s.agvs[: max(1, len(s.agvs) - n)]
    elif k == "new_call":  # what-if: can we accept an extra call?
        s.vessels.append(Vessel(**prm["vessel"]))
    elif k == "batch":  # several events at once
        for sub in prm["events"]:
            s = apply_event(s, sub if isinstance(sub, Event) else Event(**sub))
    else:
        raise ValueError(f"unknown port event kind {k!r}")
    return s


def deck_events() -> Event:
    """The 11:40 disruption from the pitch deck, as one batch event."""
    return Event(
        kind="batch",
        note="11:40: Vessel A +52 min; QC07 hazard up; yard YC surge; 18 AGVs low battery",
        params={"events": [
            Event("eta_update", "VA", {"delay_min": 52.0, "eta_sd_min": 20.0}, note="Vessel A arrival delayed"),
            Event("qc_hazard", "QC07", {"factor": 6.0}, note="QC07 vibration trend: hazard x6"),
            Event("yard_surge", "YC", {"teu": 300.0, "bg_teu_per_h": 40.0}, note="gate surge into YC"),
            Event("agv_battery", None, {"n": 18, "range": (0.21, 0.29)}, note="18 AGVs need charge within 90 min"),
        ]},
    )
