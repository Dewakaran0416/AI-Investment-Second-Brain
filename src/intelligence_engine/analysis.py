"""End-to-end company research: financials -> ratios -> quality -> documents -> trends -> forecast -> valuation -> score
-> evidence-linked JSON + Markdown report. `as_of` replays the analysis with only the data that was public on that date."""
from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd

from ..common.core import (cagr, clean, company_row, finish_run, fiscal_label, get_logger, now, path, q, settings, start_run,
                           today)
from ..data_engine.financials import load_financials
from ..data_engine.prices import latest_price, price_series
from ..document_engine.documents import plans_table, refresh_promise_status
from ..financial_engine.quality import quality_score
from ..financial_engine.ratios import compute_period_ratios, growth_rates, market_ratios, store_ratios
from ..forecasting_engine.forecast import run_forecast
from ..forecasting_engine.valuation import dcf, justified_pb, peer_valuation, sensitivity
from ..trend_engine.trends import company_trends
from . import scoring

log = get_logger("analysis")
DISCLAIMER = ("Research aid, not investment advice. Forecasts are model estimates built on the stated assumptions; "
              "historical scores and backtests do not guarantee future returns.")


def _f(x):
    return None if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else float(x)


def analyse(conn, symbol: str, as_of: str | None = None, run_id: int | None = None) -> dict:
    comp = company_row(conn, symbol)
    cid, is_fin = comp["company_id"], bool(comp["is_financial"])
    pit = as_of is not None
    as_of = as_of or today()
    own_run = run_id is None
    if own_run:
        run_id = start_run(conn, "analyse", {"symbol": comp["current_symbol"]}, as_of)
    gaps: list[str] = []

    # ---------------------------------------------------------------- 1. financial history
    fin, basis = load_financials(conn, cid, "annual", None, as_of if pit else None)
    n_years = 0 if fin.empty else int(fin["revenue"].notna().sum())
    if fin.empty:
        gaps.append("No annual financial statements imported.")
    ratios = compute_period_ratios(fin, is_fin) if not fin.empty else pd.DataFrame()
    if not ratios.empty:
        store_ratios(conn, cid, basis, ratios, run_id)
    growth = growth_rates(fin) if not fin.empty else {}
    quality = quality_score(fin, ratios, is_fin)
    market = market_ratios(conn, cid, fin, basis, is_fin, as_of if pit else None) if not fin.empty else {"price": latest_price(conn, cid, as_of if pit else None)[0]}
    if market.get("price") is None:
        gaps.append("No price data imported — valuation and price risk cannot be assessed.")
    if not fin.empty:
        needed = ("revenue", "pat", "total_equity", "shares_outstanding") if is_fin else \
                 ("revenue", "pat", "total_equity", "total_debt", "cash", "cfo", "capex", "shares_outstanding")
        missing_latest = [m for m in needed if pd.isna(fin.iloc[-1].get(m))]
        if missing_latest:
            gaps.append(f"Latest year ({fiscal_label(fin.index[-1].date().isoformat())}) is missing: {', '.join(missing_latest)}.")
    restated = conn.execute("SELECT COUNT(*) FROM restatements WHERE company_id=?", (cid,)).fetchone()[0]
    if market.get("market_cap"):
        conn.execute("INSERT INTO valuations (run_id, company_id, as_of, method, scenario, value_per_share, price, upside, details_json, created_at)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?)", (run_id, cid, as_of, "market_multiples", None, None, market["price"], None,
                                                       json.dumps(clean(market)), now()))

    # ---------------------------------------------------------------- 2. documents / management plans
    if not pit:
        refresh_promise_status(conn, cid)
    plans = plans_table(conn, cid, as_of if pit else None)
    n_docs = conn.execute("SELECT COUNT(*) FROM company_documents WHERE company_id=? AND doc_date<=?", (cid, as_of)).fetchone()[0]
    if n_docs == 0:
        gaps.append("No annual reports / presentations imported — management plans and guidance are unknown.")
    guidance = None
    g_rows = plans[(plans["amount_unit"] == "% revenue growth")] if not plans.empty else plans
    if g_rows is not None and len(g_rows):
        g0 = g_rows.iloc[0]
        guidance = {"value": g0["amount"] / 100, "source": f"{g0['source_document']} p.{g0['page']}", "text": g0["commitment"]}

    # ---------------------------------------------------------------- 3. trends
    trends = company_trends(conn, cid)
    if trends.empty:
        gaps.append("No global trend linked to this company (import trends and run map-trends).")

    # ---------------------------------------------------------------- 4. forecast + valuation
    forecast, assumptions, valuation = {}, {}, {"estimates": {}}
    fcst_eps_cagr = None
    if n_years >= 2:
        try:
            assumptions, scen = run_forecast(fin, guidance, is_fin)
            forecast = {s: df for s, df in scen.items()}
            for s, df in scen.items():
                for row in df.to_dict("records"):
                    for metric, v in row.items():
                        if metric != "fiscal_year" and _f(v) is not None:
                            conn.execute("INSERT INTO forecasts (run_id, company_id, basis, as_of, scenario, fiscal_year, metric, value,"
                                         " value_type, created_at) VALUES (?,?,?,?,?,?,?,?, 'estimate', ?)",
                                         (run_id, cid, basis, as_of, s, row["fiscal_year"], metric, float(v), now()))
            last_eps = _f(fin["eps"].dropna().iloc[-1]) if fin["eps"].notna().any() else None
            fcst_eps_cagr = cagr(last_eps, _f(scen["base"]["eps"].iloc[-1]), len(scen["base"])) if last_eps else None
        except ValueError as e:
            gaps.append(f"Forecast not produced: {e}")
    elif not fin.empty:
        gaps.append("Fewer than 2 annual periods — no forecast.")

    price = market.get("price")
    last = fin.iloc[-1] if not fin.empty else pd.Series(dtype=float)
    shares = _f(last.get("shares_outstanding"))
    net_debt = None if pd.isna(last.get("total_debt", np.nan)) or pd.isna(last.get("cash", np.nan)) else float(last["total_debt"] - last["cash"])
    bvps = _f(last.get("total_equity")) / shares if shares and _f(last.get("total_equity")) else None
    if forecast and shares:
        if not is_fin:
            if net_debt is None:
                gaps.append("Net debt unknown — DCF equity value not computed.")
            else:
                vs = settings()["valuation"]
                for s, df in forecast.items():
                    r = dcf(df, net_debt, shares, vs["wacc"], vs["terminal_growth"])
                    valuation[f"dcf_{s}"] = clean(r)
                    if r:
                        valuation["estimates"][f"dcf_{s}"] = r["per_share"]
                valuation["sensitivity_base"] = sensitivity(forecast["base"], net_debt, shares).round(1).to_dict()
                if valuation.get("dcf_base") and valuation["dcf_base"].get("terminal_share", 0) and valuation["dcf_base"]["terminal_share"] > 0.75:
                    gaps.append(f"Terminal value is {valuation['dcf_base']['terminal_share']:.0%} of DCF value — highly assumption-sensitive.")
        else:
            roe = _f(ratios["roe"].iloc[-3:].mean()) if not ratios.empty else None
            jp = justified_pb(roe, bvps)
            valuation["justified_pb"] = clean(jp)
            if jp:
                valuation["estimates"]["justified_pb"] = jp["per_share"]
        peers = peer_valuation(conn, cid, comp["industry"], _f(last.get("eps")), bvps, _f(last.get("ebitda")), net_debt, shares)
        valuation["peers"] = clean(peers)
        for k, v in (peers.get("implied") or {}).items():
            valuation["estimates"][k] = v
    # store valuation estimates (base + scenario DCFs, peers)
    for method, v in valuation["estimates"].items():
        if v is not None:
            conn.execute("INSERT INTO valuations (run_id, company_id, as_of, method, scenario, value_per_share, price, upside, details_json, created_at)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?)", (run_id, cid, as_of, method.split("_")[0] if method.startswith("dcf") else method,
                                                           method.split("_")[1] if method.startswith("dcf") else None, v, price,
                                                           (v / price - 1) if price else None, None, now()))
    bear_bull = [valuation["estimates"].get(k) for k in ("dcf_bear", "dcf_bull")]
    valuation["intrinsic_range"] = bear_bull if all(bear_bull) else None

    # ---------------------------------------------------------------- 5. score
    ps = price_series(conn, cid, (pd.Timestamp(as_of) - pd.Timedelta(days=370)).date().isoformat(), as_of)
    ps = ps[ps > 0]
    rets = np.log(ps).diff().replace([np.inf, -np.inf], np.nan).dropna()
    price_vol = float(rets.std() * np.sqrt(252)) if len(rets) > 120 else None
    fair_estimates = {k: v for k, v in valuation["estimates"].items() if k in ("dcf_base", "justified_pb", "peer_pe", "peer_pb", "peer_ev_ebitda")}
    fh = quality["score"] if quality["coverage"] >= 0.5 else None
    gr, gr_d = scoring.growth_factor(growth, fcst_eps_cagr)
    tr, tr_d = scoring.trend_factor(trends)
    mg, mg_d = scoring.management_factor(plans, n_docs, restated, n_years, pit)
    va, va_d = scoring.valuation_factor(price, fair_estimates)
    rk, rk_d = scoring.risk_factor(ratios, fin if not fin.empty else pd.DataFrame(columns=["pat"]), price_vol, is_fin)
    factors = {"financial_health": fh, "growth": gr, "trends": tr, "management": mg, "valuation": va, "risk": rk}
    comb = scoring.combine(factors)
    cls, labels, reasons = scoring.classify(factors, comb, n_years)
    conn.execute("INSERT INTO investment_scores (run_id, company_id, as_of, financial_health, growth, trends, management, valuation, risk,"
                 " total, evidence_coverage, classification, labels, price_at_score, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (run_id, cid, as_of, fh, gr, tr, mg, va, rk, comb["total"], comb["coverage"], cls, ";".join(labels), price, now()))

    # ---------------------------------------------------------------- 6. thesis + report
    report = {
        "company": {"company_id": cid, "symbol": comp["current_symbol"], "name": comp["name"], "isin": comp["current_isin"],
                    "segment": comp["segment"], "sector": comp["sector"], "industry": comp["industry"], "financial_sector_model": is_fin},
        "as_of": as_of, "point_in_time": pit, "run_id": run_id, "generated_at": now(), "units": settings()["units"],
        "classification": cls, "labels": labels, "insufficient_evidence_reasons": reasons,
        "score": {"total": comb["total"], "evidence_coverage": comb["coverage"], "factors": factors, "weights": comb["weights"],
                  "factor_detail": {"growth": gr_d, "trends": tr_d, "management": mg_d, "valuation": va_d, "risk": rk_d}},
        "data_gaps": gaps,
        "financials": {
            "basis": basis, "annual_periods": n_years,
            "history_reported": _history_table(fin),
            "ratios": _ratios_table(ratios),
            "growth": growth, "market": market, "restatements": restated,
            "quality": quality,
        },
        "management": {"documents": n_docs, "guidance_used": guidance,
                       "commitments": plans[plans["category"] != "risk"].head(40).to_dict("records") if not plans.empty else [],
                       "risks_disclosed": plans[plans["category"] == "risk"].head(15).to_dict("records") if not plans.empty else []},
        "trends": trends.to_dict("records"),
        "forecast": {"value_type": "AI/model-generated estimate — not reported data, not management guidance",
                     "assumptions": assumptions,
                     "scenarios": {s: df.to_dict("records") for s, df in forecast.items()}},
        "valuation": valuation,
        "thesis": _thesis(comp, cls, factors, growth, quality, market, valuation, va_d, assumptions, forecast, plans, trends, is_fin),
        "disclaimer": DISCLAIMER,
    }
    report = clean(report)
    out_dir = path("reports") / comp["current_symbol"]
    out_dir.mkdir(parents=True, exist_ok=True)
    jpath = out_dir / f"{as_of}_research.json"
    jpath.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    (out_dir / f"{as_of}_research.md").write_text(to_markdown(report), encoding="utf-8")
    conn.execute("INSERT INTO research_reports (run_id, company_id, as_of, report_json, file_path, created_at) VALUES (?,?,?,?,?,?)",
                 (run_id, cid, as_of, json.dumps(report, default=str), str(jpath), now()))
    if own_run:
        finish_run(conn, run_id)
    conn.commit()
    return report


def _history_table(fin: pd.DataFrame) -> list[dict]:
    if fin.empty:
        return []
    cols = ["revenue", "ebitda", "pat", "eps", "total_debt", "cash", "cfo", "capex", "total_equity", "shares_outstanding"]
    out = fin[cols].copy()
    out.insert(0, "fiscal_year", [fiscal_label(d.date().isoformat()) for d in out.index])
    return out.reset_index(drop=True).to_dict("records")


def _ratios_table(r: pd.DataFrame) -> list[dict]:
    if r.empty:
        return []
    return r.reset_index(drop=True).to_dict("records")


def _pct(x):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.1%}"


