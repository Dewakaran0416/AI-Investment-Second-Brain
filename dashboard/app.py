"""AI Investment Second Brain — local dashboard.   streamlit run dashboard/app.py"""
import json
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.common.core import connect, path, q  # noqa: E402

st.set_page_config(page_title="Investment Second Brain", layout="wide")

MODULES = ["Overview", "Company explorer", "Financial analysis", "Management plans", "Global trends", "Forecasts",
           "Valuation", "Opportunity radar", "Risk alerts", "Portfolio monitor", "AI research assistant", "Research accuracy"]

dbs = sorted(path("db").parent.glob("*.db"))
if not dbs:
    st.info("No database yet. Run `python main.py init` (or `python main.py demo` for the fictional demo).")
    st.stop()
default_db = next((i for i, d in enumerate(dbs) if d.name == Path(path("db")).name), 0)
db = st.sidebar.selectbox("Database", dbs, index=default_db, format_func=lambda p: p.name)
page = st.sidebar.radio("Module", MODULES)
conn = connect(db)
if db.name == "demo.db":
    st.sidebar.warning("Demo database — every company and number is fictional.")


def latest_scores() -> pd.DataFrame:
    return q(conn, """SELECT c.company_id, c.current_symbol AS symbol, c.name, c.industry, s.as_of, s.classification, s.labels,
                      s.total, s.evidence_coverage, s.financial_health, s.growth, s.trends, s.management, s.valuation, s.risk, s.price_at_score
                      FROM investment_scores s JOIN companies c ON c.company_id=s.company_id
                      WHERE s.id IN (SELECT MAX(id) FROM investment_scores WHERE as_of=(SELECT MAX(as_of) FROM investment_scores) GROUP BY company_id)
                      ORDER BY s.total DESC""")


def report_for(company_id: int) -> dict | None:
    r = conn.execute("SELECT report_json FROM research_reports WHERE company_id=? ORDER BY as_of DESC, id DESC LIMIT 1", (company_id,)).fetchone()
    return json.loads(r["report_json"]) if r else None


def pick_company(key: str) -> tuple[int, str] | None:
    comps = q(conn, "SELECT company_id, current_symbol, name FROM companies WHERE status='active' ORDER BY current_symbol")
    if comps.empty:
        st.info("Import the NSE master first: put EQUITY_L.csv in data\\raw\\nse and run `python main.py refresh`.")
        return None
    analysed = set(q(conn, "SELECT DISTINCT company_id FROM research_reports")["company_id"])
    only = st.checkbox(f"Only companies with a research report ({len(analysed)})", value=bool(analysed), key=f"{key}_only")
    if only and analysed:
        comps = comps[comps["company_id"].isin(analysed)]
    comps["label"] = comps.apply(lambda r: f"{r.current_symbol} — {r['name']}" + ("" if r.company_id in analysed else "  (no research yet)"), axis=1)
    choice = st.selectbox("Company", comps["label"], key=key)
    row = comps[comps["label"] == choice].iloc[0]
    return int(row.company_id), row.current_symbol


def fmt_pct(x):
    return "—" if x is None or pd.isna(x) else f"{x:.1%}"


def company_status(cid: int, sym: str) -> None:
    """What we know about a company that has no research report yet, and the one command that fixes it."""
    from src.data_engine.prices import price_series
    n_fin = conn.execute("SELECT COUNT(DISTINCT period_end) FROM financial_results WHERE company_id=? AND period_type='annual' AND is_current=1", (cid,)).fetchone()[0]
    n_q = conn.execute("SELECT COUNT(DISTINCT period_end) FROM financial_results WHERE company_id=? AND period_type='quarterly' AND is_current=1", (cid,)).fetchone()[0]
    n_doc = conn.execute("SELECT COUNT(*) FROM company_documents WHERE company_id=?", (cid,)).fetchone()[0]
    ps = price_series(conn, cid)
    c = st.columns(4)
    c[0].metric("Annual periods", n_fin)
    c[1].metric("Quarters", n_q)
    c[2].metric("Price days", len(ps))
    c[3].metric("Documents", n_doc)
    if len(ps) > 1:
        st.line_chart(ps.rename("Close (₹)"))
    elif len(ps) == 1:
        st.caption(f"Last close ₹{ps.iloc[-1]:,.2f} on {ps.index[-1].date()} — more price history comes with `python main.py fetch --only prices`.")
    if n_fin == 0:
        st.warning(f"No annual financial statements for {sym} yet. Run `python main.py fetch --symbols {sym}` (downloads its results"
                   " from NSE, then imports and analyses them).")
    else:
        st.info(f"Financials are loaded but no research run yet: `python main.py analyse {sym}`")


