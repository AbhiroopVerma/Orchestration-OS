"""Independent validator for factory plans (no shared code with the planner).

Errors: unknown/missing/duplicate operations, ineligible machine, operation shorter than the machine's
nominal time, precedence broken, start before job release, machine overlap (incl. PM and downtime),
in-progress operation moved, PM on an unknown machine, precedence cycle across machines.
Warnings: jobs planned late, risky machine run without PM in the next 24 h.
"""

from __future__ import annotations

from ...kernel.types import Plan, Severity, Violation
from .model import FactoryState

E, W = Severity.ERROR, Severity.WARNING


def validate(st: FactoryState, plan: Plan) -> list[Violation]:
    out: list[Violation] = []
    jobs = {j.id: j for j in st.open_jobs() if j.remaining_ops}
    ops = {o.id: o for j in jobs.values() for o in j.remaining_ops}
    machines = {m.id: m for m in st.machines}
    seen: dict[str, tuple[str, float, float]] = {}
    for a in plan.assignments:
        oid = a.sub_id
        if oid not in ops:
            out.append(Violation("unknown_op", E, f"{a.key}: not an open operation", a.task_id))
            continue
        if oid in seen:
            out.append(Violation("duplicate_op", E, f"{oid} scheduled twice", a.task_id))
        m = a.option.get("machine")
        o = ops[oid]
        if m not in machines:
            out.append(Violation("unknown_machine", E, f"{oid}: machine {m} does not exist", a.task_id))
            continue
        if m not in o.durations:
            out.append(Violation("ineligible", E, f"{oid} cannot run on {m} (eligible: {', '.join(o.durations)})",
                                 a.task_id))
            continue
        j = jobs[o.job_id]
        nominal = o.durations[m]
        if j.in_progress and j.ops[j.ops_done].id == oid:
            pm_, rem = j.in_progress
            if m != pm_:
                out.append(Violation("in_progress_moved", E, f"{oid} is running on {pm_}; plan moves it to {m}",
                                     a.task_id))
            nominal = rem
        elif a.start < j.release - 1e-6:
            out.append(Violation("before_release", E, f"{oid} starts {st.clock(a.start)} before release "
                                 f"{st.clock(j.release)}", a.task_id))
        if a.end - a.start < nominal * 0.98 - 1e-6:
            out.append(Violation("too_short", E, f"{oid} on {m}: {a.end - a.start:.0f} min < nominal {nominal:.0f}",
                                 a.task_id))
        if a.start < st.now - 1e-6:
            out.append(Violation("in_past", E, f"{oid} starts before now", a.task_id))
        seen[oid] = (m, a.start, a.end)
    for oid, o in ops.items():
        if oid not in seen:
            out.append(Violation("missing_op", E, f"{oid} ({o.job_id}) has no assignment", o.job_id))
    # precedence within jobs
    for j in jobs.values():
        rem = j.remaining_ops
        for o1, o2 in zip(rem, rem[1:], strict=False):
            if o1.id in seen and o2.id in seen and seen[o2.id][1] < seen[o1.id][2] - 1e-6:
                out.append(Violation("precedence", E, f"{o2.id} starts {st.clock(seen[o2.id][1])} before {o1.id} "
                                     f"ends {st.clock(seen[o1.id][2])}", j.id))
    # machine overlap incl. PM and downtime
    blocks: dict[str, list[tuple[float, float, str]]] = {m: [] for m in machines}
    for oid, (m, s, e) in seen.items():
        blocks[m].append((s, e, oid))
    for d in plan.extras.get("pm", []):
        if d.get("machine") not in machines:
            out.append(Violation("unknown_pm_machine", E, f"PM on unknown machine {d.get('machine')}"))
            continue
        mc = machines[d["machine"]]
        if d["end"] - d["start"] < mc.pm_duration_min - 1e-6:
            out.append(Violation("pm_short", E, f"PM on {mc.id} shorter than {mc.pm_duration_min:.0f} min"))
        blocks[d["machine"]].append((d["start"], d["end"], f"PM:{d['machine']}"))
    for mid, mc in machines.items():
        if mc.down_until is not None and mc.down_until > st.now:
            blocks[mid].append((st.now, mc.down_until, f"DOWN:{mid}"))
    for mid, bl in blocks.items():
        bl.sort()
        for (_s1, e1, x1), (s2, _e2, x2) in zip(bl, bl[1:], strict=False):
            if s2 < e1 - 1e-6:
                out.append(Violation("machine_overlap", E, f"{mid}: {x1} until {st.clock(e1)} overlaps {x2} from "
                                     f"{st.clock(s2)}"))
    # lateness and health advisories
    for j in jobs.values():
        last = j.remaining_ops[-1].id
        if last in seen and not j.is_rfq and seen[last][2] > j.due + 1e-6:
            out.append(Violation("late", W, f"{j.id} ({j.customer}) planned {(seen[last][2] - j.due) / 60:.1f} h late",
                                 j.id))
    pm_m = {d["machine"]: d["start"] for d in plan.extras.get("pm", [])}
    for mc in machines.values():
        if mc.p_fail(24.0) > st.params.risky_p_fail_24h and pm_m.get(mc.id, 1e18) > st.now + 24 * 60:
            used = any(m == mc.id for (m, _, _) in seen.values())
            if used:
                out.append(Violation("machine_risk", W, f"{mc.id} P(fail 24h)={mc.p_fail(24.0):.0%} with no PM "
                                     f"planned in the next 24 h"))
    return out
