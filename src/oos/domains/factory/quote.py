"""QuotePulse: price and lead time for an RFQ as a what-if plan.

A quote is the orchestration loop applied to a hypothetical event ("this order arrives"):

1. replan *with* and *without* the RFQ job using the same planner (fair comparison)
2. simulate both on the same seeds (common random numbers)
3. lead time = service-level quantile of the RFQ's simulated completion time (rounded up to 4 h)
4. displacement cost = paired mean increase in cost on *existing* commitments (lateness, failures, PM)
   = the capacity opportunity cost of accepting the order
5. price = clip((direct cost + max(0, displacement)) x (1 + margin), floor, ceiling)
   or, given a fitted win-probability model, argmax over the permitted range of
   (price - direct - displacement) x P(win | price, lead time)

Hard rules from the proposal: every price respects a floor, a ceiling and customer terms, uses only
the factory's own data, and is a recommendation for the sales manager, never sent automatically.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ...kernel.evaluator import bootstrap_ci, simulate_matrix
from ...kernel.types import Event, Plan
from .model import FactoryState, Job


@dataclass
class QuoteResult:
    rfq_id: str
    lead_time_h: float
    service_level: float
    completion_quantiles_h: dict[str, float]
    direct_cost: float
    displacement_cost: float
    displacement_ci: tuple[float, float]
    price: float
    floor: float
    ceiling: float
    margin: float
    win_prob: float | None
    expected_profit: float | None
    plan_with: Plan
    plan_without: Plan
    facts: dict[str, Any] = field(default_factory=dict)
    text: str = ""


def direct_cost(st: FactoryState, job: Job, plan: Plan) -> float:
    by = plan.by_key()
    c = job.material_cost
    for o in job.ops:
        a = by.get(f"{job.id}/{o.id}")
        mid = a.option["machine"] if a else min(o.durations, key=o.durations.get)
        c += o.durations[mid] / 60.0 * st.machine(mid).cost_per_h
    return c


def quote(domain, state: FactoryState, incumbent: Plan, rfq: Job, *, service_level: float = 0.9,
          margin: float = 0.18, floor_margin: float = 0.05, ceiling_mult: float = 1.8, n_seeds: int = 20,
          profile: str = "balanced", win_model: Callable[[float, float], float] | None = None,
          workers: int | None = None, target_h: float | None = None, priority_weight: float = 80.0,
          label: str = "standard") -> QuoteResult:
    """``target_h=None``: standard quote, as early as spare capacity allows. ``target_h=X``: expedite, the
    planner treats 'done within X h' as a promise with ``priority_weight`` $/h lateness, displacing other
    work if worth it; the displacement then shows up in the price."""
    rfq = Job(**{**rfq.__dict__})
    rfq.is_rfq = True
    if target_h is None:  # standard: as early as spare capacity allows (token priority, displaces ~nothing)
        rfq.due, rfq.weight = state.now, 2.0
    else:
        rfq.due, rfq.weight = state.now + target_h * 60.0, priority_weight
    st_with = domain.apply_event(state, Event("rfq", rfq.id, {"job": rfq}))
    p_with = domain.best_plan(st_with, incumbent, profile, pid="with-rfq")
    # counterfactual: the *same* plan with the RFQ's operations removed, so the displacement measures only
    # the capacity the order consumes, not a different planner outcome
    p_without = p_with.copy(new_id="without-rfq")
    p_without.assignments = [a for a in p_without.assignments if a.task_id != rfq.id]
    seeds = list(range(n_seeds))
    r_without = simulate_matrix(domain, state, [p_without], seeds, workers)[0]
    r_with = simulate_matrix(domain, st_with, [p_with], seeds, workers)[0]
    comp = np.array([r["rfq_completion_h"] for r in r_with])
    q = {f"p{int(x * 100)}": float(np.quantile(comp, x)) for x in (0.5, 0.8, 0.9, 0.95)}
    lead = math.ceil(float(np.quantile(comp, service_level)) / 4.0) * 4.0
    disp = np.array([a["total_cost"] - b["total_cost"] for a, b in zip(r_with, r_without, strict=True)])
    d_mean = float(disp.mean())
    d_lo, d_hi = bootstrap_ci(disp)
    dc = direct_cost(st_with, rfq, p_with)
    floor = dc * (1 + floor_margin)
    ceiling = dc * ceiling_mult
    wp = ep = None
    if win_model is None:
        price = (dc + max(0.0, d_mean)) * (1 + margin)
    else:
        grid = np.linspace(floor, ceiling, 200)
        profit = np.array([(p - dc - max(0.0, d_mean)) * win_model(p, lead) for p in grid])
        price = float(grid[int(np.argmax(profit))])
    price = float(min(ceiling, max(floor, price)))
    if win_model is not None:
        wp = float(win_model(price, lead))
        ep = (price - dc - max(0.0, d_mean)) * wp
    facts = {
        "option": label, "target_h": target_h,
        "rfq": rfq.id, "customer": rfq.customer, "product": rfq.product, "qty": rfq.qty,
        "service_level_pct": int(round(service_level * 100)), "lead_time_h": lead,
        "completion_h": {k: round(v, 1) for k, v in q.items()}, "direct_cost": round(dc, 0),
        "displacement": round(d_mean, 0), "displacement_ci": [round(d_lo, 0), round(d_hi, 0)],
        "margin_pct": int(round(margin * 100)), "price": round(price, 0), "floor": round(floor, 0),
        "ceiling": round(ceiling, 0), "n_seeds": n_seeds,
        "win_prob": None if wp is None else round(wp, 2),
    }
    txt = [
        f"Quote ({label}) for {rfq.id}: {rfq.qty} x {rfq.product} for {rfq.customer}.",
        f"Lead time: promise {lead:.0f} h ({facts['service_level_pct']}% of {n_seeds} simulated runs finish by then; "
        f"median {q['p50']:.1f} h, p95 {q['p95']:.1f} h).",
        f"Direct cost {dc:,.0f} (material + machine hours). Accepting this order adds {d_mean:,.0f} expected cost "
        f"to existing commitments (95% CI {d_lo:,.0f} to {d_hi:,.0f}) through lateness and machine wear.",
        f"Recommended price {price:,.0f} (floor {floor:,.0f}, ceiling {ceiling:,.0f}"
        + (f", target margin {facts['margin_pct']}%)." if win_model is None else
           f"; P(win) {wp:.2f}, expected profit {ep:,.0f}).") ,
        "The sales manager approves, edits or declines. Nothing is sent to the customer automatically.",
    ]
    return QuoteResult(rfq.id, lead, service_level, q, dc, d_mean, (d_lo, d_hi), price, floor, ceiling, margin,
                       wp, ep, p_with, p_without, facts, "\n".join(txt))


def quote_menu(domain, state: FactoryState, incumbent: Plan, rfq: Job, n_seeds: int = 20,
               expedite_fracs: tuple[float, ...] = (0.6,), **kw) -> list[QuoteResult]:
    """Standard quote plus expedite options at fractions of the standard median lead time: a lead-time vs
    price menu for the sales manager (shorter promise -> displacement priced in)."""
    std = quote(domain, state, incumbent, rfq, n_seeds=n_seeds, label="standard", **kw)
    out = [std]
    for f in expedite_fracs:
        tgt = max(8.0, f * std.completion_quantiles_h["p50"])
        out.append(quote(domain, state, incumbent, rfq, n_seeds=n_seeds, target_h=tgt,
                         label=f"expedite ~{tgt:.0f} h", **kw))
    return out


def dominated(menu: list[QuoteResult]) -> set[int]:
    """Options beaten on both promise and price by another option (never show those as a real choice)."""
    out = set()
    for i, a in enumerate(menu):
        for j, b in enumerate(menu):
            if i != j and b.lead_time_h <= a.lead_time_h and b.price <= a.price and (
                    b.lead_time_h < a.lead_time_h or b.price < a.price):
                out.add(i)
    return out


def menu_table(menu: list[QuoteResult]) -> str:
    dom = dominated(menu)
    rows = ["option              | promise (h) | median (h) | displacement | price   | note"]
    for i, q in enumerate(menu):
        rows.append(f"{q.facts['option']:<19} | {q.lead_time_h:>11.0f} | {q.completion_quantiles_h['p50']:>10.1f} | "
                    f"{q.displacement_cost:>12,.0f} | {q.price:>7,.0f} | {'dominated' if i in dom else ''}")
    return "\n".join(rows)
