"""AI Investment Second Brain — command line.

  python main.py init
  python main.py demo                                   # fictional dataset -> data/database/demo.db, runs everything
  python main.py import-master  data/raw/nse/EQUITY_L.csv [--sme] [--as-of 2026-12-01]
  python main.py import-sectors data/raw/nse/ind_nifty500list.csv
  python main.py import-prices  data/raw/prices/BhavCopy_NSE_CM_0_0_0_20261201_F_0000.csv
  python main.py import-index   data/raw/prices/NIFTY50.csv
  python main.py import-financials data/raw/financials/my_financials.csv
  python main.py import-financials data/raw/financials/TCS.xlsx --symbol TCS --basis consolidated   # Screener export
  python main.py import-doc RELIANCE data/raw/company_reports/RELIANCE/annual_report_2026-08-10.pdf --type annual_report --date 2026-08-10
  python main.py import-trends data/raw/global_trends/trends.csv
  python main.py map-trends
  python main.py analyse RELIANCE [--as-of 2025-03-31]
  python main.py analyse-all [--as-of 2025-03-31]
  python main.py ask RELIANCE "What is the company planning over the next five years?"
  python main.py ai-check                                # is your AI model connected?
  python main.py validate
  python main.py fetch [--universe nifty500|nifty50|watchlist|all|main|sme] [--symbols TCS,INFY] [--years 5] [--days 400] [--reports 2]
                                                        # the only online step: downloads masters, sectors, prices, XBRL results
  python main.py import-xbrl data/raw/xbrl               # financial results from NSE XBRL files (folder or one file)
  python main.py refresh                                # import everything new in data/raw, then re-analyse
  python main.py status | backup | template
  streamlit run dashboard/app.py
Add --db data/database/demo.db to any command to work on another database.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from src.common.core import ROOT, AlreadyImported, connect, path, q


def _print(obj):
    if isinstance(obj, pd.DataFrame):
        print(obj.to_string(index=False) if not obj.empty else "(no rows)")
    else:
        print(json.dumps(obj, indent=2, default=str))


def cmd_init(a, conn):
    print(f"Database ready: {a.db or path('db')}")
    trends = path("raw") / "global_trends"
    trends.mkdir(parents=True, exist_ok=True)
    starter = sorted((Path(__file__).parent / "templates").glob("starter_trends_*.csv"))
    if starter and not any(trends.glob("*.csv")):
        shutil.copy(starter[-1], trends / starter[-1].name)
        print(f"Starter trends copied to {trends / starter[-1].name} (12 sourced India trends; review and extend them)")
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table') ORDER BY name")]
    print(f"{len(tables)} tables: {', '.join(t for t in tables if not t.startswith('document_chunks_'))}")


def cmd_status(a, conn):
    rows = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
            ("companies", "securities", "security_events", "prices_daily", "index_prices", "financial_results", "restatements",
             "company_documents", "management_plans", "global_trends", "trend_company_mapping", "forecasts", "valuations",
             "investment_scores", "research_reports", "data_sources")}
    _print(rows)
    ev = q(conn, "SELECT event_date, event_type, isin, old_value, new_value FROM security_events ORDER BY id DESC LIMIT 15")
    if not ev.empty:
        print("\nRecent security events:")
        _print(ev)


def cmd_backup(a, conn):
    stem = Path(a.db).stem if getattr(a, "db", None) else Path(path("db")).stem
    dest = path("backups") / f"{stem}_{datetime.now():%Y%m%d_%H%M%S}.db"
    with sqlite3.connect(dest) as b:
        conn.backup(b)
    print(f"Backup written: {dest}")


def cmd_template(a, conn):
    from src.data_engine.financials import write_template
    out = write_template(ROOT / "templates" / "financials_template.csv")
    print(f"Financials template: {out}")


def cmd_demo(a, _conn):
    from src.data_engine.financials import import_financials
    from src.data_engine.master import import_master, import_sector_map
    from src.data_engine.prices import import_bhavcopy, import_index_prices
    from src.demo import build
    from src.document_engine.documents import import_pdf
    from src.intelligence_engine.analysis import analyse_all
    from src.intelligence_engine.validation import forecast_accuracy, score_backtest
    from src.trend_engine.trends import import_trends, map_trends

    db = Path(a.db) if a.db else path("db").parent / "demo.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    conn = connect(db)
    raw = build()
    print("1/6 masters + sectors");
    _print(import_master(conn, raw / "nse/EQUITY_L_2025-01-01.csv", "MAIN", as_of="2025-01-01"))
    _print(import_master(conn, raw / "nse/EQUITY_L_2026-11-28.csv", "MAIN", as_of="2026-11-28"))
    import_master(conn, raw / "nse/SME_EQUITY_L_2026-11-28.csv", "SME", as_of="2026-11-28")
    import_sector_map(conn, raw / "nse/ind_demo_sector_list.csv")
    print("2/6 financials (incl. a restatement)")
    for f in ("demo_financials_annual.csv", "demo_financials_quarterly.csv", "zz_demo_restatement.csv"):
        r = import_financials(conn, raw / "financials" / f)
        print(f"  {f}: inserted {r['inserted']}, restated {r['restated']}, missing values {r['missing_values']}, warnings {r['warnings']}")
    print("3/6 prices")
    _print(import_bhavcopy(conn, raw / "prices/BhavCopy_NSE_CM_demo_2022_2026.csv"))
    import_index_prices(conn, raw / "prices/NIFTY50_demo.csv")
    print("4/6 documents + trends")
    for d in sorted((raw / "company_reports").glob("*/*.pdf")):
        from src.data_engine.refresh import DOC_RE
        m = DOC_RE.match(d.stem)
        r = import_pdf(conn, d, d.parent.name, m.group(1), m.group(2), (m.group(3) or "").replace("_", " "))
        print(f"  {d.parent.name}/{d.name}: {r['pages']} pages, {r['commitments']} commitments/risks extracted")
    import_trends(conn, raw / "global_trends/demo_trends.csv")
    _print(map_trends(conn))
    print("5/6 point-in-time research runs (for the backtest) + today's run")
    for as_of in ("2023-06-30", "2023-12-29", "2024-06-28", "2024-12-31", "2025-06-30"):
        analyse_all(conn, as_of)
    res = analyse_all(conn)
    _print(res)
    print("6/6 validation")
    _, fsum = forecast_accuracy(conn)
    _print(fsum)
    _, bsum = score_backtest(conn, 126)
    _print(bsum)
    print(f"\nDemo database: {db}\nReports: {path('reports')}\nDashboard: streamlit run dashboard/app.py  (choose the demo database)")


def main(argv=None):
    p = argparse.ArgumentParser(prog="main.py", description="AI Investment Second Brain")
    p.add_argument("--db", help="database file (default from config/settings.yaml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("init", "status", "backup", "template", "demo", "map-trends", "validate", "refresh"):
        sub.add_parser(name)
    s = sub.add_parser("import-master"); s.add_argument("file"); s.add_argument("--sme", action="store_true"); s.add_argument("--as-of"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("import-sectors"); s.add_argument("file"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("import-prices"); s.add_argument("files", nargs="+"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("import-index"); s.add_argument("file"); s.add_argument("--name"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("import-financials"); s.add_argument("file"); s.add_argument("--symbol"); s.add_argument("--basis", choices=["consolidated", "standalone"]); s.add_argument("--force", action="store_true")
    s = sub.add_parser("import-doc"); s.add_argument("symbol"); s.add_argument("file"); s.add_argument("--type", default="annual_report"); s.add_argument("--date"); s.add_argument("--title"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("import-trends"); s.add_argument("file"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("fetch"); s.add_argument("--universe", default="nifty500", choices=["nifty500", "nifty50", "watchlist", "all", "main", "sme"])
    s.add_argument("--symbols"); s.add_argument("--years", type=int, default=5); s.add_argument("--quarters", type=int, default=8)
    s.add_argument("--days", type=int, default=400); s.add_argument("--only", choices=["masters", "sectors", "prices", "industry", "results", "reports"])
    s.add_argument("--reports", type=int, default=0, help="also download the last N annual reports per company (PDF)")
    s.add_argument("--no-refresh", action="store_true")
    s = sub.add_parser("import-xbrl"); s.add_argument("path"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("analyse"); s.add_argument("symbol"); s.add_argument("--as-of")
    s = sub.add_parser("analyse-all"); s.add_argument("--as-of")
    s = sub.add_parser("ask"); s.add_argument("symbol"); s.add_argument("question"); s.add_argument("--no-llm", action="store_true")
    sub.add_parser("ai-check", help="check that your AI model (Ollama or an OpenAI-compatible server/API) is connected")
    a = p.parse_args(argv)

    if a.cmd == "demo":
        return cmd_demo(a, None)
    conn = connect(a.db)
    try:
        if a.cmd == "init":
            cmd_init(a, conn)
        elif a.cmd == "status":
            cmd_status(a, conn)
        elif a.cmd == "backup":
            cmd_backup(a, conn)
        elif a.cmd == "template":
            cmd_template(a, conn)
        elif a.cmd == "import-master":
            from src.data_engine.master import import_master
            _print(import_master(conn, a.file, "SME" if a.sme else "MAIN", as_of=a.as_of, force=a.force))
        elif a.cmd == "import-sectors":
            from src.data_engine.master import import_sector_map
            _print(import_sector_map(conn, a.file, force=a.force))
        elif a.cmd == "import-prices":
            from src.data_engine.prices import import_bhavcopy
            for f in a.files:
                try:
                    print(f, import_bhavcopy(conn, f, force=a.force))
                except AlreadyImported as e:
                    print(e)
        elif a.cmd == "import-index":
            from src.data_engine.prices import import_index_prices
            _print(import_index_prices(conn, a.file, a.name, force=a.force))
        elif a.cmd == "import-financials":
            from src.data_engine.financials import import_financials
            _print(import_financials(conn, a.file, symbol=a.symbol, basis=a.basis, force=a.force))
        elif a.cmd == "import-doc":
            from src.document_engine.documents import import_pdf
            _print(import_pdf(conn, a.file, a.symbol, a.type, a.date, a.title, force=a.force))
        elif a.cmd == "import-trends":
            from src.trend_engine.trends import import_trends
            _print(import_trends(conn, a.file, force=a.force))
        elif a.cmd == "map-trends":
            from src.trend_engine.trends import map_trends
            _print(map_trends(conn))
        elif a.cmd == "analyse":
            from src.intelligence_engine.analysis import analyse, to_markdown
            print(to_markdown(analyse(conn, a.symbol, a.as_of)))
        elif a.cmd == "analyse-all":
            from src.intelligence_engine.analysis import analyse_all
            _print(analyse_all(conn, a.as_of))
        elif a.cmd == "ai-check":
            from src.intelligence_engine.assistant import llm_check
            ok, msg = llm_check()
            print(("OK  " if ok else "NOT CONNECTED  ") + msg)
            if not ok:
                print("Set up your own model: README › Set up your AI assistant (config/settings.yaml → llm). Until then"
                      " `ask` and the dashboard assistant answer in extractive mode.")
        elif a.cmd == "ask":
            from src.intelligence_engine.assistant import ask
            r = ask(conn, a.symbol, a.question, use_llm=not a.no_llm)
            print(r["answer"])
            print(f"\n[mode: {r['mode']}; sources: " + ", ".join(f"{s['id']}={s['document']} p.{s['page']}" for s in r["sources"]) + "]")
        elif a.cmd == "validate":
            from src.intelligence_engine.validation import CAVEATS, completeness, forecast_accuracy, score_backtest
            _, fs = forecast_accuracy(conn)
            print("Forecast accuracy (base case vs actuals):"); _print(fs)
            for h in (126, 252):
                _, bs = score_backtest(conn, h)
                print(f"\nScore backtest, {h} trading days forward, net of costs:"); _print(bs)
            c = completeness(conn)
            print(f"\nData completeness: {len(c)} active companies, {int((c['annual_periods'] >= 3).sum())} with >=3 annual periods,"
                  f" {int((c['documents'] > 0).sum())} with documents")
            print("\nCaveats:\n- " + "\n- ".join(CAVEATS))
        elif a.cmd == "fetch":
            from src.data_engine.nse_fetch import fetch
            from src.data_engine.refresh import refresh
            rep = fetch(conn, a.universe, a.symbols.split(",") if a.symbols else None, a.years, a.quarters, a.days, a.only, a.reports)
            print("\n".join(rep))
            if not a.no_refresh:
                print("\nImporting and analysing (offline)…")
                print("\n".join(refresh(conn)))
        elif a.cmd == "import-xbrl":
            from pathlib import Path as _P
            from src.data_engine.xbrl import import_folder, import_xbrl
            pth = _P(a.path)
            _print(import_folder(conn, pth) if pth.is_dir() else import_xbrl(conn, pth, force=a.force))
            conn.commit()
        elif a.cmd == "refresh":
            from src.data_engine.refresh import refresh
            print("\n".join(refresh(conn)))
    except (KeyError, ValueError, AlreadyImported) as e:
        print(f"Error: {e}")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