def need_report(cid, sym):
    r = report_for(cid)
    if not r:
        company_status(cid, sym)
    return r


HELP = {
    "Overview": "Market snapshot from the latest bhavcopy (advances/declines, biggest movers, industry moves), then how much "
                "of the universe has research. Classifications come from the investment score; 'Insufficient evidence' means "
                "under 60% of the score had data or fewer than 3 annual periods — fetch more results, not a bearish signal.",
    "Company explorer": "Every listed company (main board + SME). Filter by sector, classification or name. A company without "
                        "a report still shows prices; run `python main.py fetch --symbols SYMBOL` to add its results.",
    "Financial analysis": "Reported actuals only (consolidated preferred), in ₹ crore. Quality flags compare profit with cash "
                          "flow, debt and margins over time. Banks/NBFCs skip leverage and EBITDA tests.",
    "Management plans": "Sentences from annual reports that promise something (capex, capacity, guidance), with page numbers. "
                        "Status moves from Pending to Completed when a later document reports it, or Met/Missed guidance when "
                        "reported revenue is checked. Needs PDFs: `fetch --reports 2` or drop them in data\\raw\\company_reports.",
    "Global trends": "Sourced trends (each row links to its source) mapped to companies. 'sector' = industry match only "
                     "(weak, 0.35); 'documents' = the company's own reports mention it (stronger). Financial impact is "
                     "deliberately not estimated.",
    "Forecasts": "Bear / base / bull scenarios built from history, management guidance and defaults — every assumption shows "
                 "its basis. Forecasts are estimates, never mixed with actuals.",
    "Valuation": "DCF (FCFF, WACC × terminal-growth grid), peer multiples and, for financials, justified P/B. Margin of safety = "
                 "value ÷ price − 1. A terminal value above 75% of the DCF is flagged: the answer then depends on far-future guesses.",
    "Opportunity radar": "Companies ranked by total score with the factor breakdown. Use it as a shortlist for reading, not a buy list.",
    "Risk alerts": "Red flags from data: cash flow below profit, rising debt, missed guidance, falling margins, large price drops.",
    "Portfolio monitor": "Your watchlist / holdings with the latest price, score and alerts. Add symbols here; they are also a "
                         "fetch universe (`fetch --universe watchlist`).",
    "AI research assistant": "Ask questions about one company. Answers cite database facts [F] and document pages [S1…]. "
                             "Uncited or invented citations are flagged. You connect your own model (README › Set up your AI assistant); without one it shows the matching facts and passages instead.",
    "Research accuracy": "Back-tests: forecast error vs later actuals and score buckets vs NIFTY 50 returns. Meaningful only "
                         "after several months of point-in-time runs.",
}

# ====================================================================================== pages
st.title(page)
with st.expander("How to read this page"):
    st.markdown(HELP.get(page, ""))

