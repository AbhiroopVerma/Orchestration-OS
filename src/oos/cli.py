"""Command line: demos, quoting, data generation and data checks.

    oos demo port      [--seeds 20] [--profile balanced] [--html runs/port.html]
    oos demo factory   [--seeds 30] [--html runs/factory.html]
    oos quote          [--product gear --qty 80]
    oos datagen factory --preset small --out data/factory [--seed 0]
    oos datagen port   --days 90 --ops-days 1 --out data/port
    oos check-data     data/factory
    oos dashboard      --out docs  [--single runs/dashboard.html]  # static site for GitHub Pages
"""

from __future__ import annotations

import argparse
import html
import os
import sys
import time


def _print_table(rows: list[dict], cols: list[str]) -> None:
    widths = {c: max(len(c), *(len(_fmt(r[c])) for r in rows)) for c in cols}
    print("  ".join(c.ljust(widths[c]) for c in cols))
    for r in rows:
        print("  ".join(_fmt(r[c]).ljust(widths[c]) for c in cols))


def _fmt(x) -> str:
    if isinstance(x, float):
        return f"{x:,.2f}"
    return str(x)


def _best_quote(menu):
    from .domains.factory.quote import dominated

    dom = dominated(menu)
    live = [q for i, q in enumerate(menu) if i not in dom] or menu
    return min(live, key=lambda q: (q.lead_time_h, q.price))


def demo_port(a) -> None:
    from .domains.port import PROFILES, PortDomain, deck_events, deck_scenario, rule_plan
    from .kernel import AuditLog, Orchestrator

    st0 = deck_scenario()
    inc = rule_plan(st0, None, pid="incumbent")
    inc.source = "incumbent"
    dom = PortDomain(twin_rounds=0 if a.fast else 5, workers=a.workers, sa_iters=1500 if a.fast else 4000)
    audit = AuditLog(a.audit) if a.audit else AuditLog()
    orch = Orchestrator(dom, PROFILES, n_seeds=a.seeds, workers=a.workers, solver=a.solver, time_limit=a.time_limit,
                        audit=audit)
    print(f"PortSync demo: {st0.name}, {len(st0.vessels)} vessels, event: {deck_events().note}")
    t = time.perf_counter()
    st, rec = orch.step(st0, inc, deck_events(), profile=a.profile)
    print(f"done in {time.perf_counter() - t:.1f}s (calibrated AGV cycle factor {dom.last_calibration:.2f})\n")
    cols = ["plan", "source", "score", "pareto", "errors", "p_better", "tardiness_wmin", "wait_min", "qc_idle_h",
            "agv_empty_km", "qc_failure_risk", "charge_peak_kw", "changes"]
    _print_table(rec.table(), cols)
    print("\n" + rec.explanation.text)
    if a.html:
        from .report import render, to_file
        os.makedirs(os.path.dirname(a.html) or ".", exist_ok=True)
        to_file(a.html, render(rec, "port", "PortSync: 11:40 disruption recovery", st.clock, kpi_cols=cols[6:]))
        print(f"\nreport: {a.html}")


def demo_factory(a) -> None:
    from .domains.factory import (
        PROFILES,
        FactoryDomain,
        dispatch_plan,
        first_build_events,
        first_build_scenario,
        menu_table,
        quote_menu,
        sample_rfq,
    )
    from .kernel import AuditLog, Orchestrator

    st0 = first_build_scenario()
    inc = dispatch_plan(st0, None, "fifo", pid="incumbent")
    inc.source = "incumbent"
    dom = FactoryDomain(workers=a.workers)
    audit = AuditLog(a.audit) if a.audit else AuditLog()
    orch = Orchestrator(dom, PROFILES, n_seeds=a.seeds, workers=a.workers, solver=a.solver, time_limit=a.time_limit,
                        audit=audit)
    print(f"FactoryOS demo: {st0.name}, {len(st0.jobs)} open orders, event: {first_build_events().note}")
    t = time.perf_counter()
    st, rec = orch.step(st0, inc, first_build_events(), profile=a.profile)
    print(f"done in {time.perf_counter() - t:.1f}s\n")
    cols = ["plan", "source", "score", "pareto", "errors", "p_better", "tard_cost", "late_jobs", "failures",
            "unplanned_down_h", "pm_down_h", "total_cost", "changes"]
    _print_table(rec.table(), cols)
    print("\n" + rec.explanation.text)
    print("\nQuotePulse: new RFQ against the recommended plan")
    menu = quote_menu(dom, st, rec.recommended, sample_rfq(), n_seeds=20, workers=a.workers, expedite_fracs=(0.6, 0.35))
    print(menu_table(menu))
    best = _best_quote(menu)
    print("\n" + best.text)
    if a.html:
        from .report import render, to_file
        os.makedirs(os.path.dirname(a.html) or ".", exist_ok=True)
        qsec = ("QuotePulse menu for RFQ1", f"<pre>{html.escape(menu_table(menu))}\n\n{html.escape(best.text)}</pre>")
        to_file(a.html, render(rec, "factory", "FactoryOS: M3 health risk + rush order", st.clock, [qsec],
                               kpi_cols=cols[6:]))
        print(f"\nreport: {a.html}")


