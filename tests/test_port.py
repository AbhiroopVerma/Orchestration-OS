import copy

import numpy as np
import pytest

from oos.domains.port import (
    PROFILES,
    PortDomain,
    PortSim,
    apply_event,
    cpsat,
    deck_events,
    deck_scenario,
    make_scenario,
    rule_plan,
    simulate,
    validate,
)
from oos.domains.port.planning import PlanningConfig, PortPlanningModel, anneal
from oos.kernel import Event, Orchestrator, Severity


def errors(vs):
    return [v for v in vs if v.severity == Severity.ERROR]


@pytest.fixture(scope="module")
def deck():
    st0 = deck_scenario()
    inc = rule_plan(st0, None, pid="incumbent")
    st = apply_event(st0, deck_events())
    return st0, st, inc


def test_rule_plan_is_valid(deck):
    st0, _, inc = deck
    assert errors(validate(st0, inc)) == []
    assert {a.task_id for a in inc.assignments} == {v.id for v in st0.vessels if v.status != "done"}


def test_apply_event_does_not_mutate(deck):
    st0, st, _ = deck
    assert st0.vessel("VA").eta == 60.0
    assert st.vessel("VA").eta == 112.0
    assert st.qc("QC07").weibull_scale_h < st0.qc("QC07").weibull_scale_h


def test_sim_deterministic_and_crn(deck):
    _, st, inc = deck
    a = simulate(st, inc, 3)
    b = simulate(st, inc, 3)
    assert a == b
    # common random numbers: arrival draws do not depend on the plan
    other = rule_plan(st, inc, pid="other", std_cranes=3)
    s1, s2 = PortSim(st, inc, 5), PortSim(st, other, 5)
    arr1 = {k: c.arrival for k, c in s1.calls.items()}
    arr2 = {k: c.arrival for k, c in s2.calls.items()}
    assert arr1 == arr2


def test_single_vessel_calibration():
    """With ample AGVs, the twin's call duration should match the planning model within ~10%."""
    from oos.domains.port.model import Vessel

    st = make_scenario(1)
    st.vessels = [Vessel("T1", "MV T", "X", 300, 13, 600, 600, eta=0, eta_sd_min=0, etd=10000, max_qc=6,
                         export_block="YB")]
    for a in st.agvs:
        a.battery = 0.9
    p = rule_plan(st, None, std_cranes=4)
    a = p.assignments[0]
    turn = np.mean([simulate(st, p, s)["turnaround_h"] * 60 for s in range(3)])
    assert abs(turn - (a.end - a.start)) / (a.end - a.start) < 0.10


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_annealer_outputs_validate(seed):
    st = make_scenario(seed)
    inc = rule_plan(st, None)
    m = PortPlanningModel(st, inc, PlanningConfig())
    sch = anneal(m, {"tard_w": 1.0, "wait": 0.3}, m.choice_from_plan(inc), iters=400, seed=seed)
    plan = m.to_plan(sch, "sa", "sa")
    # the planner's margins (95% yard, 85% yard cranes) are stricter than the validator's hard limits, so a
    # vessel it flags may still be valid; what must never happen is a hard error the planner did not flag
    vs = errors(validate(st, plan))
    assert vs == [] or sch.infeasible
    assert vs == []


def test_validator_catches_mutations(deck):
    st0, _, inc = deck
    rng = np.random.default_rng(0)
    # 1) berth overlap: put two calls on the same berth at the same time
    p = copy.deepcopy(inc)
    exp = [a for a in p.assignments if st0.vessel(a.task_id).status == "expected"]
    exp[1].option["berth"] = exp[0].option["berth"]
    exp[1].start, exp[1].end = exp[0].start, exp[0].end
    assert any(v.code == "berth_overlap" for v in validate(st0, p))
    # 2) mega vessel on a shallow berth
    p = copy.deepcopy(inc)
    a = next(a for a in p.assignments if a.task_id == "VA")
    a.option["berth"] = "B2"  # 16 m depth < 16 m draft + 1 m UKC
    assert any(v.code == "draft" for v in validate(st0, p))
    # 3) too many cranes
    p = copy.deepcopy(inc)
    p.assignments[3].option["cranes"] = 99
    assert any(v.code == "crane_count" for v in validate(st0, p))
    # 4) missing vessel
    p = copy.deepcopy(inc)
    p.assignments.pop(int(rng.integers(len(p.assignments))))
    assert any(v.code == "missing_vessel" for v in validate(st0, p))
    # 5) moving a vessel that is alongside
    p = copy.deepcopy(inc)
    a = next(a for a in p.assignments if st0.vessel(a.task_id).status == "berthed")
    a.option["berth"] = next(b.id for b in st0.berths if b.id != a.option["berth"])
    assert any(v.code == "frozen_moved" for v in validate(st0, p))


def test_calibration_factor_bounds(deck):
    _, st, inc = deck
    f = PortDomain().calibrate(st, inc, seeds=1)
    assert 1.0 <= f <= 2.5


def test_neighbors_are_valid(deck):
    _, st, inc = deck
    dom = PortDomain()
    ns = dom.neighbors(st, inc, inc, np.random.default_rng(0), 6)
    assert len(ns) == 6
    for p in ns:
        assert errors(validate(st, p)) == []


@pytest.mark.skipif(not cpsat.available(), reason="ortools not installed")
def test_cpsat_solution_validates(deck):
    _, st, inc = deck
    m = PortPlanningModel(st, inc, PlanningConfig(agv_hard=True))
    sch = cpsat.solve(m, {"tard_w": 1.0, "wait": 0.3, "changes": 0.2}, incumbent=inc, time_limit=10, workers=4)
    assert sch is not None
    plan = m.to_plan(sch, "cp", "cpsat")
    assert errors(validate(st, plan)) == []
    # CP-SAT must be at least as good as the annealer on the planning objective it optimises
    sa = anneal(m, {"tard_w": 1.0, "wait": 0.3, "changes": 0.2}, m.choice_from_plan(inc), iters=1500)
    assert sch.terms["tard_w"] <= sa.terms["tard_w"] * 1.05 + 60


@pytest.mark.slow
def test_orchestrator_end_to_end(deck):
    st0, _, inc = deck
    dom = PortDomain(twin_rounds=1, twin_batch=2, twin_seeds=2, workers=1, sa_iters=300)
    orch = Orchestrator(dom, PROFILES, n_seeds=3, workers=1, solver="sa", time_limit=2)
    st, rec = orch.step(st0, inc, deck_events())
    assert rec.selection.recommended_id in {p.id for p in rec.candidates}
    assert rec.explanation.source == "template" and rec.explanation.unsupported_numbers == []
    assert "Recommendation" in rec.explanation.text
    new, vs = orch.decide(rec, "approve")
    assert errors(vs) == []
    assert orch.audit.decisions()[0]["decision"] == "approve"
    # edits that break hard constraints are refused
    bad = copy.deepcopy(new)
    bad.assignments[0].option["cranes"] = 99
    kept, vs = orch.decide(rec, "edit", edited_plan=bad)
    assert kept.id == rec.incumbent_id and errors(vs)


def test_unknown_event_rejected(deck):
    st0, _, _ = deck
    with pytest.raises(ValueError):
        apply_event(st0, Event("teleport"))
