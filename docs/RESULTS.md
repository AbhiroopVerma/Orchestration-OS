# Results (synthetic scenarios; reproduce with the commands shown)

All numbers come from the synthetic world in this repo. They show the *method* works and where it does not;
they are not claims about any real terminal or plant.

## 1. Port: the 11:40 disruption (`oos demo port`)

Vessel A +52 min, QC07 hazard ×6, yard YC surge, 18 AGVs low on battery. 20 paired simulations per plan.

| plan | weighted lateness (wmin) | waiting (min) | crane idle for AGVs (h) | AGV empty km | P(better) |
|---|---:|---:|---:|---:|---:|
| incumbent (FCFS plan from before the event) | 4,945 | 2,380 | 173 | 11,136 | – |
| isolated berth + crane optimiser | 68,807 | 15,252 | 1,780 | 6,708 | 0.00 |
| joint planner, throughput profile | 20,803 | 5,229 | 552 | 9,944 | 0.00 |
| joint planner, balanced + charging | 9,192 | 4,524 | 210 | 11,542 | 0.00 |
| **twin-guided search (recommended)** | **4,557** | **2,292** | **146** | **10,587** | **1.00** |

* The twin-guided plan changes 3 things (one vessel to 3 cranes, one yard block, Vessel A's start). Lateness
  falls by 387 wmin (95% CI 340–437), and waiting, empty AGV travel and energy fall too.
* **The thesis, measured:** the isolated optimiser predicts the *lowest* lateness in its own model, then produces
  14× the lateness in the twin. It puts on cranes the AGV fleet cannot feed.
* **The uncomfortable result:** the deterministic joint planners (annealer on the coupled model) lose to the simple
  FCFS incumbent in the twin. The rule baseline is strong in this terminal.

## 2. Can the planning model rank plans? (`experiments/port_model_validation.py`)

30 random plan perturbations, 5 seeds each; Spearman rank correlation of predicted vs simulated lateness:

| planning model | Spearman | mean abs error |
|---|---:|---:|
| free-flow, no coupling | +0.78 | 57% |
| calibrated, no coupling | +0.78 | 57% |
| calibrated, yard stock only | +0.78 | 57% |
| calibrated, AGV soft + yard cranes + yard | +0.67 | 31% |
| calibrated, AGV hard + yard cranes + yard | +0.68 | 33% |

Coupled models predict *levels* better but rank *worse*; no model ranks well enough to trust alone. Hence the
architecture: the planner proposes, the twin judges (`kernel/simopt.py`). Every random perturbation was worse
than the incumbent, which again says the rule baseline is a local optimum worth respecting.

## 3. Exact vs heuristic optimiser (CI, OR-Tools 9.x, 20 s, 4 workers)

| planning model | annealer cost | CP-SAT cost | CP-SAT status |
|---|---:|---:|---|
| no coupling | 1.50 | 1.50 | OPTIMAL |
| yard stock only | 1.50 | 1.50 | OPTIMAL |
| AGV soft + yard cranes + yard | 0.88 | 0.43 | FEASIBLE |
| AGV hard + yard cranes + yard | 0.83 | 0.46 | FEASIBLE |

CP-SAT, warm-started from the annealer, roughly halves the planning cost on the coupled model. Whether that survives
the twin is the next experiment (section 6).

## 4. Factory: M3 health risk + rush order (`oos demo factory`)

30 paired simulations; incumbent = FIFO dispatching.

| plan | lateness penalty ($) | late orders | breakdowns | total cost ($) |
|---|---:|---:|---:|---:|
| incumbent (FIFO) | 1,807 | 3.1 | 1.10 | 4,625 |
| EDD rule | 0 | 0.0 | 0.87 | 2,300 |
| optimiser, delivery profile (recommended) | 0 | 0.0 | 0.53 | 1,903 |
| M3 without PM | 1 | 0.1 | 1.00 | 2,652 |
| M3 PM within 8 h | 0 | 0.0 | 0.60 | 2,061 |

The first-build question from the proposal now has a computed answer. PM on M3 within 8 h avoids about 0.4
expected breakdowns and saves about $590 against running without PM. Delivery is unaffected because the
optimiser routes M3's work to M1/M2 around the PM slot.

**QuotePulse** (80 gears, against the recommended plan): the standard quote (44 h promise) is dominated by the
expedite variant (28 h promise, no displacement). The planner's stability penalty makes it reluctant to reshuffle
for a token priority. The menu flags dominated options instead of hiding this.

## 5. Data quality and ground-truth recovery (`oos check-data`, `experiments/factory_truth_recovery.py`)

| check | precision | recall |
|---|---:|---:|
| ID variants, duplicates, °F-as-°C, psi-as-bar, missing | 1.00 | 1.00 |
| stuck sensor | 1.00 | 0.98 |
| spike | 0.98 | 0.96 |

Baselines vs hidden truth (`small` preset): sensor–wear Spearman 0.6–0.8 on the matching sensor, failure-mode
classification 0.88 accuracy (majority 0.53), RFQ win model held-out AUC 0.86.

## 6. Open questions (next experiments)

1. Does the CP-SAT plan beat the twin-guided plan *in the twin*? Run `oos demo port --solver cpsat` where OR-Tools
   is installed.
2. Main experiment over K random scenarios × N seeds (do-nothing / rule / isolated / joint / twin), not just the deck
   scenario. Report where coupling matters (high yard utilisation, AGV scarcity).
3. RL dispatching in the twin vs the nearest-idle heuristic.
4. ETA quantile model on real AIS; feed P10/P50/P90 into the twin's arrival distribution.
