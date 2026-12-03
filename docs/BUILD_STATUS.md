# Build status (4 Dec 2026): repo `AbhiroopVerma/Orchestration-OS`

Answers to §14: defaults confirmed (solo first, hobby project, no pilot partner, Streamlit later, template-first explanations).

**Built and tested (CI green with OR-Tools):** phases P0–P4 plus the data work, in a different order than §10 because the experiments forced it.

- **Kernel:** typed plans/KPIs/profiles, keyed random streams (CRN), a dependency-free event engine (replaces SimPy; it has a pluggable dispatch policy for RL), paired multi-seed evaluator with bootstrap CIs and Wilson P(better), Pareto + profile scores, replan policy, twin-guided search, explainer with numeric verifier, SQLite audit log, data-quality checks.
- **Port:** model, scenario generator + the deck's 11:40 event, AGV-level twin, planning model (SGS) with rule / isolated / annealer planners, CP-SAT model, independent validator, twin calibration.
- **Factory:** flexible job shop + PM decisions, twin with breakdowns, rules / annealer / CP-SAT, validator, QuotePulse (what-if quote, displacement cost, lead-time/price menu).
- **Data:** factory + port history generators with hidden ground truth and logged dirty-data injection; `oos` CLI; HTML decision report.

**Deviations from this plan, found by building:**

1. SimPy → own event engine (RL stepping, zero deps).
2. Added **yard-crane throughput** as a coupled resource.
3. **AGV allocation level** is a decision, and AGV overload is a soft cost. A hard AGV cap made the planner serialise vessels.
4. The planner is **calibrated against the twin** (AGV cycle ×1.39).
5. No deterministic model ranks plans well (Spearman 0.67–0.78), so **twin-guided search** (planner proposes, twin judges) became core.
6. Charging is a policy choice (threshold vs lookahead) inside the twin, not a separate CP-SAT sub-solve yet.

**Headline results (synthetic):**

- Port: twin-guided plan −8% weighted lateness vs the incumbent, P(better)=1.00 over 20 paired seeds, 3 changes.
- The isolated optimiser is 14× worse in the twin (the thesis, measured).
- CP-SAT halves the coupled planning cost vs the annealer.
- Factory: PM on M3 within 8 h saves ~$590 in expected cost vs no PM.
- Data checks score ≥96% precision/recall against the injection log.

**Next:**

1. `oos demo port --solver cpsat`: does the exact plan win in the twin?
2. Main experiment over many random scenarios.
3. Streamlit UI (approve/edit/reject).
4. RL dispatching env.
5. ETA quantile model on real AIS.
6. BAP/FJSP benchmark loaders.
