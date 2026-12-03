import json

import numpy as np
import pandas as pd
import pytest
from scipy.stats import spearmanr

from oos.cli import main as cli_main
from oos.datagen.factory_history import FactoryHistoryConfig
from oos.datagen.factory_history import generate as gen_factory
from oos.datagen.port_history import PortHistoryConfig
from oos.datagen.port_history import generate as gen_port
from oos.kernel.dataquality import check_telemetry, normalise_id, score


@pytest.fixture(scope="module")
def plant(tmp_path_factory):
    out = tmp_path_factory.mktemp("plant")
    d = gen_factory(FactoryHistoryConfig(days=21, seed=3), out)
    return out, d


def test_factory_outputs_and_reproducibility(plant, tmp_path):
    out, d = plant
    for f in ["clean/telemetry.csv.gz", "clean/work_orders.csv", "clean/rfqs.csv", "raw/telemetry.csv.gz",
              "ground_truth/params.json", "ground_truth/health.csv.gz", "ground_truth/dirty_log.csv", "datacard.json"]:
        assert (out / f).exists(), f
    card = json.loads((out / "datacard.json").read_text())
    assert card["rows"]["telemetry"] == 21 * 144 * 9
    d2 = gen_factory(FactoryHistoryConfig(days=21, seed=3), tmp_path, write=False)
    pd.testing.assert_frame_equal(d["telemetry"], d2["telemetry"])


def test_sensors_track_hidden_health(plant):
    _, d = plant
    df = d["telemetry"].merge(d["truth/health"], on=["ts", "machine_id"])
    run = df[df.status == "run"].dropna(subset=["vibration_rms_mm_s", "hydraulic_bar"])
    assert spearmanr(run.vibration_rms_mm_s, run.wear_ratio_bearing).statistic > 0.5
    assert spearmanr(run.hydraulic_bar, run.wear_ratio_hydraulic).statistic < -0.5


def test_failures_follow_wear_and_codes(plant):
    _, d = plant
    f, ev = d["truth/failures"], d["events"]
    assert (f.wear_ratio >= 1.0).all()
    assert len(ev[ev.severity == "failure"]) == len(f)


def test_orders_consistent(plant):
    _, d = plant
    wo, orders = d["work_orders"], d["orders"]
    assert (wo.end_ts >= wo.start_ts).all()
    assert set(wo.order_id) <= set(orders.order_id)
    won = d["rfqs"][d["rfqs"].won]
    assert set(won.rfq_id) <= set(orders.rfq_id.dropna())


def test_rfq_truth_rule(plant):
    _, d = plant
    r = d["rfqs"].merge(d["truth/rfq_truth"], on="rfq_id")
    assert ((r.quoted_price > r.wtp) <= ~r.won).all()  # never won above the customer's budget


def test_data_quality_checks_score_well(plant):
    _, d = plant
    rep = check_telemetry(d["raw/telemetry"], set(d["machines"].machine_id))
    sc = score(rep, d["dirty_log"], "telemetry").set_index("issue")
    for issue in ("id_variant", "duplicate", "unit_c_to_f", "unit_bar_to_psi", "missing"):
        assert sc.loc[issue, "recall"] > 0.95 and sc.loc[issue, "precision"] > 0.95, issue


def test_normalise_id():
    known = {"M3", "L12", "QC07"}
    assert normalise_id("m3", known) == "M3"
    assert normalise_id("M-03", known) == "M3"
    assert normalise_id(" L12", known) == "L12"
    assert normalise_id("QC7", known) == "QC07"
    assert normalise_id("ZZ9", known) is None


def test_port_history(tmp_path):
    d = gen_port(PortHistoryConfig(days=20, seed=2, ops_days=0), tmp_path)
    calls, upd, ais = d["vessel_calls"], d["eta_updates"], d["ais"]
    assert len(calls) > 20 and len(upd) == 5 * len(calls)
    last = ais.sort_values("ts").groupby("call_id").tail(1)
    assert (last.dist_to_port_nm == 0).all()
    u = upd.merge(calls[["call_id", "actual_arrival"]], on="call_id")
    err = (u.announced_eta - u.actual_arrival).dt.total_seconds().abs() / 3600
    assert err[u.horizon_h == 6].mean() < err[u.horizon_h == 72].mean()  # ETAs improve as arrival nears
    dec = d["truth/delay_decomposition"]
    parts = dec[["service_effect_h", "weather_h", "propagation_h", "noise_h"]].sum(axis=1)
    assert np.allclose(np.maximum(parts, -4.0), dec.total_delay_h)


def test_cli_datagen_and_check(tmp_path, capsys):
    cli_main(["datagen", "factory", "--preset", "tiny", "--days", "5", "--out", str(tmp_path / "f")])
    cli_main(["check-data", str(tmp_path / "f")])
    out = capsys.readouterr().out
    assert "datacard" not in out or "rows" in out
    assert "id_variant" in out