if page == "Overview":
    counts = {k: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for k, t in
              [("Companies", "companies"), ("Price rows", "prices_daily"), ("Financial facts", "financial_results"),
               ("Documents", "company_documents"), ("Commitments", "management_plans"), ("Research runs", "research_reports")]}
    cols = st.columns(len(counts))
    for c, (k, v) in zip(cols, counts.items()):
        c.metric(k, f"{v:,}")
    cov = q(conn, """SELECT
        (SELECT COUNT(DISTINCT company_id) FROM financial_results WHERE period_type='annual') AS with_fin,
        (SELECT COUNT(DISTINCT company_id) FROM research_reports) AS with_report,
        (SELECT COUNT(*) FROM companies WHERE status='active') AS active""").iloc[0]
    st.progress(min(1.0, (cov["with_fin"] or 0) / max(1, cov["active"])),
                text=f"Research coverage: {cov['with_fin']:,} of {cov['active']:,} companies have financial statements; "
                     f"{cov['with_report']:,} have a research report")
    if cov["with_fin"] == 0:
        st.info("Only the company list and prices are loaded, so the research modules are empty. Run "
                "`python main.py fetch` (NIFTY 500 by default) to download financial results, then reopen this page.")
    # previous close from the file; if the file had none, the stock's close on the previous trading day in the database
    snap = q(conn, """WITH d AS (SELECT MAX(trade_date) AS d1, (SELECT MAX(trade_date) FROM prices_daily
                                 WHERE trade_date < (SELECT MAX(trade_date) FROM prices_daily)) AS d0 FROM prices_daily)
                      SELECT c.current_symbol AS symbol, c.name, c.industry, p.trade_date, p.close,
                             COALESCE(p.prev_close, (SELECT p0.close FROM prices_daily p0 WHERE p0.isin=p.isin AND p0.trade_date=d.d0)) AS prev_close,
                             p.volume, p.turnover
                      FROM prices_daily p CROSS JOIN d JOIN securities s ON s.isin=p.isin JOIN companies c ON c.company_id=s.company_id
                      WHERE p.trade_date=d.d1""")
    if not snap.empty:
        for col in ("close", "prev_close", "volume", "turnover"):
            snap[col] = pd.to_numeric(snap[col], errors="coerce")
        snap["change_pct"] = (snap["close"] / snap["prev_close"] - 1) * 100  # NaN when the file had no previous close
        d = snap["trade_date"].iloc[0]
        st.subheader(f"Market on {d}")
        adv, dec = int((snap["change_pct"] > 0).sum()), int((snap["change_pct"] < 0).sum())
        m = st.columns(4)
        m[0].metric("Stocks traded", f"{len(snap):,}")
        m[1].metric("Advances", f"{adv:,}")
        m[2].metric("Declines", f"{dec:,}")
        med = snap["change_pct"].median()
        m[3].metric("Median move", "—" if pd.isna(med) else f"{med:+.2f}%")
        liquid = snap[snap["turnover"].fillna(0) >= snap["turnover"].fillna(0).quantile(0.5)].dropna(subset=["change_pct"])
        g1, g2 = st.columns(2)
        show = ["symbol", "name", "close", "change_pct"]
        g1.caption("Top gainers (more liquid half of stocks)")
        g1.dataframe(liquid[liquid["change_pct"] > 0].nlargest(10, "change_pct")[show].round(2), width="stretch", hide_index=True)
        g2.caption("Top losers (more liquid half of stocks)")
        g2.dataframe(liquid[liquid["change_pct"] < 0].nsmallest(10, "change_pct")[show].round(2), width="stretch", hide_index=True)
        if snap["industry"].notna().any() and snap["change_pct"].notna().any():
            st.caption("Average move by industry")
            st.bar_chart(snap.dropna(subset=["industry"]).groupby("industry")["change_pct"].mean().sort_values())
    sc = latest_scores()
    if not sc.empty:
        st.subheader(f"Latest classifications (as of {sc['as_of'].iloc[0]})")
        st.bar_chart(sc["classification"].value_counts())
        st.dataframe(sc[["symbol", "name", "classification", "total", "evidence_coverage"]], width="stretch", hide_index=True)
    src = q(conn, "SELECT source_type, source_label, reporting_date, imported_at, rows_read, rows_loaded, notes FROM data_sources ORDER BY source_id DESC LIMIT 20")
    st.subheader("Latest imports (provenance)")
    st.dataframe(src, width="stretch", hide_index=True)

