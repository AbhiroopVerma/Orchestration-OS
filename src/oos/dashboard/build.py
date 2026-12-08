"""Build the dashboard: a static site (GitHub Pages ready) or one self-contained HTML file.

    oos dashboard --out docs            # docs/index.html + docs/assets/* + docs/data/*.json
    oos dashboard --single runs/dashboard.html
"""

from __future__ import annotations

import json
import math
import shutil
import time
from pathlib import Path

from .payload import data_payload, factory_payload, port_payload

STATIC = Path(__file__).parent / "static"


def build_payload(seeds_port: int = 20, seeds_factory: int = 30, workers: int = 2, twin_rounds: int = 5,
                  log=print) -> tuple[dict, dict]:
    t0 = time.perf_counter()
    log("port: deck scenario, candidates, twin evaluation, replays ...")
    port = port_payload(seeds=seeds_port, workers=workers, twin_rounds=twin_rounds,
                        replay_plans=("incumbent", "isolated-berth-qc"))
    log(f"  done in {port['build_s']}s")
    log("factory: first-build scenario, candidates, replays, quote menu ...")
    factory = factory_payload(seeds=seeds_factory, workers=workers)
    log(f"  done in {factory['build_s']}s")
    log("data: plant + port history with hidden truth, checks, baselines ...")
    data = data_payload()
    log(f"  done in {data['build_s']}s")
    replays = {"port": port.pop("replays")}
    ev = port["eval"]
    hours = max(replays["port"][k]["end"] for k in (ev["incumbent"], ev["recommended"]) if k in replays["port"]) / 60
    port["replays_meta"] = {"plans": list(replays["port"]), "hours": round(hours, 1)}
    dash = {"built": time.strftime("%Y-%m-%d %H:%M"), "build_s": round(time.perf_counter() - t0, 1),
            "port": port, "factory": factory, "data": data}
    return dash, replays


def _clean(o):
    """NaN / inf are valid JavaScript but invalid JSON: turn them into null everywhere."""
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else o
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def _dump(obj) -> str:
    # allow_nan=False makes any leftover NaN a build error instead of a broken page
    return json.dumps(_clean(json.loads(json.dumps(obj, default=str))), separators=(",", ":"), allow_nan=False)


REPORT_CSS = """
.report { display: grid; grid-template-columns: 240px minmax(0, 760px); gap: 28px; justify-content: center; align-items: start; }
.toc { position: sticky; top: 92px; padding: 16px 18px; font-size: 14px; max-height: calc(100vh - 120px); overflow: auto; }
.toc a { display: block; color: var(--muted); text-decoration: none; padding: 4px 0; line-height: 1.35; }
.toc a:hover { color: var(--ink); }
.toc ul { list-style: none; margin: 0; padding: 0; } .toc ul ul { padding-left: 12px; font-size: 13px; }
article.glass { padding: 34px 42px 40px; font-size: 16.5px; line-height: 1.72;
  /* a live backdrop blur fails to paint on very tall elements (GPU texture limit): use a solid frosted tint */
  backdrop-filter: none; -webkit-backdrop-filter: none; background: rgba(12, 30, 45, 0.86); }
article h1 { font-size: clamp(30px, 4vw, 42px); margin-bottom: 6px; }
article h1 + p em { color: var(--muted); font-style: normal; }
article h2 { font-size: 26px; margin: 44px 0 12px; padding-top: 18px; border-top: 1px solid var(--edge); }
article h3 { font-size: 19px; margin: 28px 0 8px; color: var(--ink); }
article p, article li { color: #d5e1ec; } article p + p { margin-top: 14px; }
article strong { color: var(--ink); }
article ol, article ul { padding-left: 22px; margin: 12px 0; } article li + li { margin-top: 6px; }
article blockquote { margin: 18px 0; padding: 14px 18px; border-left: 3px solid var(--sodium); background: rgba(242,169,59,.08); border-radius: 0 12px 12px 0; }
article blockquote p { color: var(--ink); font-size: 17.5px; }
article code { font-size: .9em; background: rgba(0,0,0,.28); padding: 1px 6px; border-radius: 6px; border: 1px solid var(--edge); }
article table { width: 100%; border-collapse: collapse; margin: 16px 0 20px; font-size: 14.5px; line-height: 1.45; display: block; overflow-x: auto; }
article th { text-align: left; font: 600 14px var(--display); color: var(--muted); padding: 8px 10px; border-bottom: 1px solid var(--edge-strong); }
article td { padding: 8px 10px; border-bottom: 1px solid var(--edge); vertical-align: top; }
article td:not(:first-child), article th:not(:first-child) { text-align: inherit; }
.bar a.tabs-link { font: 600 15px var(--display); color: var(--muted); text-decoration: none; padding: 7px 14px; border-radius: var(--r-ctl); }
.bar a.tabs-link:hover { color: var(--ink); }
.bar a.tabs-link.on { color: var(--ink); background: var(--glass-strong); border: 1px solid var(--edge); }
@media (max-width: 1000px) { .report { grid-template-columns: minmax(0, 1fr); } .toc { position: static; max-height: none; } article.glass { padding: 22px 18px; font-size: 16px; } }
"""


