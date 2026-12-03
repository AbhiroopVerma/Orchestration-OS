"""Baselines that use the synthetic plant history *and check themselves against hidden ground truth*.

1. Health signal: how well does each sensor track the hidden wear of each mode? (Spearman)
2. Failure-mode classification: telemetry in the 6 h before each failure code -> predicted mode,
   scored against ground_truth/failures.csv (the true mode is never in the observable logs).
3. RFQ win model: logistic regression on (price/cost, lead time) per quote, evaluated on held-out RFQs
   and compared with the hidden decision rule.

These are deliberately simple; they are the starting point for the ML research track.

    PYTHONPATH=src python -m oos.cli datagen factory --preset small --out data/factory
    PYTHONPATH=src python experiments/factory_truth_recovery.py data/factory
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

SENSORS = ["vibration_rms_mm_s", "temperature_c", "spindle_current_a", "hydraulic_bar"]
MODES = ["bearing", "spindle", "hydraulic"]


def main(root: str = "data/factory") -> None:
    r = Path(root)
    tel = pd.read_csv(r / "clean" / "telemetry.csv.gz", parse_dates=["ts"])
    health = pd.read_csv(r / "ground_truth" / "health.csv.gz", parse_dates=["ts"])
    fails = pd.read_csv(r / "ground_truth" / "failures.csv", parse_dates=["ts"])
    rfqs = pd.read_csv(r / "clean" / "rfqs.csv", parse_dates=["ts"])
    params = json.loads((r / "ground_truth" / "params.json").read_text())

    # 1) sensor vs hidden wear (running rows only, so load does not dominate)
    df = tel.merge(health, on=["ts", "machine_id"])
    run = df[df["status"] == "run"].dropna(subset=SENSORS)
    print("1) Spearman(sensor, hidden wear ratio) on running rows")
    tab = pd.DataFrame({m: [spearmanr(run[s], run[f"wear_ratio_{m}"]).statistic for s in SENSORS] for m in MODES},
                       index=SENSORS)
    print(tab.round(2).to_string(), "\n")

    # 2) failure-mode classification from pre-failure telemetry windows
    feats, labels = [], []
    for _, f in fails.iterrows():
        w = tel[(tel.machine_id == f.machine_id) & (tel.ts > f.ts - pd.Timedelta(hours=6)) & (tel.ts <= f.ts)
                & (tel.status == "run")]
        if len(w) < 3:
            continue
        feats.append([w[s].mean() for s in SENSORS] + [w[s].max() for s in SENSORS])
        labels.append(f["mode"])
    print(f"2) failure-mode classification: {len(labels)} failures, modes {pd.Series(labels).value_counts().to_dict()}")
    if len(set(labels)) >= 2 and len(labels) >= 8:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.model_selection import cross_val_score

        X, y = np.nan_to_num(np.array(feats)), np.array(labels)
        k = min(5, pd.Series(y).value_counts().min())
        if k >= 2:
            acc = cross_val_score(RandomForestClassifier(200, random_state=0), X, y, cv=k).mean()
            print(f"   random forest {k}-fold accuracy {acc:.2f} (majority baseline "
                  f"{pd.Series(y).value_counts(normalize=True).iloc[0]:.2f})\n")
        else:
            print("   too few failures of the rarer mode for cross-validation; use a longer preset\n")
    else:
        print("   need >= 2 modes and >= 8 failures: generate the 'medium' preset\n")

    # 3) RFQ win model
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score

    rfqs["ratio"] = rfqs["quoted_price"] / rfqs["est_cost"]
    X = np.c_[rfqs["ratio"], rfqs["quoted_lead_h"] / 100.0]
    y = rfqs["won"].astype(int).to_numpy()
    n = len(y)
    cut = int(n * 0.7)
    m = LogisticRegression().fit(X[:cut], y[:cut])
    auc = roc_auc_score(y[cut:], m.predict_proba(X[cut:])[:, 1]) if len(set(y[cut:])) > 1 else float("nan")
    print(f"3) win model on {n} RFQs (win rate {y.mean():.2f}): held-out AUC {auc:.2f}")
    print(f"   coef price/cost {m.coef_[0][0]:+.2f}, coef lead/100h {m.coef_[0][1]:+.2f}")
    lam = params["customer_lead_sensitivity_per_100h"]
    print(f"   truth: customer lead sensitivity ranges {min(lam.values()):.2f}-{max(lam.values()):.2f} per 100 h; "
          f"rule: {params['win_rule']}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/factory")