def quote_cmd(a) -> None:
    from .domains.factory import (
        FactoryDomain,
        dispatch_plan,
        make_factory,
        menu_table,
        quote_menu,
        sample_rfq,
    )

    st = make_factory(a.seed)
    dom = FactoryDomain(workers=a.workers)
    plan = dispatch_plan(st, None, "edd")
    menu = quote_menu(dom, st, plan, sample_rfq(qty=a.qty, product=a.product), n_seeds=a.seeds, workers=a.workers)
    print(menu_table(menu))
    print("\n" + _best_quote(menu).text)


def datagen(a) -> None:
    t = time.perf_counter()
    if a.which == "factory":
        from .datagen.factory_history import PRESETS, FactoryHistoryConfig, generate

        kw = dict(PRESETS[a.preset])
        if a.days:
            kw["days"] = a.days
        generate(FactoryHistoryConfig(**kw, seed=a.seed), a.out)
    else:
        from .datagen.port_history import PortHistoryConfig, generate

        generate(PortHistoryConfig(days=a.days or 90, ops_days=a.ops_days, seed=a.seed), a.out)
    print(f"wrote {a.out} in {time.perf_counter() - t:.1f}s")
    with open(os.path.join(a.out, "datacard.json")) as f:
        print(f.read())


def check_data(a) -> None:
    import pandas as pd

    from .kernel.dataquality import check_telemetry, score

    raw = pd.read_csv(os.path.join(a.root, "raw", "telemetry.csv.gz"), parse_dates=["ts"])
    known = set(pd.read_csv(os.path.join(a.root, "clean", "machines.csv"))["machine_id"])
    rep = check_telemetry(raw, known)
    print("flags:", rep.summary())
    log_path = os.path.join(a.root, "ground_truth", "dirty_log.csv")
    if os.path.exists(log_path):
        print(score(rep, pd.read_csv(log_path), "telemetry").round(3).to_string(index=False))


def dashboard(a) -> None:
    from .dashboard.build import build_payload, write_single, write_site

    dash, rep = build_payload(seeds_port=a.seeds_port, seeds_factory=a.seeds_factory, workers=a.workers,
                              twin_rounds=0 if a.fast else 5)
    if a.out:
        print("site:", write_site(a.out, dash, rep))
    if a.single:
        print("single file:", write_single(a.single, dash, rep))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="oos", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo")
    d.add_argument("domain", choices=["port", "factory"])
    d.add_argument("--seeds", type=int, default=None)
    d.add_argument("--profile", default="balanced")
    d.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
    d.add_argument("--solver", default="auto", choices=["auto", "sa", "cpsat"])
    d.add_argument("--time-limit", type=float, default=8.0)
    d.add_argument("--fast", action="store_true", help="skip twin search, fewer annealing iterations")
    d.add_argument("--html", default=None, help="write a self-contained HTML report")
    d.add_argument("--audit", default=None, help="SQLite audit log path")
    q = sub.add_parser("quote")
    q.add_argument("--product", default="gear")
    q.add_argument("--qty", type=int, default=80)
    q.add_argument("--seed", type=int, default=0)
    q.add_argument("--seeds", type=int, default=20)
    q.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
    g = sub.add_parser("datagen")
    g.add_argument("which", choices=["factory", "port"])
    g.add_argument("--preset", default="small", choices=["tiny", "small", "medium", "large"])
    g.add_argument("--days", type=int, default=None)
    g.add_argument("--ops-days", type=int, default=0)
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--out", required=True)
    c = sub.add_parser("check-data")
    c.add_argument("root")
    b = sub.add_parser("dashboard", help="build the static dashboard (GitHub Pages) from fresh runs")
    b.add_argument("--out", default=None, help="site folder, e.g. docs")
    b.add_argument("--single", default=None, help="also write one self-contained HTML file")
    b.add_argument("--seeds-port", type=int, default=20)
    b.add_argument("--seeds-factory", type=int, default=30)
    b.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
    b.add_argument("--fast", action="store_true", help="skip twin-guided search (quicker, less optimal)")
    a = ap.parse_args(argv)
    if a.cmd == "demo":
        a.seeds = a.seeds or (20 if a.domain == "port" else 30)
        (demo_port if a.domain == "port" else demo_factory)(a)
    elif a.cmd == "quote":
        quote_cmd(a)
    elif a.cmd == "datagen":
        datagen(a)
    elif a.cmd == "check-data":
        check_data(a)
    elif a.cmd == "dashboard":
        if not (a.out or a.single):
            a.single = "runs/dashboard.html"
        dashboard(a)


if __name__ == "__main__":
    sys.exit(main())
