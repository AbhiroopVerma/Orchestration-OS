"""Explanations: structured facts -> deterministic template -> (optional) LLM rewrite -> numeric check.

The LLM is never the source of a number. ``verify_numbers`` extracts every number from candidate text
and checks it exists in the facts JSON (at some rounding). If any number is unsupported, the caller
falls back to the template text. Template-only is the default ``Rewriter``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])[-−+]?\d+(?:\.\d+)?(?![A-Za-z0-9_])")


def fmt(x: float, unit: str = "") -> str:
    ax = abs(x)
    s = f"{x:.0f}" if ax >= 100 else f"{x:.1f}" if ax >= 1 else f"{x:.2f}"
    return f"{s} {unit}".strip()


def fmt_signed(x: float, unit: str = "") -> str:
    s = fmt(x, unit)
    return s if s.startswith("-") else f"+{s}"


@dataclass
class Explanation:
    text: str
    facts: dict[str, Any]
    source: str  # "template" | "llm"
    unsupported_numbers: list[str]


class Rewriter(Protocol):
    def rewrite(self, template_text: str, facts: dict[str, Any]) -> str: ...


class TemplateOnly:
    def rewrite(self, template_text: str, facts: dict[str, Any]) -> str:
        return template_text


def _walk_numbers(obj: Any) -> Iterable[float]:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, str):
        for m in NUM_RE.findall(obj):
            yield float(m.replace("−", "-"))
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_numbers(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _walk_numbers(v)


def verify_numbers(text: str, facts: dict[str, Any]) -> list[str]:
    """Return numbers in ``text`` that cannot be traced to ``facts`` (empty list = all verified)."""
    allowed = list(_walk_numbers(facts))
    bad = []
    for tok in NUM_RE.findall(text):
        x = float(tok.replace("−", "-"))
        ok = False
        for f in allowed:
            for cand in (f, -f, abs(f)):
                if any(abs(round(cand, d) - x) < 1e-9 for d in range(0, 4)):
                    ok = True
                    break
            if ok:
                break
        if not ok:
            bad.append(tok)
    return bad


def render_template(facts: dict[str, Any]) -> str:
    L: list[str] = []
    rec, base = facts["recommended"], facts["baseline"]
    n, lvl = facts["n_seeds"], facts["ci_level"]
    if facts["keep_current"]:
        L.append(f"Recommendation: keep the current plan ({base['label']}). Reason: {facts['reason']}.")
        alt = facts.get("best_alternative")
        if alt:
            L.append(f"Best alternative considered: {alt['label']} ({alt['source']}), not adopted because {alt['why_not']}.")
            if alt.get("kpis"):
                L.append(f"Its expected effect vs. current plan over {n} paired simulations:")
                for k in alt["kpis"]:
                    L.append(
                        f"  - {k['label']}: {fmt_signed(k['delta'], k['unit'])} "
                        f"({lvl}% CI {fmt(k['delta_lo'], k['unit'])} to {fmt(k['delta_hi'], k['unit'])})"
                    )
    else:
        L.append(
            f"Recommendation: adopt {rec['label']} ({rec['source']}) under the '{facts['profile']}' profile. "
            f"{facts['reason'].capitalize()}."
        )
        L.append(f"Expected effect vs. keeping the current plan ({n} paired simulations, {lvl}% CI):")
        for k in rec["kpis"]:
            L.append(
                f"  - {k['label']}: {fmt_signed(k['delta'], k['unit'])} "
                f"({fmt(k['delta_lo'], k['unit'])} to {fmt(k['delta_hi'], k['unit'])})"
                + ("  [worse]" if k["worse"] else "")
            )
        pb = rec["p_better"]
        L.append(
            f"P(better on {facts['primary_label']}) = {pb['p']:.2f} "
            f"(Wilson {lvl}% CI {pb['lo']:.2f} to {pb['hi']:.2f})."
        )
    if rec.get("changes"):
        L.append("What changes:")
        L.extend(f"  - {c}" for c in rec["changes"])
    chk = rec["checks"]
    L.append(f"Constraint checks: {chk['errors']} hard violations, {chk['warnings']} warnings.")
    L.extend(f"  - warning: {w}" for w in chk["warning_msgs"])
    if facts.get("other_profiles"):
        L.append(
            "Under other profiles: "
            + "; ".join(f"{p} would pick {lab}" for p, lab in facts["other_profiles"].items())
            + "."
        )
    if facts.get("needs_review"):
        L.append("Flag: confidence is low. Human review is required before acting.")
    L.append("Decision: the operator approves, edits or rejects. Nothing is executed automatically.")
    return "\n".join(L)


def explain(facts: dict[str, Any], rewriter: Rewriter | None = None) -> Explanation:
    tmpl = render_template(facts)
    rewriter = rewriter or TemplateOnly()
    text = rewriter.rewrite(tmpl, facts)
    if text is tmpl or text == tmpl:
        return Explanation(tmpl, facts, "template", [])
    bad = verify_numbers(text, facts)
    if bad:
        return Explanation(tmpl, facts, "template", bad)
    return Explanation(text, facts, "llm", [])