elif page == "Company explorer":
    seg = st.multiselect("Segment", ["MAIN", "SME"], default=["MAIN", "SME"])
    status = st.multiselect("Status", ["active", "inactive"], default=["active"])
    text = st.text_input("Search symbol / name / industry")
    df = q(conn, """SELECT c.company_id, c.current_symbol AS symbol, c.name, c.current_isin AS isin, c.segment, c.industry, c.status,
        (SELECT p.close FROM prices_daily p JOIN securities s ON s.isin=p.isin WHERE s.company_id=c.company_id ORDER BY p.trade_date DESC LIMIT 1) AS last_close,
        (SELECT COUNT(DISTINCT period_end) FROM financial_results f WHERE f.company_id=c.company_id AND f.period_type='annual' AND f.is_current=1) AS annual_periods,
        (SELECT classification FROM investment_scores x WHERE x.company_id=c.company_id ORDER BY x.as_of DESC, x.id DESC LIMIT 1) AS classification
        FROM companies c""")
    df = df[df["segment"].isin(seg) & df["status"].isin(status)]
    if text:
        m = df.apply(lambda r: text.lower() in " ".join(str(v) for v in r.values).lower(), axis=1)
        df = df[m]
    st.caption(f"{len(df)} companies")
    st.dataframe(df, width="stretch", hide_index=True)
    st.subheader("Security events (identity changes)")
    st.dataframe(q(conn, "SELECT event_date, event_type, isin, old_value, new_value FROM security_events ORDER BY id DESC"), width="stretch", hide_index=True)
    st.subheader("Excluded instruments")
    st.dataframe(q(conn, "SELECT symbol, name, series, isin, exclusion_reason FROM securities WHERE is_equity=0"), width="stretch", hide_index=True)

elif page == "Financial analysis":
    sel = pick_company("fa")
    if sel and (r := need_report(*sel)):
        fin = r["financials"]
        st.caption(f"{fin['basis']} · {fin['annual_periods']} annual periods · amounts in ₹ crore · restatements recorded: {fin['restatements']}")
        q_ = fin["quality"]
        c = st.columns(4)
        c[0].metric("Quality score", "—" if q_["score"] is None else f"{q_['score']:.0f}/100", f"coverage {q_['coverage']:.0%}", delta_color="off")
        c[1].metric("Revenue CAGR 3y", fmt_pct(fin["growth"].get("revenue_cagr_3y")))
        c[2].metric("PAT CAGR 3y", fmt_pct(fin["growth"].get("pat_cagr_3y")))
        c[3].metric("P/E", "—" if not fin["market"].get("pe") else f"{fin['market']['pe']:.1f}", fin["market"].get("earnings_basis") or "", delta_color="off")
        hist = pd.DataFrame(fin["history_reported"])
        if not hist.empty:
            st.line_chart(hist.set_index("fiscal_year")[["revenue", "ebitda", "pat"]])
            st.dataframe(hist, width="stretch", hide_index=True)
        rat = pd.DataFrame(fin["ratios"])
        if not rat.empty:
            st.subheader("Ratios (None = an input is missing; see missing_inputs)")
            st.dataframe(rat, width="stretch", hide_index=True)
        st.subheader("Quality components")
        st.dataframe(pd.DataFrame(q_["components"]).T, width="stretch")
        for n in q_["notes"]:
            st.info(n)
        rs = q(conn, "SELECT basis, period_end, metric, old_value, new_value, detected_at FROM restatements WHERE company_id=?", (sel[0],))
        if not rs.empty:
            st.subheader("Restatements")
            st.dataframe(rs, width="stretch", hide_index=True)

elif page == "Management plans":
    sel = pick_company("mp")
    if sel:
        df = q(conn, "SELECT p.category, p.commitment, p.expected_period, p.status, p.status_note, p.amount, p.amount_unit, p.capacity,"
                     " d.title AS document, d.doc_date, p.page, p.confidence FROM management_plans p JOIN company_documents d ON d.doc_id=p.doc_id"
                     " WHERE p.company_id=? ORDER BY d.doc_date DESC, p.page", (sel[0],))
        if df.empty:
            st.info(f"No documents for {sel[1]} yet. Download its annual reports with `python main.py fetch --symbols {sel[1]} --only reports --reports 2` "
                    "then `python main.py refresh`, or drop PDFs in `data\\raw\\company_reports\\SYMBOL\\annual_report_YYYY-MM-DD.pdf`.")
        else:
            commits = df[df["category"] != "risk"]
            c = st.columns(4)
            c[0].metric("Commitments", len(commits))
            c[1].metric("Kept", int(commits["status"].isin(["Completed", "Met guidance"]).sum()))
            c[2].metric("Missed / overdue", int(commits["status"].isin(["Missed guidance", "Due - verify"]).sum()))
            c[3].metric("Pending", int((commits["status"] == "Pending").sum()))
            st.subheader("Promise tracker")
            st.dataframe(commits, width="stretch", hide_index=True)
            st.subheader("Risks disclosed by management")
            st.dataframe(df[df["category"] == "risk"][["commitment", "document", "page"]], width="stretch", hide_index=True)
        st.subheader("Search this company's documents")
        term = st.text_input("Search text", key="docsearch")
        if term:
            from src.document_engine.documents import search
            for h in search(conn, sel[0], term, 8):
                st.markdown(f"**{h['title']} — p.{h['page']}** ({h['doc_date']})")
                st.write(h["text"][:700])

