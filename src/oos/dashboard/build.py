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
