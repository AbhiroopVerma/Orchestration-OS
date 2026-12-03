"""Independent plan validator for the port domain.

Deliberately shares no code with ``planning.py``: it re-derives everything from the raw state and checks
the plan with an exact event sweep (no time grid). It is used for (a) every solver output (tests assert
zero errors), (b) operator-edited plans in the UI, (c) mutation tests that must be caught.

Hard errors (plan may not be recommended):
  unknown/missing vessel, unknown berth/yard, berth length or depth, crane count out of range,
  berth overlap (incl. clearance gap), QC zone capacity exceeded, yard block over capacity, start before
  arrival is possible for a berthed vessel change, frozen (berthed) vessel moved.
Warnings (shown to operator):
  AGV demand above available fleet, start earlier than announced ETA, planned duration faster than the
  nominal crane rate allows, yard block above the operating threshold, high-hazard crane zone heavily used.
"""

from __future__ import annotations

from ...kernel.types import Plan, Severity, Violation
from .model import TerminalState

E, W = Severity.ERROR, Severity.WARNING


def _sweep_max(intervals: list[tuple[float, float, float]]) -> tuple[float, float]:
    """Max concurrent sum of demand over [s, e) intervals; returns (max, time)."""
    ev = []
    for s, e, d in intervals:
        if e > s:
            ev.append((s, 1, d))
            ev.append((e, 0, -d))  # ends sort before starts at equal time
    ev.sort(key=lambda x: (x[0], x[1]))
    cur = best = 0.0
    t_best = 0.0
    for t, _, d in ev:
        cur += d
        if cur > best + 1e-9:
            best, t_best = cur, t
    return best, t_best


