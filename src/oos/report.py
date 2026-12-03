"""Self-contained HTML decision report (no dependencies): plan comparison, Gantt, explanation, audit."""

from __future__ import annotations

import html
import json
from typing import Any

from .kernel.orchestrator import Recommendation

PALETTE = ["#4C78A8", "#F58518", "#54A24B", "#E45756", "#72B7B2", "#EECA3B", "#B279A2", "#FF9DA6", "#9D755D",
           "#BAB0AC", "#2E86AB", "#A23B72"]


def _gantt(plan, rows_key, label_fn, clock, t0: float, width: int = 980, row_h: int = 22) -> str:
    asg = plan.assignments
    if not asg:
        return ""
    rows = sorted({rows_key(a) for a in asg} | {d["machine"] for d in plan.extras.get("pm", [])})
    tmin = t0
    tmax = max(max(a.end for a in asg), max((d["end"] for d in plan.extras.get("pm", [])), default=t0))
    span = max(1.0, tmax - tmin)
    left, top = 70, 24
    W = width - left - 10
    H = top + row_h * len(rows) + 10
    tasks = sorted({a.task_id for a in asg})
    color = {t: PALETTE[i % len(PALETTE)] for i, t in enumerate(tasks)}
    out = [f'<svg viewBox="0 0 {width} {H}" width="100%" role="img" aria-label="Gantt chart">']
    for k in range(9):
        x = left + W * k / 8
        t = tmin + span * k / 8
        out.append(f'<line x1="{x:.1f}" y1="{top - 4}" x2="{x:.1f}" y2="{H - 6}" class="grid"/>')
        out.append(f'<text x="{x:.1f}" y="{top - 8}" class="tick">{html.escape(clock(t))}</text>')
    for i, r in enumerate(rows):
        y = top + i * row_h
        out.append(f'<text x="{left - 8}" y="{y + row_h * 0.65:.1f}" class="row">{html.escape(r)}</text>')
    for a in asg:
        i = rows.index(rows_key(a))
        x = left + W * (a.start - tmin) / span
        w = max(1.5, W * (a.end - a.start) / span)
        y = top + i * row_h + 3
        tip = html.escape(label_fn(a))
        out.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{row_h - 6}" rx="3" fill="{color[a.task_id]}">'
                   f'<title>{tip}</title></rect>')
        if w > 34:
            out.append(f'<text x="{x + 4:.1f}" y="{y + row_h * 0.5:.1f}" class="bar">{html.escape(a.task_id)}</text>')
    for d in plan.extras.get("pm", []):
        i = rows.index(d["machine"])
        x = left + W * (d["start"] - tmin) / span
        w = max(2, W * (d["end"] - d["start"]) / span)
        out.append(f'<rect x="{x:.1f}" y="{top + i * row_h + 3}" width="{w:.1f}" height="{row_h - 6}" class="pm">'
                   f'<title>PM {d["machine"]}</title></rect>')
    out.append("</svg>")
    return "\n".join(out)


