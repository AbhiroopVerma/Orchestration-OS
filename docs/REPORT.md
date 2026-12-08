# Orchestration OS: how and why it was built

*A project report. Idea and design direction: Abhiroop Verma. All scenarios and numbers are synthetic.*

## 1. The idea in one paragraph

Busy operations (a container terminal, a factory floor) are run by people juggling many coupled resources at once. A ship is late, a crane starts vibrating, the yard is filling up, half the battery-powered trucks need charging, and every one of those problems makes the others worse. Most software optimises one resource at a time. Orchestration OS treats the whole operation as one decision. When something changes, it proposes several complete plans, checks each against every hard rule, tests each one in a simulated version of the operation under many possible futures, and recommends a plan only if it reliably beats what the operators are already doing. A person then approves, edits or rejects it. The same engine runs two very different worlds: **PortSync**, a container terminal, and **FactoryOS**, a make-to-order machine shop.

The project began as a hackathon pitch (PortSync) and a follow-up proposal (FactoryOS). This report explains how that pitch became a working system, what had to change along the way, and what the system can and cannot claim today.

## 2. The question the project tries to answer

The pitch made one central claim: **planning the coupled resources together beats planning them one at a time.** For a terminal that means choosing berths, crane counts, yard blocks, truck (AGV) allocation and charging together, instead of choosing berths first and hoping the rest works out.

A claim like that is easy to "prove" badly. If you build a model, optimise inside it and then measure the result in the same model, you always look good, because the optimiser found exactly what the model rewards. So the build was organised around one honest test:

> Does joint planning beat simpler planning **when both are measured in a simulator that is more realistic than the planner's own model?**

Everything else (the validator, the statistics, the explanations, the dashboard) exists to make that test trustworthy and the result usable by a person.

## 3. The core design: one decision loop, two domains

The PortSync deck and the FactoryOS proposal described the same loop with different nouns: an event arrives, plans are generated, checked, simulated, ranked, explained and approved. So instead of two products, the code has **one kernel** that owns the loop and **two domain packs** that plug into it.

The loop runs the same way every time:

1. **Event.** Something changes: a ship's arrival estimate slips, a machine's failure risk jumps, a rush order lands.
2. **Candidate plans.** Simple rules, optimisers tuned to different priorities, and a simulation-guided search each propose a complete plan.
3. **Validator.** Independent code checks every hard rule. A plan that breaks one can never be recommended.
4. **Stochastic twin.** Every plan is replayed in the same 20 to 30 randomised futures ("worlds").
5. **Pareto front and operator profile.** Plans that are beaten on every measure are set aside, and the operator's stated priorities pick from the rest.
6. **Replanning threshold.** A new plan is recommended only if it beats the current plan by a margin and wins in most worlds.
7. **Explanation.** A plain-text account where every number is traced back to the data.
8. **Human decision.** Approve, choose another plan, or reject. Every decision is logged.

The approved plan becomes the new current plan, and the next event starts the loop again.

**Why one kernel?** Two reasons. First, it forces the ideas to be general. If the statistics or the ranking only worked for ships, they would be hacks, not methods. Second, it exposes a nice symmetry: in the factory, "can we accept this new order, and at what price?" is exactly the same operation as "can the terminal accept an extra ship call?". You inject a hypothetical task, replan, simulate, and read off the consequences.

A domain pack supplies five things: how events change the state, how to generate candidate plans, how to validate a plan, how to simulate it, and how to describe its changes in words. The kernel supplies everything else.

## 4. Walking through the loop: the 11:40 disruption

The deck told a story: at 11:40, Vessel A reports a 52-minute delay, quay crane QC07 shows a worrying vibration trend, yard block C is filling up, and 18 battery-powered AGVs need charging within 90 minutes. The system makes that story computable. Here is what happens at each step.

### 4.1 The state and the event

The terminal is described as data:

- 11 ship calls, each with its size, draft, number of container moves, priority and committed departure time
- 6 berths in 3 quay zones, 24 quay cranes, 8 yard zones, 100 AGVs and 8 chargers

Two ships are already alongside and are treated as fixed.

The event is applied to a copy of the state, never in place, so the system can always compare "before" and "after".

- Vessel A's expected arrival moves from 12:40 to 13:32.
- QC07's failure hazard is multiplied by 6. (A *hazard* is the instantaneous chance of failure. More on this in §5.3.)
- Block C gets a surge of 300 containers' worth of truck deliveries.
- 18 AGVs drop to 21–29% battery.