elif page == "Global trends":
    t = q(conn, "SELECT trend_id, title, industry, direction, impact_hint, confidence, source, source_date FROM global_trends")
    if t.empty:
        st.info("No trends yet. A sourced starter file ships in `templates\\starter_trends_india_2026-12.csv`: copy it to "
                "`data\\raw\\global_trends\\` and run `python main.py refresh`. Add your own rows the same way (IEA, IMF, RBI, ministries). "
                "Every trend needs a source; the system links it to companies by industry and by what their own reports say.")
        st.stop()
    st.dataframe(t, width="stretch", hide_index=True)
    m = q(conn, "SELECT t.title, c.current_symbol AS symbol, m.impact, m.exposure_basis, m.confidence, m.evidence, m.est_financial_impact"
                " FROM trend_company_mapping m JOIN global_trends t ON t.trend_id=m.trend_id JOIN companies c ON c.company_id=m.company_id"
                " ORDER BY m.confidence DESC")
    st.subheader("Company exposure")
    st.dataframe(m, width="stretch", hide_index=True)

elif page == "Forecasts":
    sel = pick_company("fc")
    if sel and (r := need_report(*sel)):
        f = r["forecast"]
        if not f["scenarios"]:
            st.warning("No forecast — see data gaps: " + "; ".join(r["data_gaps"]))
        else:
            st.caption(f["value_type"])
            hist = pd.DataFrame(r["financials"]["history_reported"])[["fiscal_year", "revenue", "eps"]].assign(series="reported")
            parts = [hist]
            for s, rows in f["scenarios"].items():
                parts.append(pd.DataFrame(rows)[["fiscal_year", "revenue", "eps"]].assign(series=f"{s} (estimate)"))
            allp = pd.concat(parts)
            metric = st.radio("Metric", ["revenue", "eps"], horizontal=True)
            st.line_chart(allp.pivot_table(index="fiscal_year", columns="series", values=metric))
            sc = st.selectbox("Scenario table", list(f["scenarios"]))
            st.dataframe(pd.DataFrame(f["scenarios"][sc]), width="stretch", hide_index=True)
            st.subheader("Assumptions and where they come from")
            st.dataframe(pd.DataFrame(f["assumptions"]).T, width="stretch")
            if r["management"]["guidance_used"]:
                st.info(f"Management guidance used: {r['management']['guidance_used']['text']} — {r['management']['guidance_used']['source']}")

elif page == "Valuation":
    sel = pick_company("va")
    if sel and (r := need_report(*sel)):
        v, mkt = r["valuation"], r["financials"]["market"]
        est = {k: x for k, x in v.get("estimates", {}).items() if x is not None}
        c = st.columns(3)
        c[0].metric("Price", "—" if not mkt.get("price") else f"₹{mkt['price']:,.1f}", mkt.get("price_date") or "", delta_color="off")
        rng = v.get("intrinsic_range")
        c[1].metric("DCF range (bear–bull)", "—" if not rng else f"₹{rng[0]:,.0f} – ₹{rng[1]:,.0f}")
        vd = r["score"]["factor_detail"]["valuation"]
        c[2].metric("Upside to median fair value", fmt_pct(vd.get("upside")))
        if est:
            st.bar_chart(pd.Series(est, name="₹ per share"))
        if v.get("sensitivity_base"):
            st.subheader("DCF sensitivity (₹/share): terminal growth × WACC")
            st.dataframe(pd.DataFrame(v["sensitivity_base"]), width="stretch")
        if v.get("dcf_base"):
            st.caption(f"Terminal value share of base DCF: {fmt_pct(v['dcf_base'].get('terminal_share'))}")
        if v.get("justified_pb"):
            st.write("Justified P/B (financial-sector model):", v["justified_pb"])
        if v.get("peers"):
            st.subheader("Peer multiples")
            st.write(v["peers"].get("status"))
            st.dataframe(pd.DataFrame(v["peers"].get("peers", [])), width="stretch", hide_index=True)

