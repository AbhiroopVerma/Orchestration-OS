"""The closed decision loop, domain-agnostic.

event -> apply_event -> candidates (incumbent, baselines, optimiser x profiles)
      -> validate (independent) -> evaluate (CRN, paired) -> Pareto + profile score
      -> replanning policy -> explanation -> human decision -> audit -> new incumbent
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .audit import AuditLog
from .domain import Domain
from .evaluator import EvalReport, evaluate
from .explain import Explanation, Rewriter, explain
from .pareto import pareto_front, profile_score
from .replan import ReplanPolicy, Selection, has_errors, select
from .types import Event, Plan, Profile, Severity, Violation, plan_diff


@dataclass
class Recommendation:
    id: str
    event: Event | None
    profile: str
    state: Any
    incumbent_id: str
    candidates: list[Plan]
    violations: dict[str, list[Violation]]
    report: EvalReport
    scores: dict[str, float]
    pareto: list[str]
    selection: Selection
    explanation: Explanation
    timings: dict[str, float] = field(default_factory=dict)

    def plan(self, pid: str) -> Plan:
        return next(p for p in self.candidates if p.id == pid)

    @property
    def recommended(self) -> Plan:
        return self.plan(self.selection.recommended_id)

    def table(self) -> list[dict[str, Any]]:
        """Flat comparison table (one row per candidate) for CLI / UI."""
        rows = []
        for p in self.candidates:
            pe = self.report.plans[p.id]
            row: dict[str, Any] = {
                "plan": p.id,
                "source": p.source,
                "score": round(self.scores[p.id], 4),
                "pareto": p.id in self.pareto,
                "errors": sum(v.severity == Severity.ERROR for v in self.violations[p.id]),
                "p_better": round(pe.p_better, 2),
            }
            for k, s in pe.kpis.items():
                row[k] = round(s.mean, 2)
            rows.append(row)
        return rows


class Orchestrator:
    def __init__(
        self,
        domain: Domain,
        profiles: list[Profile],
        policy: ReplanPolicy | None = None,
        n_seeds: int = 30,
        workers: int | None = None,
        solver: str = "auto",
        time_limit: float = 10.0,
        audit: AuditLog | None = None,
        rewriter: Rewriter | None = None,
    ):
        self.domain = domain
        self.profiles = {p.name: p for p in profiles}
        self.policy = policy or ReplanPolicy()
        self.n_seeds = n_seeds
        self.workers = workers
        self.solver = solver
        self.time_limit = time_limit
        self.audit = audit or AuditLog()
        self.rewriter = rewriter

    # ---------------------------------------------------------------------------------------------
    def step(self, state: Any, incumbent: Plan, event: Event | None = None, profile: str = "balanced"):
        T: dict[str, float] = {}
        t = time.perf_counter()
        if event is not None:
            state = self.domain.apply_event(state, event)
        T["apply_event"] = time.perf_counter() - t

        t = time.perf_counter()
        cands = self.domain.candidates(
            state, incumbent, list(self.profiles.values()), solver=self.solver, time_limit=self.time_limit
        )
        if not any(p.id == incumbent.id for p in cands):
            cands.insert(0, incumbent)
        T["plan_generation"] = time.perf_counter() - t

        t = time.perf_counter()
        viol = {p.id: self.domain.validate(state, p) for p in cands}
        T["validation"] = time.perf_counter() - t

        t = time.perf_counter()
        report = evaluate(self.domain, state, cands, self.n_seeds, baseline_id=incumbent.id, workers=self.workers)
        T["simulation"] = time.perf_counter() - t

        rec = self._decide_and_explain(state, incumbent, event, profile, cands, viol, report, T)
        self.audit.log_recommendation(self.domain.name, rec)
        return state, rec

    def _decide_and_explain(self, state, incumbent, event, profile_name, cands, viol, report, T):
        specs = {k.name: k for k in self.domain.kpis}
        prof = self.profiles[profile_name]
        base = report.plans[incumbent.id].means()
        scores = {p.id: profile_score(report.plans[p.id].means(), base, prof, specs) for p in cands}
        dec_kpis = sorted({n for pr in self.profiles.values() for n in pr.weights} | {report.primary})
        dspecs = [specs[n] for n in dec_kpis]
        valid = [p.id for p in cands if not has_errors(viol[p.id])]
        front = pareto_front({pid: report.plans[pid].means() for pid in valid}, dspecs) if valid else []
        n_changes = {p.id: plan_diff(incumbent, p, self.domain.option_keys)["n_changed"] for p in cands}
        sel = select(
            incumbent.id,
            scores,
            {pid: pe.p_better for pid, pe in report.plans.items()},
            {pid: pe.p_better_ci[0] for pid, pe in report.plans.items()},
            front,
            viol,
            n_changes,
            self.policy,
        )
        # what other profiles would pick (no threshold, valid plans only) -> shows sensitivity to weights
        others = {}
        for pr in self.profiles.values():
            if pr.name == profile_name or not valid:
                continue
            sc = {pid: profile_score(report.plans[pid].means(), base, pr, specs) for pid in valid}
            others[pr.name] = max(sc, key=sc.get)
        facts = self._facts(state, incumbent, cands, viol, report, scores, front, sel, prof, others, dec_kpis)
        expl = explain(facts, self.rewriter)
        return Recommendation(
            id=uuid.uuid4().hex[:12], event=event, profile=profile_name, state=state, incumbent_id=incumbent.id,
            candidates=cands, violations=viol, report=report, scores=scores, pareto=front, selection=sel,
            explanation=expl, timings=T,
        )

    def _kpi_rows(self, report: EvalReport, pid: str, names: list[str]) -> list[dict[str, Any]]:
        specs = {k.name: k for k in self.domain.kpis}
        rows = []
        for n in names:
            s, sp = report.plans[pid].kpis[n], specs[n]
            base = report.plans[report.baseline_id].kpis[n].mean
            material = abs(s.diff_mean) >= 0.005 * max(abs(base), sp.scale)
            if not material and n != report.primary:
                continue  # no material change: keep the explanation short
            # report delta in the KPI's own direction: value change (plan - baseline)
            sign = -1.0 if sp.direction == "min" else 1.0
            delta = sign * s.diff_mean
            lo, hi = sorted((sign * s.diff_ci_low, sign * s.diff_ci_high))
            rows.append({
                "name": n, "label": sp.description or n, "unit": sp.unit,
                "delta": round(delta, 3), "delta_lo": round(lo, 3), "delta_hi": round(hi, 3),
                "mean": round(s.mean, 3), "worse": s.diff_mean < -1e-9,
            })
        return rows

    def _facts(self, state, incumbent, cands, viol, report, scores, front, sel, prof, others, dec_kpis):
        specs = {k.name: k for k in self.domain.kpis}
        rec_plan = next(p for p in cands if p.id == sel.recommended_id)
        keep = rec_plan.id == incumbent.id

        def checks(pid):
            vs = viol[pid]
            return {
                "errors": sum(v.severity == Severity.ERROR for v in vs),
                "warnings": sum(v.severity == Severity.WARNING for v in vs),
                "warning_msgs": [v.message for v in vs if v.severity == Severity.WARNING][:5],
            }

        pe = report.plans[rec_plan.id]
        rec = {
            "id": rec_plan.id, "label": rec_plan.id, "source": rec_plan.source,
            "kpis": self._kpi_rows(report, rec_plan.id, dec_kpis),
            "p_better": {"p": round(pe.p_better, 2), "lo": round(pe.p_better_ci[0], 2),
                         "hi": round(pe.p_better_ci[1], 2)},
            "changes": self.domain.describe_changes(state, incumbent, rec_plan) if not keep else [],
            "checks": checks(rec_plan.id),
            "score": round(scores[rec_plan.id], 4),
        }
        facts: dict[str, Any] = {
            "ci_level": 95, "n_seeds": len(report.seeds), "profile": prof.name,
            "profile_weights": prof.weights, "primary": report.primary,
            "primary_label": specs[report.primary].description or report.primary,
            "keep_current": keep, "reason": sel.reason, "needs_review": sel.needs_review,
            "baseline": {"id": incumbent.id, "label": incumbent.id},
            "recommended": rec, "pareto": front,
            "other_profiles": {k: v for k, v in others.items()},
        }
        if keep:
            alts = [p for p in cands if p.id != incumbent.id]
            if alts:
                best = max(alts, key=lambda p: scores[p.id])
                facts["best_alternative"] = {
                    "id": best.id, "label": best.id, "source": best.source,
                    "why_not": sel.rejected.get(best.id, "not selected"),
                    "kpis": self._kpi_rows(report, best.id, dec_kpis),
                }
        return facts

    # ---------------------------------------------------------------------------------------------
    def decide(
        self,
        rec: Recommendation,
        decision: str,
        plan_id: str | None = None,
        edited_plan: Plan | None = None,
        user: str = "operator",
        reason: str = "",
    ) -> tuple[Plan, list[Violation]]:
        """Record a human decision and return (new incumbent, violations of that plan)."""
        if decision == "reject":
            self.audit.log_decision(rec.id, "reject", rec.selection.recommended_id, user, reason)
            return rec.plan(rec.incumbent_id), []
        if decision == "approve":
            pid = plan_id or rec.selection.recommended_id
            plan = rec.plan(pid)
            vs = rec.violations[pid]
            if has_errors(vs):
                raise ValueError(f"plan {pid} has hard violations; cannot approve")
            self.audit.log_decision(rec.id, "approve", pid, user, reason)
            return plan, vs
        if decision == "edit":
            if edited_plan is None:
                raise ValueError("edit requires edited_plan")
            vs = self.domain.validate(rec.state, edited_plan)
            if has_errors(vs):
                return rec.plan(rec.incumbent_id), vs  # refuse: caller shows violations to the operator
            self.audit.log_decision(rec.id, "edit", edited_plan.id, user, reason, edited_plan.to_json())
            return edited_plan, vs
        raise ValueError(f"unknown decision {decision!r}")