def _thesis(comp, cls, f, growth, quality, market, valuation, va_d, a, forecast, plans, trends, is_fin) -> dict:
    drivers, risks, invalidate = [], [], []
    if growth.get("revenue_cagr_3y") is not None:
        drivers.append(f"Revenue grew {_pct(growth['revenue_cagr_3y'])} a year over 3 years (reported).")
    if quality.get("score") is not None:
        top = sorted(((k, c) for k, c in quality["components"].items() if c["score"] is not None), key=lambda kv: -kv[1]["score"])
        if top:
            drivers.append(f"Strongest quality signal: {top[0][0].replace('_', ' ')} (score {top[0][1]['score']:.0f}/100).")
            if top[-1][1]["score"] < 50:
                risks.append(f"Weakest quality signal: {top[-1][0].replace('_', ' ')} (score {top[-1][1]['score']:.0f}/100).")
    if trends is not None and not trends.empty:
        pos = trends[trends["impact"] == "positive"].head(2)
        neg = trends[trends["impact"] == "negative"].head(2)
        drivers += [f"Exposed to '{t.title}' ({t.exposure_basis}, confidence {t.confidence:.2f})." for t in pos.itertuples()]
        risks += [f"Negative exposure to '{t.title}' ({t.exposure_basis}, confidence {t.confidence:.2f})." for t in neg.itertuples()]
    if plans is not None and not plans.empty:
        commits = plans[plans["category"].isin(["capex", "capacity", "expansion", "new_market", "acquisition"]) & (plans["status"] == "Pending")]
        for p in commits.head(2).itertuples():
            drivers.append(f"Management plan ({p.expected_period if isinstance(p.expected_period, str) else 'no date'}, {p.status}): \"{p.commitment[:140]}\" — {p.source_document} p.{p.page}.")
        overdue = plans[plans["status"] == "Due - verify"]
        missed = plans[plans["status"] == "Missed guidance"]
        kept = plans[plans["status"].isin(["Completed", "Met guidance"])]
        if len(kept):
            drivers.append(f"{len(kept)} earlier commitment(s)/guidance verified as delivered.")
        if len(missed):
            risks.append(f"Management missed {len(missed)} revenue-growth guidance target(s).")
        if len(overdue):
            risks.append(f"{len(overdue)} management commitment(s) past their target year without a completion record.")
            invalidate.append("Pending commitments keep slipping past their stated fiscal year.")
        for p in plans[plans["category"] == "risk"].head(2).itertuples():
            risks.append(f"Disclosed risk: \"{p.commitment[:140]}\" — {p.source_document} p.{p.page}.")
    if a:
        bear = forecast.get("bear")
        if bear is not None and len(bear):
            invalidate.append(f"Revenue growth below the bear case ({_pct(bear['revenue_growth'].iloc[0])} in year 1) for two consecutive years.")
        if a.get("ebitda_margin", {}).get("value") is not None:
            m = a["ebitda_margin"]["value"] + settings()["forecast"]["bear_margin_shift"]
            invalidate.append(f"EBITDA margin falls below {_pct(m)} (bear-case assumption).")
    if not is_fin:
        invalidate.append("Debt-to-equity rises above 1.0x without matching growth in operating cash flow.")
    bull = valuation.get("estimates", {}).get("dcf_bull")
    if bull and market.get("price"):
        invalidate.append(f"Price rises above the bull-case DCF value (₹{bull:,.0f}/share) — no margin of safety left.")
    if va_d.get("upside") is not None:
        drivers.append(f"Median fair-value estimate ₹{va_d['fair_value_median']:,.0f} vs price ₹{va_d['price']:,.0f} ({_pct(va_d['upside'])}).")
    summary = (f"{comp['name']} is classified '{cls}'. " +
               ("The evidence is too thin to form a view — see data gaps." if cls == "Insufficient evidence" else
                f"Financial health {f['financial_health']:.0f}/100" + (f", growth {f['growth']:.0f}/100" if f.get('growth') is not None else "")
                + (f", valuation {f['valuation']:.0f}/100" if f.get('valuation') is not None else "") + "."))
    return {"summary": summary, "drivers": drivers, "risks": risks, "what_would_invalidate": invalidate}