elif page == "Opportunity radar":
    sc = latest_scores()
    if sc.empty:
        st.info("Run `python main.py analyse-all` first.")
    else:
        min_cov = st.slider("Minimum evidence coverage", 0.0, 1.0, 0.6, 0.05)
        show = sc[(sc["evidence_coverage"] >= min_cov) & (sc["classification"] != "Insufficient evidence")]
        if show.empty:
            st.info("Every analysed company is still 'Insufficient evidence' (usually fewer than 3 years of results or no price"
                    " history). Run `python main.py fetch` to download 5 years of results and a year of prices.")
        if not show.empty:
            st.scatter_chart(show, x="valuation", y="financial_health", color="classification", size="total")
        st.caption("x = valuation factor (higher = cheaper vs fair value), y = financial health. Top-right is the interesting quadrant.")
        st.dataframe(show.drop(columns=["company_id"]), width="stretch", hide_index=True)
        st.subheader("Not scored: insufficient evidence")
        st.dataframe(sc[sc["classification"] == "Insufficient evidence"][["symbol", "name", "evidence_coverage"]], width="stretch", hide_index=True)

elif page == "Risk alerts":
    alerts = []
    for r in latest_scores().itertuples():
        if r.classification in ("High risk", "Overvalued"):
            alerts.append((r.symbol, "classification", r.classification))
    for r in conn.execute("SELECT c.current_symbol, p.status, p.commitment FROM management_plans p JOIN companies c ON c.company_id=p.company_id"
                          " WHERE p.status IN ('Missed guidance','Due - verify')"):
        alerts.append((r[0], r[1], r[2][:140]))
    for r in conn.execute("SELECT c.current_symbol, r.metric, r.period_end, r.old_value, r.new_value FROM restatements r JOIN companies c ON c.company_id=r.company_id"):
        alerts.append((r[0], "restatement", f"{r[1]} {r[2]}: {r[3]:,.1f} → {r[4]:,.1f}"))
    for r in conn.execute("SELECT t.title, c.current_symbol, m.confidence FROM trend_company_mapping m JOIN global_trends t ON t.trend_id=m.trend_id"
                          " JOIN companies c ON c.company_id=m.company_id WHERE m.impact='negative'"):
        alerts.append((r[1], "negative trend", f"{r[0]} (confidence {r[2]:.2f})"))
    for r in conn.execute("SELECT event_type, isin, old_value, new_value, event_date FROM security_events WHERE event_type IN"
                          " ('missing_from_master','symbol_change','isin_change','duplicate_symbol')"):
        alerts.append((r[2] or r[1], r[0], f"{r[2]} → {r[3]} on {r[4]}"))
    st.dataframe(pd.DataFrame(alerts, columns=["company", "alert", "detail"]), width="stretch", hide_index=True)

