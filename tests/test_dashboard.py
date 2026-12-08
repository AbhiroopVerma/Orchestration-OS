import json

import pytest

from oos.dashboard.build import write_single, write_site
from oos.dashboard.payload import TSCALE, factory_payload, port_payload


@pytest.mark.slow
def test_dashboard_builds(tmp_path):
    port = port_payload(seeds=3, workers=1, twin_rounds=0, replay_plans=("incumbent",))
    factory = factory_payload(seeds=4, workers=1)
    ev = port["eval"]
    assert ev["recommended"] in {p["id"] for p in ev["plans"]}
    assert all(set(p["scores"]) == {pr["name"] for pr in ev["profiles"]} for p in ev["plans"])
    rep = port.pop("replays")
    r0 = rep[ev["incumbent"]]
    assert r0["tscale"] == TSCALE and r0["trips"]["n"] > 1000
    assert r0["end"] * TSCALE < 65535  # times fit the 16-bit packing
    assert {c["v"] for c in r0["calls"]} >= {v["id"] for v in port["state"]["vessels"]}
    assert factory["quotes"] and factory["replays"]
    dash = {"built": "test", "build_s": 0, "port": port, "factory": factory,
            "data": {"note": "skipped in test", "bad": float("nan")}}
    site = write_site(tmp_path / "site", dash, {"port": rep})
    assert site.exists() and (tmp_path / "site" / "data" / "replays.js").exists()
    js = (tmp_path / "site" / "data" / "dashboard.js").read_text()
    assert js.startswith("window.__OOS__=") and "NaN" not in js
    json.loads(js[len("window.__OOS__="):-1])  # strict JSON inside: no NaN / Infinity
    single = write_single(tmp_path / "one.html", dash, {"port": rep}).read_text()
    assert "window.__OOS__" in single and "</script>" in single and "<\\/" not in single.split("window.__OOS__")[0]
