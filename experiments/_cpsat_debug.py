from oos.domains.port import apply_event, deck_events, deck_scenario, rule_plan
from oos.domains.port import cpsat
from oos.domains.port.planning import PlanningConfig, PortPlanningModel, anneal
st0 = deck_scenario(); inc = rule_plan(st0, None, pid="incumbent"); st = apply_event(st0, deck_events())
for name, cfg in [("hard", PlanningConfig(agv_hard=True)), ("soft", PlanningConfig()),
                  ("no-coupling", PlanningConfig(use_agv=False, use_yard=False)), ("yard-only", PlanningConfig(use_agv=False))]:
    m = PortPlanningModel(st, inc, cfg)
    w = {"tard_w": 1.0, "wait": 0.3, "changes": 0.2}
    sa = anneal(m, w, m.choice_from_plan(inc), iters=500)
    sch = cpsat.solve(m, w, incumbent=inc, time_limit=20, workers=4, hint=sa)
    print(name, cpsat.LAST, "sa cost", round(sa.cost,3), "cp cost", None if sch is None else round(sch.cost,3), "sa infeasible", sa.infeasible)
