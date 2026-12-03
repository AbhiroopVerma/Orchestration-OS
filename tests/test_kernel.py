import numpy as np
import pytest

from oos.kernel.des import Environment, Resource, Store
from oos.kernel.evaluator import bootstrap_ci, wilson
from oos.kernel.explain import render_template, verify_numbers
from oos.kernel.pareto import pareto_front, profile_score
from oos.kernel.rng import Streams, weibull_prob_fail, weibull_residual
from oos.kernel.types import Assignment, KPISpec, Plan, Profile, plan_diff


def test_streams_are_reproducible_and_independent():
    a = Streams(3).get("eta", "V1").normal(size=5)
    b = Streams(3).get("eta", "V1").normal(size=5)
    c = Streams(3).get("eta", "V2").normal(size=5)
    assert np.allclose(a, b)
    assert not np.allclose(a, c)
    # consuming one stream does not shift another (the CRN property)
    s1 = Streams(9)
    s1.get("x").normal(size=100)
    y1 = s1.get("y").normal()
    y2 = Streams(9).get("y").normal()
    assert y1 == y2


def test_weibull_residual_conditional():
    rng = np.random.default_rng(0)
    draws = np.array([weibull_residual(rng, 2.0, 100.0, 80.0) for _ in range(20000)])
    p_emp = (draws <= 20).mean()
    assert abs(p_emp - weibull_prob_fail(2.0, 100.0, 80.0, 20.0)) < 0.02


def test_des_timeouts_resources_and_store():
    env = Environment()
    log = []
    res = Resource(env, 1)

    def user(name, hold):
        req = res.request()
        yield req
        log.append((env.now, name, "start"))
        yield env.timeout(hold)
        res.release()
        log.append((env.now, name, "end"))

    env.process(user("a", 5))
    env.process(user("b", 3))
    env.run()
    assert log == [(0, "a", "start"), (5, "a", "end"), (5, "b", "start"), (8, "b", "end")]

    env = Environment()
    store = Store(env, [10, 20, 30])
    got = []

    def taker(pick):
        item = yield store.get(lambda items: items.index(pick) if pick in items else None)
        got.append((env.now, item))

    env.process(taker(30))
    env.process(taker(40))
    env.run(until=1)
    store.put(40)
    env.run()
    assert got == [(0, 30), (1, 40)]


def test_process_return_value_and_all_of():
    env = Environment()

    def child(d):
        yield env.timeout(d)
        return d * 2

    def parent():
        vals = yield env.all_of([env.process(child(1)), env.process(child(3))])
        return vals

    p = env.process(parent())
    env.run()
    assert p.value == [2, 6] and env.now == 3


def test_stats_helpers():
    lo, hi = bootstrap_ci(np.arange(100.0))
    assert lo < 49.5 < hi
    lo, hi = wilson(8, 10)
    assert 0.4 < lo < 0.8 < hi <= 1


def test_pareto_and_profile():
    specs = [KPISpec("delay", "min", "min"), KPISpec("energy", "kWh", "min", scale=10)]
    means = {"a": {"delay": 10, "energy": 50}, "b": {"delay": 20, "energy": 40}, "c": {"delay": 25, "energy": 60}}
    assert set(pareto_front(means, specs)) == {"a", "b"}
    sp = {s.name: s for s in specs}
    prof = Profile("p", {"delay": 1.0})
    assert profile_score(means["a"], means["c"], prof, sp) > 0
    assert profile_score(means["c"], means["c"], prof, sp) == 0


def test_plan_diff():
    a = Plan("a", "x", [Assignment("V1", {"berth": "B1"}, 0, 10), Assignment("V2", {"berth": "B2"}, 0, 10)])
    b = Plan("b", "x", [Assignment("V1", {"berth": "B3"}, 0, 10), Assignment("V2", {"berth": "B2"}, 60, 70)])
    d = plan_diff(a, b)
    assert d["n_changed"] == 2 and d["changed"][0]["task"] == "V1"


def test_verify_numbers():
    facts = {"x": 23.456, "note": "V07 delayed 52 min", "ci_level": 95}
    assert verify_numbers("cuts delay by 23.5 min (95% CI), V07 +52", facts) == []
    assert verify_numbers("cuts delay by 31 min", facts) == ["31"]


@pytest.mark.parametrize("keep", [True, False])
def test_template_renders(keep):
    k = {"name": "d", "label": "Delay", "unit": "min", "delta": -5.0, "delta_lo": -7.0, "delta_hi": -3.0,
         "mean": 10.0, "worse": False}
    facts = {
        "ci_level": 95, "n_seeds": 10, "profile": "balanced", "primary": "d", "primary_label": "Delay",
        "keep_current": keep, "reason": "test", "needs_review": False,
        "baseline": {"id": "inc", "label": "inc"},
        "recommended": {"id": "p", "label": "p", "source": "sa", "kpis": [k],
                        "p_better": {"p": 0.9, "lo": 0.6, "hi": 0.98}, "changes": ["V1: B1 -> B2"],
                        "checks": {"errors": 0, "warnings": 0, "warning_msgs": []}},
        "other_profiles": {},
    }
    txt = render_template(facts)
    assert "Recommendation" in txt
    assert verify_numbers(txt, facts) == []
