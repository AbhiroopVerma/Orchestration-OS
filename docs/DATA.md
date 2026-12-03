# Data

## Real public data worth using

| need | dataset | notes |
|---|---|---|
| vessel ETA prediction | Danish Maritime Authority AIS (daily CSV), NOAA MarineCadastre AIS | the one place real data beats synthetic for the port pack; schema mirrored by `datagen/port_history.py` `ais` |
| berth allocation benchmarks | Cordeau et al. (2005) BAP instances; Meisel & Bierwirth BACAP instances | check the CP-SAT model's optimality gap; verify sources and best-known values when downloading |
| machine degradation | NASA C-MAPSS (run-to-failure), NASA/IMS and CWRU bearing vibration | proxies for the health models; label them as proxies |
| predictive-maintenance tables | Microsoft Azure Predictive Maintenance (Kaggle), AI4I 2020 (UCI) | telemetry + errors + maintenance + failures in ERP-like tables |
| scheduling benchmarks | Taillard, Fisher–Thompson ft06/ft10 (job shop), Brandimarte MK01–MK10 (flexible job shop) | compare against best-known makespans |
| quotes / RFQs | none public | synthetic by necessity |

Downloads happen on your machine (this repo never fetches data). Put real data under `data/real/...` and write an
adapter into the same schemas as below, so nothing downstream changes.

## Synthetic data with hidden ground truth

The generators simulate a world whose parameters only they know, then write what a real company would log.
Every dataset has three folders:

* `clean/`: what the systems would contain if nothing went wrong
* `raw/`: the same with injected data-quality problems
* `ground_truth/`: hidden parameters, hidden state, the dirty-data log (`params.json`, `health.csv.gz`, ...)

### Factory (`oos datagen factory --preset tiny|small|medium|large`)

| preset | days | machines | step | telemetry rows |
|---|---:|---:|---:|---:|
| tiny | 14 | 9 | 10 min | 18k |
| small | 90 | 9 | 10 min | 117k |
| medium | 365 | 18 | 10 min | 946k |
| large | 365 | 45 | 5 min | 4.7M |

Observable tables (`clean/`): `machines`, `routings`, `telemetry` (vibration_rms_mm_s, temperature_c,
spindle_current_a, hydraulic_bar, power_kw, load, status), `events` (W1xx warnings, F2xx failures),
`maintenance` (PM/CM, free-text notes with typos), `orders`, `work_orders` (planned vs actual, scrap), `rfqs`
(our quote + won/lost, never the competitor's price).

Hidden truth (`ground_truth/`): per-machine wear rates for 3 modes (bearing, spindle, hydraulic) as gamma processes;
failure thresholds; `health.csv.gz` (wear ratio per mode over time); `failures.csv` (true failure mode);
`rfq_truth.csv` (customer budget, competitor price and lead time, lead-time sensitivity); `params.json` (sensor
equations, PM restoration factors, win rule).

Built-in realism: mode-specific sensor signatures, job-specific confounders (material/tooling shifts vibration and
spindle load per work order), sensor drift and dropouts, warnings that usually but not always precede failures,
false alarms, PM that restores bearing and hydraulic wear but barely touches spindle-motor wear, scrap rising with
bearing wear, won RFQs becoming real orders that load the plant.

### Port (`oos datagen port --days N --ops-days K`)

`vessel_calls` (proforma ETA, committed ETD, actual arrival, class, moves), `eta_updates` (announced ETA at
72/48/24/12/6 h), `ais` (lat/lon, SOG, COG, distance to port, draught, status every 30 min over the last 72 h),
and with `--ops-days`: `crane_moves`, `agv_trips`, `charging`, `yard_snapshots`, `qc_failures` from the twin.
Hidden: per-service reliability effect, AR(1) monsoon-season weather, delay propagation along rotations, and the
full delay decomposition of every call.

### Dirty data (`datagen/dirty.py`)

Missing values, duplicate rows, ID variants (`M03` → `M-03`, `m03`, ` M03`), timezone shifts, Celsius logged as
Fahrenheit, bar logged as psi, stuck sensors, spikes. Each injection is logged (`ground_truth/dirty_log.csv`), so
`oos check-data` reports precision and recall of the checks (≥ 96% on all issue types for telemetry).

## What to do with it (ML track)

`experiments/factory_truth_recovery.py` has baselines that score themselves against the hidden truth:
sensor-vs-wear correlations, failure-mode classification (random forest, ~0.88 vs 0.53 majority on `small`), and an
RFQ win model (logistic, held-out AUC ~0.86). Natural next steps: survival models for remaining useful life,
quantile regression for ETA from AIS, a win model that recovers per-customer lead-time sensitivity.