### 4.2 Candidate plans: a ladder of baselines

A recommendation is only meaningful relative to alternatives, so the system always generates a ladder of plans from simple to sophisticated.

| plan | what it is | why it is there |
|---|---|---|
| **Current plan** (incumbent) | the plan made before the event, unchanged | "do nothing" is always an option, and the bar to beat |
| **Rule (FCFS)** | first come, first served: earliest arrival gets the berth that finishes it first, 4 cranes each, nearest yard with space | what a sensible human rule would do |
| **Isolated optimiser** | optimises berths and crane counts only, ignoring AGVs and the yard | the "optimise one resource at a time" approach the project argues against |
| **Joint optimiser** (per profile) | optimises berth, cranes, yard block and AGV allocation together | the pitch's main idea |
| **Twin-guided search** | small changes to the best plan, each judged in the simulator | added during the build (§8) |

The joint optimiser runs once per operator *profile* (throughput-first, balanced, resilience-first), because what counts as "best" depends on priorities. Some variants also try a different AGV charging policy or pull the riskiest crane out for an inspection.

### 4.3 The validator

Every plan, whether it comes from a rule, an optimiser or an operator editing it by hand, is checked by a separate piece of code that shares nothing with the optimisers. It checks hard rules:

- Is the berth long and deep enough?
- Do two ships overlap at one berth (including a 30-minute clearance)?
- Are more cranes in use in a zone than exist?
- Would a yard block overflow?
- Is a ship that's already alongside being moved?

It also raises softer warnings: AGV demand above the fleet, yard cranes overloaded, a high-risk crane left in service.

**Why separate?** The original deck framed constraints as a filter ("10,000 candidate actions → 742 feasible"). In a real optimiser the constraints live *inside* the model, so they can't be a filter in front of it. But an independent checker is still valuable. It catches bugs in the optimisers (it did, several times during the build), and it is what lets an operator drag a ship to another berth and immediately see what that breaks. The validator uses exact times, while the optimisers think in 5-minute steps. If both used the same shortcuts, they would share the same blind spots.

### 4.4 The stochastic twin

The "twin" is a discrete-event simulator. It moves a clock from event to event: a ship arrives, a crane finishes a move, an AGV reaches a yard block, a battery runs low. It is deliberately **more detailed than the planner's model**, because measuring plans in the same simplified model that produced them is circular. The twin includes:

- **Uncertain arrivals:** ships arrive early or late around their announced time, with occasional large surprises.
- **Every container move as an AGV job:** an AGV drives empty to the crane, gets loaded, drives to the yard, and waits its turn at a yard crane.
- **Lane congestion:** AGVs slow down when many head for the same block.
- **Yard cranes that slow as blocks fill:** a fuller block means more reshuffling of stacked containers.
- **Batteries and a limited charger depot:** AGVs drain with every kilometre and queue to charge.
- **Crane breakdowns:** drawn from each crane's wear clock, with repair times.
- **Truck traffic** in and out of the yard.

A run covers the full ~40 hours it takes to clear all the planned ships. In code it runs in about half a second.