elif page == "Portfolio monitor":
    with st.form("add"):
        c = st.columns(4)
        sym = c[0].text_input("Symbol")
        bp = c[1].number_input("Buy price (₹)", min_value=0.0)
        qty = c[2].number_input("Quantity", min_value=0.0)
        note = c[3].text_input("Notes")
        if st.form_submit_button("Add / update") and sym:
            from src.common.core import company_row
            try:
                cid = company_row(conn, sym)["company_id"]
                conn.execute("INSERT OR REPLACE INTO watchlist VALUES (?,?,?,?,?)", (cid, date.today().isoformat(), bp or None, qty or None, note))
                conn.commit()
                st.success(f"Added {sym.upper()}")
            except KeyError as e:
                st.error(str(e))
    w = q(conn, "SELECT w.company_id, c.current_symbol AS symbol, w.buy_price, w.quantity, w.added_on, w.notes FROM watchlist w JOIN companies c ON c.company_id=w.company_id")
    if w.empty:
        st.info("Watchlist is empty.")
    else:
        from src.data_engine.prices import latest_price
        sc = latest_scores().set_index("company_id")
        w["price"] = w["company_id"].map(lambda c: latest_price(conn, c)[0])
        w["pnl_pct"] = (w["price"] / w["buy_price"] - 1).where(w["buy_price"] > 0)
        w["classification"] = w["company_id"].map(sc["classification"]) if not sc.empty else None
        w["score"] = w["company_id"].map(sc["total"]) if not sc.empty else None
        st.dataframe(w.drop(columns=["company_id"]), width="stretch", hide_index=True)
        rm = st.selectbox("Remove", [""] + list(w["symbol"]))
        if rm and st.button("Remove from watchlist"):
            conn.execute("DELETE FROM watchlist WHERE company_id=?", (int(w[w["symbol"] == rm]["company_id"].iloc[0]),))
            conn.commit()
            st.rerun()

elif page == "AI research assistant":
    from src.intelligence_engine.assistant import ask, llm_status
    ok, desc = llm_status()
    if ok:
        st.caption(f"AI model: {desc}")
    else:
        st.warning(f"No AI model connected: {desc}. Answers come in extractive mode (the facts and document passages "
                   "themselves). Each user sets up their own model, local Ollama (free, private) or an OpenAI-compatible "
                   "server or API, in `config\\settings.yaml` → `llm`. See README › Set up your AI assistant.")
    sel = pick_company("ai")
    if sel:
        examples = ["Why is this company growing?", "What is the company planning over the next five years?",
                    "Which global trends could benefit this business?", "What are its biggest risks?", "Is its debt increasing?",
                    "What is the expected EPS in FY2030?", "What would invalidate the investment thesis?"]
        qn = st.selectbox("Example questions", [""] + examples)
        question = st.text_input("Question", value=qn)
        if st.button("Ask") and question:
            with st.spinner("Retrieving evidence…"):
                res = ask(conn, sel[1], question)
            st.markdown(res["answer"])
            if res["sources"]:
                with st.expander("Sources"):
                    for s in res["sources"]:
                        st.markdown(f"**[{s['id']}] {s['document']} p.{s['page']}** ({s['date']})")
                        st.write(s["text"])
        hist = q(conn, "SELECT asked_at, question, mode, answer FROM research_conversations WHERE company_id=? ORDER BY id DESC LIMIT 20", (sel[0],))
        if not hist.empty:
            st.subheader("Conversation history")
            st.dataframe(hist, width="stretch", hide_index=True)

elif page == "Research accuracy":
    from src.intelligence_engine.validation import CAVEATS, completeness, forecast_accuracy, score_backtest
    for c in CAVEATS:
        st.caption("⚠ " + c)
    obs, fs = forecast_accuracy(conn)
    st.subheader("Forecast accuracy — base case vs reported actuals")
    st.caption("horizon 0 = the fiscal year in progress when the forecast was made")
    if fs.empty:
        st.info("No forecast has a matching actual yet.")
    else:
        st.dataframe(fs, width="stretch", hide_index=True)
    h = st.radio("Backtest horizon (trading days)", [126, 252], horizontal=True)
    bobs, bs = score_backtest(conn, h)
    st.subheader("Score backtest — forward return vs benchmark, net of costs")
    if bs.empty:
        st.info("Needs point-in-time runs (`python main.py analyse-all --as-of YYYY-MM-DD`) and later prices.")
    else:
        st.dataframe(bs, width="stretch", hide_index=True)
        if "rank_correlation_score_vs_excess" in bs.attrs:
            st.metric("Rank correlation: score vs excess return", f"{bs.attrs['rank_correlation_score_vs_excess']:.2f}")
        with st.expander("All observations"):
            st.dataframe(bobs, width="stretch", hide_index=True)
    st.subheader("Data completeness")
    st.dataframe(completeness(conn), width="stretch", hide_index=True)