def write_report(out: str | Path, source: Path | None = None) -> Path | None:
    """Render docs/REPORT.md into report.html in the site's style (needs the 'markdown' package)."""
    try:
        import markdown
    except ImportError:
        print("report.html skipped: pip install markdown")
        return None
    out = Path(out)
    src = source or out / "REPORT.md"
    if not src.exists():
        return None
    md = markdown.Markdown(extensions=["tables", "toc", "sane_lists"], extension_configs={"toc": {"toc_depth": "2-3"}})
    body = md.convert(src.read_text())
    toc = md.toc
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Orchestration OS: project report</title>
<meta name="description" content="How and why Orchestration OS was built: decision loop, stochastic twin, planners, data with hidden truth, results and limits.">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/barlow@5/400.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/barlow@5/600.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/barlow-semi-condensed@5/600.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/barlow-semi-condensed@5/700.css">
<link rel="stylesheet" href="assets/app.css"><style>{REPORT_CSS}</style></head>
<body><div class="lights" aria-hidden="true"><i></i><i></i><i></i></div>
<header class="bar glass"><div class="mark">Orchestration OS<small>project report</small></div>
<nav class="tabs"><a class="tabs-link" href="index.html#overview">Dashboard</a><a class="tabs-link" href="index.html#port">PortSync</a>
<a class="tabs-link" href="index.html#factory">FactoryOS</a><a class="tabs-link on" href="report.html" aria-current="page">Report</a></nav></header>
<main><div class="report"><nav class="toc glass" aria-label="Contents">{toc}</nav><article class="glass">{body}</article></div></main>
<footer class="foot">Synthetic scenarios: every number is simulated and illustrative. <a href="https://github.com/AbhiroopVerma/Orchestration-OS">Source on GitHub</a>.</footer>
</body></html>"""
    path = out / "report.html"
    path.write_text(page)
    return path


def write_site(out: str | Path, dash: dict, replays: dict) -> Path:
    out = Path(out)
    (out / "assets").mkdir(parents=True, exist_ok=True)
    (out / "data").mkdir(parents=True, exist_ok=True)
    shutil.copy(STATIC / "app.css", out / "assets" / "app.css")
    shutil.copy(STATIC / "app.js", out / "assets" / "app.js")
    # data as script files (not fetched JSON): works on GitHub Pages *and* when index.html is opened from disk,
    # where browsers block fetch(). The replay file is injected lazily by app.js when the PortSync tab opens.
    for stale in ("dashboard.json", "replays.json"):
        (out / "data" / stale).unlink(missing_ok=True)
    (out / "data" / "dashboard.js").write_text("window.__OOS__=" + _js(dash) + ";")
    (out / "data" / "replays.js").write_text("window.__OOS_REPLAYS__=" + _js(replays) + ";")
    html = (STATIC / "index.html").read_text()
    html = html.replace("<!--CSS-->", '<link rel="stylesheet" href="assets/app.css">')
    html = html.replace("<!--DATA-->", '<script src="data/dashboard.js"></script>')
    html = html.replace("<!--JS-->", '<script src="assets/app.js"></script>')
    (out / "index.html").write_text(html)
    (out / ".nojekyll").write_text("")  # serve files as-is on GitHub Pages
    write_report(out)
    return out / "index.html"


def _js(obj) -> str:
    return _dump(obj).replace("</", "<\\/")


def write_single(path: str | Path, dash: dict, replays: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    html = (STATIC / "index.html").read_text()
    css = (STATIC / "app.css").read_text()
    js = (STATIC / "app.js").read_text()
    html = html.replace("<!--CSS-->", f"<style>\n{css}\n</style>")
    html = html.replace("<!--DATA-->", f"<script>window.__OOS__={_js(dash)};window.__OOS_REPLAYS__={_js(replays)};</script>")
    html = html.replace("<!--JS-->", f"<script>\n{js}\n</script>")
    path.write_text(html)
    return path