**Common random numbers (the "same world" idea).** If plan A and plan B are simulated with different random luck, a difference in results might just be luck. So every source of randomness (each ship's arrival error, each crane's failure clock, each container's handling time) gets its own reproducible random stream, keyed by name. World #7 gives Vessel A the same delay and QC07 the same breakdown time under every plan. Only the plan differs. This is called *common random numbers*, and it makes comparisons far sharper with the same number of runs.

### 4.5 Turning runs into evidence

Each plan is simulated in the same 20 worlds. For each world we compute the *paired difference*: how much better or worse the plan did than the current plan in that exact world. From those differences come three numbers:

- **The mean improvement** with a 95% *bootstrap confidence interval* (resample the 20 differences thousands of times, see how much the mean moves).
- **The worst case:** the 90th-percentile bad outcome.
- **P(better):** the share of worlds where the plan beats the current one on the main measure, with a *Wilson interval* (a standard confidence range for a proportion).

P(better) replaces the deck's "Confidence 78%", which had no definition. Now the number means something precise and can be checked.

### 4.6 Ranking: the Pareto front and operator profiles

The deck ranked plans with a weighted sum: `w1 × delay + w2 × queue + … + w6 × stability`. That adds minutes to kilowatt-hours to probabilities, so whoever picks the weights picks the winner. The system replaces it in two steps:

1. **Pareto front.** A plan is *dominated* if another plan is at least as good on every measure and strictly better on one. Dominated plans are set aside. This step uses no weights at all.
2. **Profiles.** An operator profile (for example *balanced*: lateness first, then waiting, congestion, crane risk and stability) weights the **relative improvement versus the current plan** on each measure. A 10% cut in lateness and a 10% cut in AGV travel can be compared, because both are percentages of their own baseline. Each measure has a "materiality floor", so a tiny absolute change on a near-zero number doesn't look like a huge percentage.

The explanation also reports what the *other* profiles would have picked, so the operator can see how much the choice depends on priorities. In the dashboard you can switch profiles and watch the ranking change.

### 4.7 The replanning threshold

Changing a running plan has a cost: crews re-briefed, trucks redirected, trust eroded. So the system only recommends a change if all of these hold:

- the plan has no hard violations
- its profile score beats the current plan by at least 0.02 (2% weighted relative improvement)
- it wins in at least 70% of worlds

Otherwise it recommends keeping the current plan and says which alternative came closest and why it lost. If the current plan itself has become invalid, replanning is mandatory.

Two related mechanisms keep plans stable:

- **Freeze window:** ships already alongside, and tasks starting within 30 minutes, are not touched (unless the new information makes them impossible).
- **Changes count:** every plan carries the number of things it changes, which counts against it in the profile score.

### 4.8 The explanation

The operator sees a plain-text recommendation built from a template: what changes, the expected effect on each measure with its confidence interval, P(better), constraint warnings, and what other profiles would choose. The template is filled from a structured "facts" record. If a language model is later used to rewrite the text more naturally, a verifier extracts every number from the rewrite and checks it against the facts. If any number isn't traceable, the rewrite is thrown away and the template is shown. The deck promised "the LLM explains but never invents numbers"; this is the mechanism that enforces it.

### 4.9 The decision and the audit log

The person can approve the recommendation, choose a different plan, or reject it. Edited plans go back through the validator before they can be accepted. Every recommendation, every candidate plan and every decision is written to an append-only audit log (a small SQLite database), so it is always possible to reconstruct why the terminal did what it did. Nothing is executed automatically.

## 5. Inside PortSync

### 5.1 Why AGVs make the problem coupled

A quay crane can do roughly 25–30 container moves an hour, but only if an AGV is waiting under it every time. An AGV round trip (drive empty to the crane, carry the box to the yard, wait for a yard crane, come back) takes several times longer than one crane cycle. So each working crane needs a small fleet of AGVs, and **how many depends on how far its yard block is**. A far block means longer trips and more AGVs per crane.

That is the coupling in concrete form. Choosing a berth and a yard block for one ship decides how many AGVs it soaks up, which decides how fast every other ship's cranes can work. Put five cranes on a ship whose yard is far away, and the cranes spend their time waiting for AGVs while other ships starve.

### 5.2 The planning model

The optimisers don't run the twin (too slow to search inside). They use a simpler *planning model*:

- time in 5-minute steps
- each ship gets a choice of (berth, crane count, yard block, AGV allocation level), and each choice has a known duration and resource use
- capacity limits on berths, cranes per zone, the AGV fleet, yard-crane throughput per block and yard space

The plan is then built by a *serial schedule generator*: take the ships in some priority order and place each one at the earliest time when all its resources are free.

Three planners search over the orderings and choices:

- **The rule** (above) takes the first option that works.
- **Simulated annealing** starts from the current plan and keeps making small random changes (swap two ships in the order, move a ship to another berth, add or remove a crane, change its yard block). It always accepts improvements and, early on, sometimes accepts slightly worse moves to escape dead ends. It is fast, simple and dependency-free.
- **CP-SAT** is Google OR-Tools' constraint solver. It searches exhaustively with proofs of optimality where it can. The original deck proposed a variable for every (vessel, berth, time-step) combination, which explodes in size. Instead, each ship gets one start time and a set of optional *intervals*, one per option. The solver uses built-in constraints for "intervals on one berth can't overlap" and "intervals sharing a resource can't exceed its capacity". It is optional: if OR-Tools isn't installed, the annealer is used.

### 5.3 Equipment health: the Weibull clock

Cranes and machines are given a *Weibull* failure model, the standard reliability model for wear-out. A machine's chance of failing in the next hour (its *hazard*) grows with its operating age. A vibration trend is modelled as a jump in that hazard. Two things follow:

- **The risk of using a crane** can be computed as the expected number of failures over the hours it will work: the increase in its *cumulative hazard*. Plans that lean on a worn crane carry more risk.
- **Inspection or maintenance resets the clock.** A plan can pull a risky crane out for a 2-hour inspection: less capacity now, much less risk later. Whether that's worth it is exactly the kind of trade-off the twin is there to settle.

### 5.4 Calibrating the planner against the twin

The planner's first estimate of an AGV round trip assumed free-flowing traffic. In the twin, real trips took about **1.39× longer** because of lane congestion, yard-crane queues and charging detours. With the uncalibrated planner, predicted lateness was about 700 weighted minutes, while the twin measured about 5,000.

So the system *calibrates*. Before planning, it simulates the current plan and measures the true AGV cycle time, excluding time an AGV spends parked under a crane as a buffer (that's waiting, not travelling). It then scales the planner's AGV assumptions by that factor. This is what you would do with real operations data too: fit the simple model to what actually happens.

### 5.5 Can the planner's model even rank plans?

Even after calibration, a test was needed: if the planning model says plan X is better than plan Y, is it right? Thirty random variations of the plan were each simulated in five worlds. Their rank order in the twin was then compared with the rank order each planning model predicted (*Spearman correlation*: 1.0 means identical ranking, 0 means no relationship).

| planning model | ranks like the twin (Spearman) | typical error in predicted lateness |
|---|---:|---:|
| simple, no coupling | 0.78 | 57% |
| calibrated, yard space only | 0.78 | 57% |
| calibrated, full coupling (AGVs as a soft cost) | 0.67 | 31% |
| calibrated, full coupling (AGVs as a hard limit) | 0.68 | 33% |

The coupled models predict the *level* of lateness better but *rank* plans worse. None of them ranks well enough to be trusted on its own. This was the most important finding of the build, and it changed the architecture (§8).

### 5.6 Twin-guided search

If no simple model ranks plans reliably, let the twin do the judging. The twin-guided search:

1. starts from the best of the existing candidates
2. asks the planner for a handful of *neighbouring* plans (one or two small changes each: swap two ships, move one berth, change a crane count or yard block, toggle a crane inspection, toggle the charging policy)
3. simulates them all in a few worlds and keeps the best if it improves the profile score
4. repeats for a few rounds

The search uses *different* random worlds (numbered 1000+) from the ones used for the final evaluation (0–19). Otherwise the search could "overfit to the luck" of the worlds it was tuned on, and the final numbers would look better than they really are.

## 6. Inside FactoryOS

### 6.1 The shop and the decisions

A precision-engineering shop has 9 machines in 5 work centres: mills, lathes, a grinder, a heat-treat oven, inspection. It has 18 open orders, each with a 2-to-5-step *routing*. Many steps can run on more than one machine at different speeds. This is a *flexible job shop*, a classic hard scheduling problem. The plan decides:

- the order in which jobs get priority
- which machine runs each step
- for each risky machine, whether and when to do preventive maintenance (none, as soon as the current job finishes, in 8 hours, in 24 hours)

The FactoryOS proposal's MVP skipped the scheduler and went straight to maintenance and quoting. But "what lead time can we promise?" is itself a scheduling question. So the scheduler became the core, and maintenance and quoting are built on top of it.

### 6.2 Maintenance as a scheduled decision

Maintenance is treated like a job. It takes a machine for 2 hours, costs money, and resets the machine's wear clock. The risk of *not* doing it is computed from the Weibull clock as expected breakdowns over the work the machine is scheduled to do, multiplied by the cost of a breakdown (repair, scrap, overtime, lost capacity). The planner trades that risk against the time and cost of the maintenance and against lateness. The CP-SAT version models this with "this operation runs after the maintenance" yes/no variables.

The factory twin then runs the plan with random operation times and random breakdowns drawn from each machine's clock. A breakdown pauses the running job, and work resumes after repair.

### 6.3 QuotePulse: a quote is a what-if plan

When a request for quotation (RFQ) arrives, the system answers two questions: what can we promise, and what should we charge? It:

1. inserts the new order into the current plan and replans
2. simulates that plan in 20 worlds and reads off when the new order finishes. The **promised lead time** is the 90th percentile, so the promise is kept 9 times out of 10.
3. measures the **displacement cost**: how much extra lateness, breakdown and maintenance cost the new order pushes onto existing orders, by comparing the same plan with and without it in the same worlds. This is the real *opportunity cost* of the capacity the order uses.
4. prices it at (direct cost + displacement) × (1 + margin), clipped to a floor and a ceiling. If a win-probability model has been fitted from past quotes, it can instead pick the price that maximises expected profit.

It offers a **menu**: a standard quote, and expedite options that promise faster delivery by bumping the order's priority, with any displacement it causes priced in. Options beaten on both promise and price are marked *dominated* rather than hidden.

## 7. Data: why synthetic, and why with hidden truth

There is no public data from inside a container terminal or an SME machine shop. Two tempting shortcuts are both bad. Training machine-learning models on random made-up tables teaches them the random number generator. Borrowing unrelated datasets gives numbers that don't fit the problem.

The approach taken here is a **world generator with hidden ground truth**. It simulates a world whose true parameters only the generator knows, then writes out only what a real company would log:

| hidden (ground truth) | logged (what you'd actually have) |
|---|---|
| each machine's wear rate for 3 failure modes (bearing, spindle, hydraulic) | sensor readings: vibration, temperature, spindle current, hydraulic pressure, power |
| the failure thresholds and true failure mode | warning codes, failure codes, maintenance logs with free-text notes |
| customers' budgets, competitors' bids and lead times | quotes we sent and whether we won (never the competitor's price) |
| ship services' reliability, monsoon weather, delays carried from the previous port | announced ETAs at 72/48/24/12/6 hours, actual arrivals, AIS position tracks |

Realism is built in on purpose:

- **Sensors:** each failure mode leaves its own signature, blurred by job-specific confounders (a hard material raises vibration regardless of wear), sensor drift and dropouts.
- **Maintenance and quality:** warnings usually, but not always, precede failures. Preventive maintenance restores bearings and hydraulics but barely touches spindle-motor wear. Scrap rises as bearings wear.
- **Orders and arrivals:** won quotes become real orders that load the plant. Shipping agents' ETAs are optimistic and improve as the ship approaches.

**Why it matters:** because the truth is saved, every model can be graded. Does a failure-mode classifier find the true mode? (A simple baseline gets 88% against a 53% majority guess.) Does a win model learn customers' price sensitivity? (Held-out AUC 0.84.)

**Dirty data, on purpose.** The generator also writes a corrupted copy of the logs and records every corruption it made:

- missing values and duplicate rows
- machine IDs written several ways (`M03`, `M-03`, `m03`)
- temperatures logged in Fahrenheit and pressures in psi
- stuck sensors and spikes
- clock errors

The data-quality checks (the "validate the state before planning" step) are scored against that log. All score at or above 96% precision and recall.

**Real data that is worth using later:**

- **AIS ship-tracking feeds** (Danish Maritime Authority, NOAA) for ETA prediction. The synthetic AIS format mirrors them.
- **Machine-degradation datasets:** NASA C-MAPSS, bearing vibration sets.
- **Standard scheduling benchmarks**, to check the optimisers' quality.

## 8. What changed from the original plan, and why

### 8.1 Problems in the original pitch, fixed by design

| original | problem | what the system does instead |
|---|---|---|
| time-indexed `x(v,b,t)` variables | explodes in size | one start time plus optional intervals per option in CP-SAT |
| weighted sum of minutes, kWh and probabilities | the weights decide the winner | Pareto front, then profiles on relative change |
| "Confidence 78%" | undefined | P(better) over paired worlds, with an interval |
| optimiser and simulator were the same model | circular evidence | a twin that models what the planner doesn't |
| constraints as a filter on 10,000 actions | not how solvers work | constraints in the model plus an independent validator |
| ML forecasts with no data | models learn the generator | uncertainty fed to the twin; ML only where truth can grade it |
| LLM explanations | could invent numbers | template first, numeric verifier on any rewrite |
| factory MVP without a scheduler | lead time is a scheduling question | scheduler at the core; maintenance and quotes built on it |
| offline reinforcement learning on one factory's logs | far too little data | dropped; RL belongs inside the simulator |

### 8.2 Things only building it revealed

1. **Yard cranes are a coupled resource too.** Two busy ships sending containers to one yard zone overwhelm its yard cranes. The original plan never mentioned this. It's now a capacity constraint and a validator warning.
2. **An AGV shortage slows cranes; it does not block a ship.** Treating the AGV fleet as a hard limit made the planner queue ships one after another onto fewer berths, which was worse than running them in parallel slightly slower. The fix: AGV allocation (100%, 75% or 50% of what the cranes need) is itself a choice, with a proportionally longer duration.
3. **The planner had to be calibrated against the twin** (§5.4).
4. **Mixing units is easy to do by accident.** The same "minutes plus kilometres" bug the pitch had reappeared twice in the code. The planner's objective let AGV kilometres swamp lateness, and the CP-SAT model rounded lateness weights to zero. Both now normalise against a reference plan.
5. **No simple model ranks plans reliably** (§5.5), so the twin became the judge, through twin-guided search.
6. **A good rule is hard to beat.** In the 11:40 scenario, the simple first-come-first-served plan beat every deterministic optimiser *in the twin*. Only the twin-guided search beat it.

## 9. Results

All numbers come from the synthetic scenarios in this repository and show whether the *method* works. They are not claims about any real terminal or factory.

### 9.1 PortSync: the 11:40 disruption (20 paired worlds per plan)

| plan | weighted lateness (min) | waiting (min) | crane time idle for AGVs (h) | P(better) |
|---|---:|---:|---:|---:|
| current plan | 4,945 | 2,380 | 173 | – |
| isolated berth + crane optimiser | 68,807 | 15,252 | 1,780 | 0.00 |
| joint optimiser, throughput profile | 20,803 | 5,229 | 552 | 0.00 |
| joint optimiser, balanced + charging | 9,192 | 4,524 | 210 | 0.00 |
| joint optimiser, resilience + inspection | 7,342 | 3,307 | 150 | 0.00 |
| **twin-guided search (recommended)** | **4,557** | **2,292** | **146** | **1.00** |

*Weighted lateness* is minutes past each ship's committed departure, multiplied by its priority (1–3).

- **The recommendation** changes three things: one ship gets 3 cranes instead of 4, one ship uses a different yard zone, and Vessel A's start moves 55 minutes to match its new arrival. Lateness falls by 387 weighted minutes (95% interval 340–437), it wins in all 20 worlds, and waiting, idle crane time and AGV travel all fall too.
- **The thesis, measured.** The isolated optimiser predicted the *lowest* lateness in its own model, then produced 14× the current plan's lateness in the twin. It put on more cranes than the AGV fleet could feed, so cranes spent 1,780 hours waiting.
- **The uncomfortable part.** The deterministic joint optimisers also lost to the simple current plan. Joint planning only paid off once the twin was allowed to judge.

Exact vs heuristic: on the coupled planning model, CP-SAT (warm-started from the annealer, 20 seconds) cut the planning objective roughly in half compared with the annealer (0.46 vs 0.83). Whether that advantage survives in the twin is the next experiment.

### 9.2 FactoryOS: mill M3's risk rises and an order is rushed (30 paired worlds)

| plan | lateness penalty | breakdowns | total cost |
|---|---:|---:|---:|
| current plan (first in, first out) | $1,807 | 1.10 | $4,625 |
| earliest-due-date rule | $0 | 0.87 | $2,300 |
| optimised, delivery profile (recommended) | $0 | 0.53 | $1,903 |
| M3 without maintenance | $0.5 | 1.00 | $2,652 |
| M3 maintenance within 8 h | $0 | 0.60 | $2,061 |
| M3 maintenance within 24 h | $0 | 0.77 | $2,474 |

The proposal's first-build question ("maintain now, after the current job, or not at all?") now has a computed answer. Maintaining M3 within 8 hours avoids about 0.4 expected breakdowns and saves about $590 compared with running it as is. Delivery doesn't suffer, because the optimiser moves M3's work to the other mills around the maintenance slot.

### 9.3 Data checks and baselines

| check | precision | recall |
|---|---:|---:|
| ID variants, duplicates, unit errors, missing values | 1.00 | 1.00 |
| stuck sensors | 1.00 | 0.98 |
| spikes | 0.98 | 0.96 |

On the 90-day plant history, the hidden-truth baselines score 0.88 failure-mode accuracy (vs 0.53 by always guessing the most common mode) and 0.84 AUC for winning quotes.

## 10. The dashboard

The website is a static page, plain HTML, CSS and JavaScript with no frameworks, hosted free on GitHub Pages. Everything on it comes from real runs of the engine, done ahead of time by `oos dashboard`.

- **The replay** plays back about 40 hours of terminal operations in two minutes, with the current plan and the recommended plan side by side in the same simulated world. Every AGV trip, crane move, yard level and charging session was logged by the twin.
  - To keep the page light, the 26,000+ AGV trips per plan are packed into compact 16-bit binary columns (about 0.5 MB per plan). The browser reconstructs each AGV's path from them.
  - The lateness curves underneath show the two plans pulling apart.
- **The decision panel** shows every candidate plan:
  - the profile switcher (it re-ranks plans in the browser using the same rules as the engine)
  - KPI comparisons with confidence intervals
  - a dot per simulated world showing where the plan won or lost
  - the berth or machine schedule against the current plan
  - validator findings and the explanation text
- **The factory time-lapse**, the maintenance comparison and the quote menu.
- **The data tab** shows a machine's sensors over 90 days with a switch that reveals the hidden wear and true failure modes underneath.

## 11. Limits and next steps

**Limits:**

- Everything is synthetic.
- Cranes are pooled per quay zone. Named cranes that can't cross each other on their shared rail are not modelled.
- The headline results come from one carefully constructed scenario, not a broad experiment.
- AGVs are dispatched by a simple nearest-idle rule.

**Next steps, roughly in order:**

1. **Run CP-SAT's plans through the twin.** Does an exactly optimised plan beat the twin-guided one?
2. **The main experiment:** many random scenarios × many worlds, comparing do-nothing, rule, isolated, joint and twin-guided planning, and reporting *where* coupling matters (busy yards, scarce AGVs).
3. **Reinforcement learning for AGV dispatching** inside the twin. The simulator was written with a pluggable dispatch hook for exactly this. CP-SAT would keep the hour-scale plan while RL handles second-by-second assignments.
4. **ETA prediction on real AIS data**, feeding predicted arrival ranges into the twin.
5. **Game theory in quoting:** treat bidding as an auction against unseen competitors and learn how far to shade prices.

## 12. Glossary

- **AGV:** automated guided vehicle, a driverless truck moving containers between quay and yard.
- **AUC:** a 0–1 score for how well a model separates two outcomes (0.5 = guessing).
- **Bootstrap interval:** a confidence range found by resampling the data many times.
- **Common random numbers:** giving every plan the same random luck, so differences come from the plan.
- **CP-SAT:** Google OR-Tools' constraint-programming solver.
- **Cumulative hazard:** the expected number of failures accumulated over a period of use.
- **Discrete-event simulation:** a simulator that jumps from event to event instead of ticking a fixed clock.
- **Dominated / Pareto front:** a plan is dominated if another is at least as good on every measure and better on one; the front is all the plans that aren't.
- **Flexible job shop:** scheduling jobs with ordered steps, where each step can run on several machines.
- **Hazard:** the instantaneous chance of failure at the current age.
- **Profile:** an operator's stated priorities, as weights on relative improvement.
- **P(better):** share of simulated worlds where a plan beats the current one.
- **Quay crane (QC):** the large crane that moves containers between ship and quay.
- **Serial schedule generator:** builds a schedule by placing tasks one by one at the earliest feasible time.
- **Simulated annealing:** a search that makes random small changes, sometimes accepting worse ones early to avoid getting stuck.
- **Spearman correlation:** how similarly two lists are ranked (1 = identical order).
- **TEU:** twenty-foot equivalent unit, the standard container size measure.
- **Twin:** the detailed stochastic simulator used to judge plans.
- **Weibull model:** the standard reliability model for parts that wear out.
- **Wilson interval:** a confidence range for a proportion.
- **Yard crane (ASC):** the crane that stacks containers in a yard block.

## 13. Where things live in the code

| part | folder |
|---|---|
| decision loop, statistics, ranking, explanations, audit, data checks | `src/oos/kernel/` |
| terminal model, scenarios, planners, CP-SAT, twin, validator | `src/oos/domains/port/` |
| job shop, maintenance, factory twin, QuotePulse | `src/oos/domains/factory/` |
| synthetic data generators and dirty-data injection | `src/oos/datagen/` |
| dashboard builder and front end | `src/oos/dashboard/` |
| experiments behind the findings | `experiments/` |
| tests (run on every push) | `tests/` |
| the built website, design notes, data notes | `docs/` |

To run it yourself: `pip install -e ".[dev,opt]"`, then `oos demo port`, `oos demo factory`, `oos datagen factory --preset small --out data/factory`, and `oos dashboard --out docs` to rebuild the website.