def validate(st: TerminalState, plan: Plan) -> list[Violation]:
    p = st.params
    out: list[Violation] = []
    berths = {b.id: b for b in st.berths}
    blocks = {y.id: y for y in st.blocks}
    vessels = {v.id: v for v in st.vessels if v.status != "done"}
    holds = set(plan.extras.get("holds", []))
    seen = set()
    for a in plan.assignments:
        v = vessels.get(a.task_id)
        if v is None:
            out.append(Violation("unknown_vessel", E, f"{a.task_id} is not an active vessel", a.task_id))
            continue
        if a.task_id in seen:
            out.append(Violation("duplicate", E, f"{a.task_id} assigned twice", a.task_id))
        seen.add(a.task_id)
        b = berths.get(a.option.get("berth"))
        y = blocks.get(a.option.get("yard"))
        k = a.option.get("cranes")
        if b is None:
            out.append(Violation("unknown_berth", E, f"{v.id}: berth {a.option.get('berth')} does not exist", v.id))
            continue
        if y is None:
            out.append(Violation("unknown_yard", E, f"{v.id}: yard block {a.option.get('yard')} does not exist", v.id))
        if v.length_m + p.berth_clearance_m > b.length_m:
            out.append(Violation("berth_length", E, f"{v.id} ({v.length_m:.0f} m) too long for {b.id} "
                                 f"({b.length_m:.0f} m incl. {p.berth_clearance_m:.0f} m clearance)", v.id, a.start))
        if v.draft_m + p.ukc_m > b.depth_m:
            out.append(Violation("draft", E, f"{v.id} draft {v.draft_m} m + UKC {p.ukc_m} m exceeds {b.id} depth "
                                 f"{b.depth_m} m", v.id, a.start))
        zone_n = sum(q.zone == b.zone for q in st.qcs)
        if not isinstance(k, int) or k < 1 or k > v.max_qc or k > zone_n:
            out.append(Violation("crane_count", E, f"{v.id}: {k} cranes outside 1..min(max_qc={v.max_qc}, zone={zone_n})",
                                 v.id))
            continue
        if a.end <= a.start:
            out.append(Violation("duration", E, f"{v.id}: end before start", v.id))
        if v.status == "berthed":
            if b.id != v.berth:
                out.append(Violation("frozen_moved", E, f"{v.id} is alongside {v.berth}; plan moves it to {b.id}", v.id))
            if a.start > st.now + 1e-6:
                out.append(Violation("frozen_start", W, f"{v.id} is alongside but planned to restart later", v.id))
        elif a.start < v.eta - 1e-6:
            out.append(Violation("before_eta", W, f"{v.id} planned at {st.clock(a.start)} before announced ETA "
                                 f"{st.clock(v.eta)}", v.id, a.start))
        rate = sum(q.rate_mph for q in st.qcs if q.zone == b.zone) / max(1, zone_n)
        nominal = v.moves_remaining / (k * rate) * 60.0
        if a.end - a.start < nominal * 0.95:
            out.append(Violation("too_fast", W, f"{v.id}: {a.end - a.start:.0f} min planned, nominal crane rate needs "
                                 f">= {nominal:.0f} min", v.id))
    for vid, v in vessels.items():
        if vid not in seen:
            out.append(Violation("missing_vessel", E, f"{vid} ({v.name}) has no assignment", vid))

    asg = [a for a in plan.assignments if a.task_id in vessels and a.option.get("berth") in berths]
    # berth overlap (with clearance gap)
    for bid in berths:
        xs = sorted((a for a in asg if a.option["berth"] == bid), key=lambda a: a.start)
        for x1, x2 in zip(xs, xs[1:], strict=False):
            if x2.start < x1.end + p.berth_gap_min - 1e-6:
                out.append(Violation("berth_overlap", E, f"{bid}: {x1.task_id} until {st.clock(x1.end)} overlaps "
                                     f"{x2.task_id} from {st.clock(x2.start)} (gap {p.berth_gap_min:.0f} min)",
                                     x2.task_id, x2.start))
    # QC zone capacity, time-varying (down cranes and holds reduce availability)
    for z in st.zones:
        ivs = [(a.start, a.end, float(a.option["cranes"])) for a in asg if berths[a.option["berth"]].zone == z]
        for q in st.qcs:
            if q.zone != z:
                continue
            if q.id in holds:
                ivs.append((st.now, st.now + q.inspection_min, 1.0))
            elif q.down_until is not None and q.down_until > st.now:
                ivs.append((st.now, q.down_until, 1.0))
        n = sum(q.zone == z for q in st.qcs)
        peak, t = _sweep_max(ivs)
        if peak > n + 1e-9:
            out.append(Violation("qc_capacity", E, f"zone {z}: {peak:.0f} cranes needed at {st.clock(t)}, {n} exist "
                                 f"(incl. unavailable/held)", None, t))
    # AGV demand (warning: the twin will slow down rather than break)
    fleet = len(st.agvs)
    ivs = []
    for a in asg:
        b, y = berths[a.option["berth"]], blocks.get(a.option["yard"])
        if y is None:
            continue
        d = abs(b.x - y.x) + y.y
        cyc = 2 * d / p.agv_speed_mps / 60.0 + 60.0 / 22.0 + 2 * p.agv_handover_min
        rate = 28.0 * (1 - p.qc_interference * (a.option["cranes"] - 1))
        ivs.append((a.start, a.end, a.option["cranes"] * cyc / (60.0 / rate) * a.option.get("agv_level", 1.0)))
    peak, t = _sweep_max(ivs)
    if peak > fleet * (1 - p.charging_reserve_frac) + 1e-9:
        out.append(Violation("agv_demand", W, f"AGV demand ~{peak:.0f} at {st.clock(t)} exceeds usable fleet "
                             f"{fleet * (1 - p.charging_reserve_frac):.0f}; cranes will wait for AGVs", None, t))
    # yard-crane throughput per block (warning: queues build, AGV cycles stretch)
    for yid, y in blocks.items():
        ivs = []
        for a in asg:
            v = vessels[a.task_id]
            if a.end <= a.start:
                continue
            mph = v.moves_remaining / ((a.end - a.start) / 60.0)
            disc = max(0, v.moves_discharge - v.moves_done) / max(1, v.moves_remaining)
            if a.option.get("yard") == yid:
                ivs.append((a.start, a.end, mph * disc))
            if (v.export_block or a.option.get("yard")) == yid:
                ivs.append((a.start, a.end, mph * (1 - disc)))
        peak, t = _sweep_max(ivs)
        cap = y.n_asc * y.asc_mph
        if peak > cap:
            out.append(Violation("asc_overload", W, f"{yid}: ~{peak:.0f} moves/h at {st.clock(t)} vs yard-crane "
                                 f"capacity {cap:.0f}/h; expect queues", None, t))
    # yard capacity: import stock counted at end of each call; background gate flow included
    for yid, y in blocks.items():
        inc = sorted((a.end, vessels[a.task_id].moves_discharge * p.teu_per_move)
                     for a in asg if a.option.get("yard") == yid and vessels[a.task_id].status != "berthed")
        occ = y.occupancy_teu
        for s, teu in inc:
            occ_t = occ + teu + y.bg_teu_per_h * (s - st.now) / 60.0
            occ += teu
            if occ_t > y.capacity_teu + 1e-6:
                out.append(Violation("yard_capacity", E, f"{yid} would hold {occ_t:.0f} TEU > capacity "
                                     f"{y.capacity_teu:.0f} after {st.clock(s)}", None, s))
                break
            if occ_t > y.capacity_teu * p.yard_max_util:
                out.append(Violation("yard_high", W, f"{yid} projected at {occ_t / y.capacity_teu:.0%} after "
                                     f"{st.clock(s)} (threshold {p.yard_max_util:.0%})", None, s))
                break
    # held cranes must exist
    for h in holds:
        if h not in {q.id for q in st.qcs}:
            out.append(Violation("unknown_hold", E, f"hold on unknown crane {h}"))
    # crane health advisory
    for z in st.zones:
        risky = [q for q in st.qcs if q.zone == z and q.id not in holds and q.p_fail(12.0) > 0.25]
        if risky:
            out.append(Violation("crane_risk", W, f"zone {z}: " + ", ".join(f"{q.id} P(fail 12h)={q.p_fail(12.0):.0%}"
                                                                           for q in risky) + " remains in service"))
    return out
