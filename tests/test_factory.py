import copy

import numpy as np
import pytest

from oos.domains.factory import (
    PROFILES,
    FactoryDomain,
    FactorySim,
    apply_event,
    dispatch_plan,
    first_build_events,
    first_build_scenario,
    make_factory,
    menu_table,
    quote,
    quote_menu,
    sample_rfq,
    simulate,
    validate,
)
from oos.domains.factory import cpsat as fcpsat
from oos.domains.factory.planning import FactoryPlanningModel, FPlanningConfig, anneal
from oos.kernel import Orchestrator, Severity


def errors(vs):
    return [v for v in vs if v.severity == Severity.ERROR]


@pytest.fixture(scope="module")
def fb():
    st0 = first_build_scenario()
    inc = dispatch_plan(st0, None, "fifo", pid="incumbent")
    st = apply_event(st0, first_build_events())
    return st0, st, inc


@pytest.mark.parametrize("seed", range(5))
def test_rules_valid_on_random_factories(seed):
    st = make_factory(seed)
    for rule in ("fifo", "edd", "wslack"):
        assert errors(validate(st, dispatch_plan(st, None, rule))) == []


def test_in_progress_ops_on_distinct_machines():
    for seed in range(10):
        st = make_factory(seed)
        ms = [j.in_progress[0] for j in st.jobs if j.in_progress]
        assert len(ms) == len(set(ms))


@pytest.mark.parametrize("seed", range(3))
def test_annealer_valid(seed):
    st = make_factory(seed)
    inc = dispatch_plan(st, None, "fifo")
    risky = tuple(m.id for m in st.machines[:2])
    m = FactoryPlanningModel(st, inc, FPlanningConfig(pm_machines=risky))
    sch, state = anneal(m, {"tard_cost": 1.0, "risk_cost": 1.0, "pm_cost": 1.0}, m.choice_from_plan(inc), iters=500)
    plan = m.to_plan(sch, "sa", "sa", state[2])
    assert errors(validate(st, plan)) == []
    assert sch.cost <= m.schedule(*m.choice_from_plan(inc)).cost + 1e-9


def test_sim_deterministic_and_precedence(fb):
    _, st, inc = fb
    assert simulate(st, inc, 4) == simulate(st, inc, 4)
    sim = FactorySim(st, inc, 1)
    sim.run()
    for j in sim.jobs.values():
        ends = [sim.finish[o.id] for o in j.remaining_ops]
        assert ends == sorted(ends)


def test_pm_reduces_breakdowns(fb):
    """The maintenance trade-off must be real in the twin: PM on the risky mill cuts its failures."""
    _, st, _ = fb
    dom = FactoryDomain(twin_rounds=0)
    cands = {p.id: p for p in dom.candidates(st, dispatch_plan(st, None, "edd"), PROFILES, solver="sa")}
    no_pm, pm = cands["M3-no-PM"], cands["M3-PM-in-8h"]
    f0 = np.mean([simulate(st, no_pm, s)["failures"] for s in range(40)])
    f1 = np.mean([simulate(st, pm, s)["failures"] for s in range(40)])
    assert f1 < f0


def test_validator_catches_mutations(fb):
    st0, _, inc = fb
    p = copy.deepcopy(inc)
    a = next(a for a in p.assignments if len(st0.job(a.task_id).ops[0].durations) > 0 and a.sub_id.endswith(".2"))
    a.option["machine"] = "H1" if "H1" not in st0.job(a.task_id).ops[1].durations else "Q1"
    assert any(v.code in ("ineligible",) for v in validate(st0, p))
    p = copy.deepcopy(inc)
    j = next(j for j in st0.jobs if len(j.remaining_ops) >= 2 and not j.in_progress)
    by = p.by_key()
    a2 = by[f"{j.id}/{j.remaining_ops[1].id}"]
    a1 = by[f"{j.id}/{j.remaining_ops[0].id}"]
    dur = a2.end - a2.start
    a2.start, a2.end = a1.start, a1.start + dur
    assert any(v.code == "precedence" for v in validate(st0, p))
    p = copy.deepcopy(inc)
    p.assignments.pop()
    assert any(v.code == "missing_op" for v in validate(st0, p))


def test_orchestrator_factory(fb):
    st0, _, inc = fb
    dom = FactoryDomain(twin_rounds=2, twin_batch=3, twin_seeds=3, workers=1, sa_iters=400)
    orch = Orchestrator(dom, PROFILES, n_seeds=10, workers=1, solver="sa", time_limit=3)
    st, rec = orch.step(st0, inc, first_build_events())
    assert all(errors(rec.violations[p.id]) == [] for p in rec.candidates)
    assert rec.selection.recommended_id != inc.id  # FIFO incumbent is clearly beatable
    assert rec.report.plans[rec.selection.recommended_id].p_better >= 0.7


def test_quote_and_menu(fb):
    _, st, inc = fb
    dom = FactoryDomain(twin_rounds=0, sa_iters=400)
    plan = dispatch_plan(st, None, "edd")
    q = quote(dom, st, plan, sample_rfq(), n_seeds=8, workers=1)
    assert q.floor <= q.price <= q.ceiling
    assert q.lead_time_h >= q.completion_quantiles_h["p50"]
    assert q.displacement_ci[0] <= q.displacement_cost <= q.displacement_ci[1]
    menu = quote_menu(dom, st, plan, sample_rfq(), n_seeds=6, workers=1, expedite_fracs=(0.5,))
    assert len(menu) == 2 and "option" in menu_table(menu)
    # with a win model, price is optimised inside [floor, ceiling]
    q2 = quote(dom, st, plan, sample_rfq(), n_seeds=6, workers=1,
               win_model=lambda price, lead: 1.0 / (1.0 + np.exp((price / q.direct_cost - 1.3) * 8)))
    assert q2.floor <= q2.price <= q2.ceiling and q2.win_prob is not None


@pytest.mark.skipif(not fcpsat.available(), reason="ortools not installed")
def test_factory_cpsat_valid(fb):
    _, st, inc = fb
    m = FactoryPlanningModel(st, inc, FPlanningConfig(pm_machines=("M3",)))
    sch = fcpsat.solve(m, {"tard_cost": 1.0, "risk_cost": 1.0, "pm_cost": 1.0}, time_limit=10, workers=4)
    assert sch is not None
    plan = m.to_plan(sch, "cp", "cpsat", {"M3": "asap"})
    assert errors(validate(st, plan)) == []