def to_markdown(r: dict) -> str:
    c, s = r["company"], r["score"]
    L = [f"# {c['name']} ({c['symbol']}) — research note", f"As of {r['as_of']}{' (point-in-time replay)' if r['point_in_time'] else ''}"
         f" · amounts in ₹ crore · {r['financials']['basis'] or 'no'} financials", "",
         f"**Classification: {r['classification']}**" + (f" ({', '.join(r['labels'])})" if r['labels'] else ""),
         f"Score {s['total']:.0f}/100 · evidence coverage {s['evidence_coverage']:.0%}" if s["total"] is not None else "Score: not computed", ""]
    if r["insufficient_evidence_reasons"]:
        L += ["**Why the system will not form a view:**"] + [f"- {x}" for x in r["insufficient_evidence_reasons"]] + [""]
    L += ["## Thesis", r["thesis"]["summary"], ""]
    for title, key in (("Drivers", "drivers"), ("Risks", "risks"), ("What would invalidate it", "what_would_invalidate")):
        if r["thesis"][key]:
            L += [f"**{title}**"] + [f"- {x}" for x in r["thesis"][key]] + [""]
    L += ["## Factor scores", "| Factor | Score | Weight |", "|---|---|---|"]
    for k, v in s["factors"].items():
        L.append(f"| {k.replace('_', ' ')} | {'—' if v is None else f'{v:.0f}'} | {s['weights'][k]:.0%} |")
    if r["data_gaps"]:
        L += ["", "## Data gaps"] + [f"- {g}" for g in r["data_gaps"]]
    L += ["", "## Reported history (actuals)"]
    hist = r["financials"]["history_reported"]
    if hist:
        cols = ["fiscal_year", "revenue", "ebitda", "pat", "eps", "total_debt", "cfo"]
        L += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for h in hist:
            L.append("| " + " | ".join("—" if h.get(k) is None else (h[k] if isinstance(h[k], str) else f"{h[k]:,.1f}") for k in cols) + " |")
    if r["forecast"]["scenarios"]:
        L += ["", "## Forecast (model estimates)"]
        for sc, rows in r["forecast"]["scenarios"].items():
            L.append(f"**{sc}:** " + " · ".join(f"{x['fiscal_year']} rev {x['revenue']:,.0f}, EPS {x['eps']:,.1f}" if x.get("eps") is not None
                                              else f"{x['fiscal_year']} rev {x['revenue']:,.0f}" for x in rows))
        L += ["", "**Assumptions**"] + [f"- {k}: {_fmt(v['value'])} — {v['basis']}" for k, v in r["forecast"]["assumptions"].items()
                                       if not k.startswith("last_")]
    est = r["valuation"].get("estimates", {})
    if est:
        L += ["", "## Valuation (₹ per share)"] + [f"- {k}: {v:,.0f}" for k, v in est.items() if v is not None]
    if r["management"]["commitments"]:
        L += ["", "## Management commitments (promise tracker)", "| Commitment | Target | Status | Source |", "|---|---|---|---|"]
        for p in r["management"]["commitments"][:15]:
            L.append(f"| {p['commitment'][:110]} | {p['expected_period'] or '—'} | {p['status']} | {p['source_document']} p.{p['page']} |")
    L += ["", f"_{r['disclaimer']}_"]
    return "\n".join(L) + "\n"


