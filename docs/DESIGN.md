# Design

## 1. One kernel, domain packs

The PortSync deck and the FactoryOS proposal describe the same loop with different nouns. The kernel owns the
loop; a domain pack implements five methods (`kernel/domain.py`):

| method | port | factory |
|---|---|---|
| `apply_event(state, event)` | ETA update, crane hazard/down, yard surge, AGV battery/shortage, new call | machine hazard/down, new order, RFQ, rush, material delay |
| `candidates(state, incumbent, profiles)` | incumbent, FCFS rule, isolated optimiser, joint optimiser per profile, twin search | incumbent, FIFO/EDD/weighted-slack rules, optimiser per profile, PM variants, twin search |
| `validate(state, plan)` | berth/draft/length, crane counts, berth overlap, crane zone capacity, yard stock, frozen calls | eligibility, precedence, machine overlap incl. PM, in-progress ops, release dates |
| `simulate(state, plan, seed)` | AGV-level terminal twin | job-shop twin with breakdowns |
| `describe_changes(state, inc, plan)` | berth / cranes / yard / start / holds / charging | machine changes, re-timing, PM |

Kernel services: `rng.Streams` (common random numbers), `des` (event engine), `evaluator` (paired multi-seed
statistics), `pareto` (front + profile scores), `replan` (adoption policy), `simopt` (twin-guided search),
`explain` (template + numeric verifier), `audit` (SQLite), `dataquality`, `orchestrator`.

## 2. Flaws in the original plan, and what the code does instead

| original | problem | implemented fix |
|---|---|---|
| `x(v,b,t)` time-indexed binaries | blows up, weak in CP-SAT | optional fixed-size intervals per (berth, cranes, yard, AGV level) sharing one start var; `NoOverlap` per berth, `Cumulative` for crane zones, AGVs, yard cranes, yard stock (`port/cpsat.py`) |
| weighted sum `w1D + … + w6S` | adds minutes to kWh; result = weights | Pareto front on raw simulated KPIs; profiles weight *relative* improvement vs. baseline with a materiality floor per KPI (`KPISpec.scale`); explanation reports what other profiles would pick |
| "Confidence 78%" | undefined | `p_better` = share of paired seeds where the plan beats the current plan on the primary KPI, with a Wilson interval; low lower bound → human review flag |
| optimiser and twin are the same model | improvement is circular | the twin models what the planner does not: per-move AGV jobs, lane congestion, yard-crane queues vs. utilisation, gate flow, batteries + charger depot, Weibull crane breakdowns, ETA noise |
| "same conditions for every plan" | not engineered | keyed random streams per source entity, so plans see identical arrivals, failure clocks and handling times |
| "10,000 → 742 feasible actions" | constraints are not a pre-filter | constraints live in the model; a separate validator (different code, exact event sweep) checks solver plans and operator edits |
| ML forecasts without data | models learn the generator | forecasts are distributions feeding the twin; real ML goes where public data exists (AIS ETA) or where hidden ground truth lets you score it |
| LLM explanation | could invent numbers | template first; any rewrite is checked number-by-number against the facts JSON and rejected on mismatch |
| FactoryOS MVP without a scheduler | lead time *is* a scheduling question | the job-shop scheduler is the core; PM is a schedulable decision; a quote is a what-if insertion |
| offline RL on one SME's logs | tiny, narrow coverage | dropped; RL goes into the twin (dispatching) where data is unlimited |
| pricing from win/loss | censored, sparse | cost + capacity displacement + margin within floor/ceiling; optional fitted win model |

## 3. Things the build itself taught us (not in either document)

1. **Yard-crane throughput is a coupled resource.** Two 5-crane vessels feeding one yard zone exceed its yard
   cranes. Added as a `Cumulative` and a validator warning.
2. **AGV shortage slows cranes; it does not block a vessel.** A hard AGV-capacity constraint made the planner
   serialise vessels onto fewer berths. Fix: AGV allocation level (100/75/50%) is a decision with proportionally
   longer duration, and overload is a soft cost in the annealer.
3. **The planner must be calibrated against the twin.** Free-flow AGV cycles are ~1.4× too optimistic (lane
   congestion, yard-crane queues, charging detours). `PortDomain.calibrate` fits the factor from the twin's true
   cycle (busy time minus queueing under the crane, which is buffer, not cycle).
4. **Normalise everything twice.** The same unit-mixing bug appeared in the planner (AGV km in absolute terms
   swamped lateness) and in CP-SAT (lateness coefficients rounded to zero). Both now normalise by a reference
   schedule, and CP-SAT uses 1e5 integer precision.
5. **No deterministic model ranks plans reliably** (Spearman 0.67–0.78 vs. the twin; see RESULTS). So the twin
   is the judge: `kernel/simopt.twin_search` lets the planner propose neighbours and keeps only what wins in
   simulation, on search seeds disjoint from the evaluation seeds so the final numbers are not biased by selection.

## 4. Replanning policy (`kernel/replan.py`)

* frozen: vessels alongside / ops in progress, and incumbent tasks starting inside the freeze window unless the
  new ETA makes their start impossible
* adopt a candidate only if: no hard violations, profile score gain ≥ 0.02, P(better) ≥ 0.70
* if the incumbent itself violates hard constraints, replanning is mandatory
* otherwise: keep the current plan (the explanation says which alternative was closest and why it lost)

## 5. Where RL and game theory plug in

* `kernel/des.Store` takes an assignment policy: the AGV dispatch decision point. Wrap `PortSim` as a Gymnasium
  env and train PPO with action masking against the nearest-idle heuristic. CP-SAT keeps the plan level.
* `factory/quote.py` takes `win_model(price, lead_h)`: fit it on `rfqs.csv`, then treat bidding as a first-price
  procurement auction (bid shading vs. win probability).