def render(rec: Recommendation, domain_name: str, title: str, clock, extra_sections: list[tuple[str, str]] | None = None,
           kpi_cols: list[str] | None = None) -> str:
    rows = rec.table()
    specs = {}
    cols = kpi_cols or [k for k in rows[0] if k not in ("plan", "source", "score", "pareto", "errors", "p_better")]
    head = "".join(f"<th>{html.escape(c)}</th>" for c in ["plan", "source", "score", "P(better)", "valid", *cols])
    body = []
    for r in rows:
        cls = "rec" if r["plan"] == rec.selection.recommended_id else ("inc" if r["plan"] == rec.incumbent_id else "")
        badge = " ★" if r["pareto"] else ""
        cells = [f"<td>{html.escape(r['plan'])}{badge}</td>", f"<td>{html.escape(r['source'])}</td>",
                 f"<td>{r['score']:+.3f}</td>", f"<td>{r['p_better']:.2f}</td>",
                 f"<td>{'✗ ' + str(r['errors']) if r['errors'] else '✓'}</td>"]
        cells += [f"<td>{r[c]:,.2f}</td>" if isinstance(r[c], float) else f"<td>{r[c]}</td>" for c in cols]
        body.append(f'<tr class="{cls}">{"".join(cells)}</tr>')
    plan = rec.recommended
    if domain_name == "port":
        g = _gantt(plan, lambda a: a.option["berth"],
                   lambda a: f"{a.task_id} {a.option['berth']} {a.option['cranes']} QC yard {a.option['yard']} "
                             f"{clock(a.start)}-{clock(a.end)}", clock, rec.state.now)
    else:
        g = _gantt(plan, lambda a: a.option["machine"],
                   lambda a: f"{a.key} on {a.option['machine']} {clock(a.start)}-{clock(a.end)}", clock, rec.state.now)
    sel = rec.selection
    rejected = "".join(f"<li><b>{html.escape(k)}</b>: {html.escape(v)}</li>" for k, v in sel.rejected.items())
    extra = "".join(f"<h2>{html.escape(h)}</h2>{c}" for h, c in (extra_sections or []))
    timings = ", ".join(f"{k} {v:.1f}s" for k, v in rec.timings.items())
    facts = html.escape(json.dumps(rec.explanation.facts, indent=1, default=str))
    del specs
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>
<style>
:root {{ --fg:#1d2433; --muted:#5b6475; --line:#e3e6ec; --bg:#fbfbfd; --accent:#2f6fde; --good:#e8f3ea; --inc:#f4f5f8; }}
@media (prefers-color-scheme: dark) {{ :root {{ --fg:#e6e8ee; --muted:#9aa3b5; --line:#2c3240; --bg:#151922;
  --accent:#7aa7ff; --good:#1f3326; --inc:#1c212c; }} }}
body {{ font: 14px/1.5 system-ui, -apple-system, Segoe UI, sans-serif; color:var(--fg); background:var(--bg);
  max-width: 1100px; margin: 24px auto; padding: 0 16px; }}
h1 {{ font-size: 22px; margin: 0 0 4px; }} h2 {{ font-size: 16px; margin: 28px 0 8px; }}
.sub {{ color: var(--muted); margin-bottom: 16px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 12.5px; font-variant-numeric: tabular-nums; }}
th, td {{ border-bottom: 1px solid var(--line); padding: 5px 6px; text-align: right; white-space: nowrap; }}
th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align: left; }}
tr.rec td {{ background: var(--good); font-weight: 600; }} tr.inc td {{ background: var(--inc); }}
.scroll {{ overflow-x: auto; }}
pre {{ white-space: pre-wrap; background: var(--inc); padding: 12px; border-radius: 8px; border: 1px solid var(--line); }}
svg .grid {{ stroke: var(--line); }} svg .tick {{ font-size: 10px; fill: var(--muted); text-anchor: middle; }}
svg .row {{ font-size: 11px; fill: var(--fg); text-anchor: end; }} svg .bar {{ font-size: 10px; fill: #fff; }}
svg .pm {{ fill: none; stroke: #E45756; stroke-width: 2; stroke-dasharray: 3 2; }}
details {{ margin-top: 8px; }} .note {{ color: var(--muted); font-size: 12px; }}
</style></head><body>
<h1>{html.escape(title)}</h1>
<div class="sub">Profile <b>{html.escape(rec.profile)}</b> · {len(rec.candidates)} candidate plans ·
{rec.report.plans[rec.incumbent_id].n_seeds} paired simulations each · {html.escape(timings)}</div>
<h2>Recommendation</h2><pre>{html.escape(rec.explanation.text)}</pre>
<h2>Candidate plans (simulated means; ★ = Pareto front)</h2>
<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>
<p class="note">Score = profile-weighted relative improvement vs. the current plan (0 = current plan). P(better) = share of
paired runs where the plan beats the current plan on the primary KPI. Invalid plans can never be recommended.</p>
<h2>Recommended plan: {html.escape(plan.id)}</h2>{g}
<h2>Why other plans were not chosen</h2><ul>{rejected or "<li>none</li>"}</ul>
{extra}
<details><summary>Structured facts behind the explanation (every number in the text comes from here)</summary>
<pre>{facts}</pre></details>
<p class="note">Synthetic scenario. All numbers are simulated and illustrative, not operational data. Recommendations only;
a human approves, edits or rejects.</p>
</body></html>"""


def to_file(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def kv_table(d: dict[str, Any]) -> str:
    return "<table>" + "".join(f"<tr><td>{html.escape(str(k))}</td><td>{html.escape(str(v))}</td></tr>"
                               for k, v in d.items()) + "</table>"