def _fmt(v):
    if isinstance(v, bool) or v is None:
        return str(v)
    if isinstance(v, float):
        return f"{v:.2%}" if abs(v) < 2 else f"{v:,.1f}"
    return str(v)


def analyse_all(conn, as_of: str | None = None, only_with_data: bool = True) -> pd.DataFrame:
    """Analyse every active company that has annual financials. Two passes so peer multiples are available."""
    ids = q(conn, "SELECT DISTINCT c.company_id, c.current_symbol FROM companies c JOIN financial_results f ON f.company_id=c.company_id"
                  " WHERE c.status='active' AND f.period_type='annual'" if only_with_data else
                  "SELECT company_id, current_symbol FROM companies WHERE status='active'")
    run_id = start_run(conn, "analyse_all", {"n": len(ids)}, as_of)
    rows = []
    for _pass in (1, 2):
        rows = []
        for r in ids.itertuples():
            try:
                rep = analyse(conn, r.current_symbol, as_of, run_id)
                rows.append({"symbol": r.current_symbol, "classification": rep["classification"], "score": rep["score"]["total"],
                             "coverage": rep["score"]["evidence_coverage"]})
            except Exception as e:  # one bad company must not stop the universe run
                log.exception("analyse %s failed", r.current_symbol)
                rows.append({"symbol": r.current_symbol, "classification": f"error: {e}", "score": None, "coverage": None})
        if _pass == 1:  # first pass only seeds market multiples for peers; drop its duplicate outputs
            conn.execute("DELETE FROM investment_scores WHERE run_id=?", (run_id,))
            conn.execute("DELETE FROM forecasts WHERE run_id=?", (run_id,))
            conn.execute("DELETE FROM valuations WHERE run_id=? AND method<>'market_multiples'", (run_id,))
            conn.execute("DELETE FROM research_reports WHERE run_id=?", (run_id,))
    finish_run(conn, run_id)
    conn.commit()
    return pd.DataFrame(rows)
