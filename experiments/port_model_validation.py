"""Which planning-model variant ranks plans the way the twin does?

Generates random perturbations of the incumbent plan, simulates each over several seeds (the "truth"),
and reports the Spearman rank correlation between each planning-model variant's predicted weighted
tardiness and the simulated one. A planner can only be as good as its model's ranking ability.

    PYTHONPATH=src python experiments/port_model_validation.py --plans 30 --seeds 5
"""

from __future__ import annotations

import argparse

import numpy as np
from scipy.stats import spearmanr

from oos.domains.port import PortDomain, apply_event, deck_events, deck_scenario, rule_plan
from oos.domains.port.planning import PlanningConfig, PortPlanningModel
from oos.kernel.evaluator import simulate_matrix


def perturb(m: PortPlanningModel, order, choice, rng, n_moves: int):
    order, choice = list(order), dict(choice)
    free = [v for v in order if v not in m.fixed]
    for _ in range(n_moves):
        vid = free[int(rng.integers(len(free)))]
        r = rng.random()
        if r < 0.3 and len(free) > 1:
            i, j = rng.choice(len(order), 2, replace=False)
            order[i], order[j] = order[j], order[i]
        else:
            opts = m.opts[vid]
            choice[vid] = opts[int(rng.integers(len(opts)))]
    return order, choice


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", type=int, default=30)
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()

    dom = PortDomain()
    st0 = deck_scenario()
    inc = rule_plan(st0, None, pid="incumbent")
    st = apply_event(st0, deck_events())
    factor = dom.calibrate(st, inc)
    print(f"calibrated AGV cycle factor: {factor:.3f}")

    variants = {
        "free-flow, no coupling": (1.0, PlanningConfig(use_agv=False, use_yard=False)),
        "calibrated, no coupling": (factor, PlanningConfig(use_agv=False, use_yard=False)),
        "calibrated, yard stock only": (factor, PlanningConfig(use_agv=False, use_yard=True)),
        "calibrated, AGV soft + ASC + yard": (factor, PlanningConfig()),
        "calibrated, AGV hard + ASC + yard": (factor, PlanningConfig(agv_hard=True)),
    }
    # generate plans in the richest option space (all variants can map them)
    gen_st = st.clone()
    gen_st.params.plan_agv_cycle_factor = factor
    gen = PortPlanningModel(gen_st, inc, PlanningConfig(agv_levels=(1.0,)))
    base = gen.choice_from_plan(inc)
    rng = np.random.default_rng(0)
    plans = [inc]
    for i in range(args.plans):
        o, c = perturb(gen, *base, rng, n_moves=int(rng.integers(1, 6)))
        plans.append(gen.to_plan(gen.schedule(o, c), f"p{i:02d}", "random"))
    res = simulate_matrix(dom, st, plans, list(range(args.seeds)), workers=args.workers)
    truth = np.array([np.mean([r["tardiness_wmin"] for r in rr]) for rr in res])
    print(f"simulated weighted tardiness across plans: min {truth.min():.0f}, median {np.median(truth):.0f}, "
          f"max {truth.max():.0f} (incumbent {truth[0]:.0f})")
    for name, (fac, cfg) in variants.items():
        s2 = st.clone()
        s2.params.plan_agv_cycle_factor = fac
        m = PortPlanningModel(s2, inc, cfg)
        pred = []
        for p in plans:
            order, choice = m.choice_from_plan(p)
            # keep the plan's own sequence: order by its planned start
            by = p.by_key()
            order = sorted(order, key=lambda v: by[v].start if v in by else 1e9)
            pred.append(m.schedule(order, choice).terms["tard_w"])
        rho = spearmanr(pred, truth).statistic
        mape = float(np.mean(np.abs(np.array(pred) - truth) / np.maximum(truth, 60)))
        print(f"  {name:38s} spearman {rho:+.2f}   mean abs error {mape:.0%}")


if __name__ == "__main__":
    main()
