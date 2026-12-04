# Orchestration OS

One decision kernel, two domain packs.

```
event → apply to state → candidate plans → independent validation → stochastic twin (paired seeds)
      → Pareto + operator profile → replanning threshold → explanation (numbers verified) → human decision → audit
```

* **PortSync** (container terminal): berth, quay-crane count, yard block and AGV allocation, charging policy and
  crane inspection holds, under ETA delays, crane health risk, yard surges and low AGV batteries.
* **FactoryOS** (make-to-order shop): job sequencing and machine choice, preventive maintenance timing on risky
  machines, and **QuotePulse**: RFQ lead time and price as a what-if plan.

Everything is synthetic and reproducible from a seed. Nothing executes automatically: plans are recommendations.

**Live dashboard:** https://abhiroopverma.github.io/Orchestration-OS/ — replay a day and a half of terminal operations in two
minutes (current plan vs recommended, same simulated world), the decision with every candidate plan, the factory maintenance
trade-off and quotes, and the synthetic data with its hidden truth. Static files in `docs/`, rebuilt with `oos dashboard --out docs`.

## Quickstart

```bash
pip install -e ".[dev]"          # core: numpy, pandas, scipy, pydantic
pip install -e ".[opt]"          # optional: OR-Tools CP-SAT exact optimiser (used automatically if present)

oos demo port    --html runs/port.html      # the deck's 11:40 disruption, end to end (~1-2 min)
oos demo factory --html runs/factory.html   # M3 health risk + rush order + RFQ quote menu (~5 s)
oos datagen factory --preset small --out data/factory   # 90 days of plant history with hidden ground truth
oos datagen port --days 90 --ops-days 1 --out data/port # liner calls, ETA updates, AIS tracks, terminal ops
oos check-data data/factory                              # data-quality checks scored vs injected errors
oos dashboard --out docs                                 # rebuild the static dashboard from fresh runs (~1-2 min)
pytest -q
```

## What a run looks like (port, `oos demo port`)

| plan | source | P(better) | weighted lateness (wmin) | crane idle waiting for AGVs (h) | changes |
|---|---|---:|---:|---:|---:|
| incumbent (FCFS plan from before the event) | rule | – | 4,945 | 173 | 0 |
| isolated berth + crane optimiser | annealer | 0.00 | 68,807 | 1,780 | 7 |
| joint planner (balanced profile) | annealer | 0.00 | 9,192 | 210 | 7 |
| **twin-guided search** | planner proposes, twin judges | **1.00** | **4,557 (−8%)** | **146** | **3** |

(20 paired simulations; 95% CI on the lateness improvement −437 to −340 wmin. Numbers from the synthetic deck scenario.)

The isolated optimiser looks best in its own model and collapses in the twin. That is the project's thesis made
measurable: optimising one resource moves the bottleneck (here: AGVs). See `docs/RESULTS.md` for the full findings,
including the ones that did not go the way the pitch deck assumed.

## Layout

```
src/oos/kernel/        types, CRN streams, DES engine, evaluator, Pareto, replan policy, twin search,
                       explainer (+ numeric verifier), audit log, data-quality checks, orchestrator
src/oos/domains/port/  model, generator, planning model (SGS + annealer), CP-SAT, twin, validator, disruptions
src/oos/domains/factory/  model, generator, planning (FJSP + PM), CP-SAT, twin, validator, QuotePulse
src/oos/datagen/       factory + port history generators with hidden ground truth, dirty-data injection
experiments/           planning-model validation vs the twin, ground-truth recovery baselines
src/oos/dashboard/     payload builder (runs + packed replay logs) and the plain-JS/CSS front end
docs/                  the built dashboard (index.html, assets/, data/) + DESIGN.md, DATA.md, RESULTS.md
```

## Docs

* [`docs/DESIGN.md`](docs/DESIGN.md): architecture, the flaws in the original plan and how each was fixed
* [`docs/DATA.md`](docs/DATA.md): real public datasets worth using, synthetic data schemas and ground truth
* [`docs/RESULTS.md`](docs/RESULTS.md): what the experiments show, honestly
