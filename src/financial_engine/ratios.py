"""Ratio engine. Every ratio is None when an input is missing, and the missing inputs are named."""
from __future__ import annotations

import json
import math

import pandas as pd

from ..common.core import cagr, fiscal_label, now, safe_div
from ..data_engine.financials import load_financials
from ..data_engine.prices import latest_price

RATIO_INPUTS = {
    "ebitda_margin": ("ebitda", "revenue"),
    "pat_margin": ("pat", "revenue"),
    "debt_to_equity": ("total_debt", "total_equity"),
    "net_debt": ("total_debt", "cash"),
    "interest_coverage": ("pbt", "interest"),
    "free_cash_flow": ("cfo", "capex"),
    "roe": ("pat", "total_equity"),
    "roce": ("pbt", "interest", "total_equity", "total_debt"),
    "cash_conversion": ("cfo", "pat"),
    "revenue_growth": ("revenue",),
}
NOT_MEANINGFUL_FOR_FINANCIALS = {"ebitda_margin", "debt_to_equity", "net_debt", "interest_coverage", "free_cash_flow", "roce"}


def _v(row, k):
    v = row.get(k) if hasattr(row, "get") else None
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def compute_period_ratios(fin: pd.DataFrame, is_financial: bool = False) -> pd.DataFrame:
    """One row per period: ratio values + JSON of missing inputs. `fin` = wide annual table from load_financials."""
    rows = []
    prev = None
    for pend, r in fin.iterrows():
        ebit = None if _v(r, "pbt") is None or _v(r, "interest") is None else _v(r, "pbt") + _v(r, "interest")
        eq, debt = _v(r, "total_equity"), _v(r, "total_debt")
        avg_eq = eq if prev is None or _v(prev, "total_equity") is None or eq is None else (eq + _v(prev, "total_equity")) / 2
        cap_emp = None if eq is None or debt is None else eq + debt
        if prev is not None and cap_emp is not None and _v(prev, "total_equity") is not None and _v(prev, "total_debt") is not None:
            cap_emp = (cap_emp + _v(prev, "total_equity") + _v(prev, "total_debt")) / 2
        capex = _v(r, "capex")
        vals = {
            "ebitda_margin": safe_div(_v(r, "ebitda"), _v(r, "revenue")),
            "pat_margin": safe_div(_v(r, "pat"), _v(r, "revenue")),
            "debt_to_equity": safe_div(debt, eq),
            "net_debt": None if debt is None or _v(r, "cash") is None else debt - _v(r, "cash"),
            "interest_coverage": (None if ebit is None else (math.inf if _v(r, "interest") == 0 else ebit / _v(r, "interest"))),
            "free_cash_flow": None if _v(r, "cfo") is None or capex is None else _v(r, "cfo") - abs(capex),
            "roe": safe_div(_v(r, "pat"), avg_eq),
            "roce": safe_div(ebit, cap_emp),
            "cash_conversion": safe_div(_v(r, "cfo"), _v(r, "pat")) if (_v(r, "pat") or 0) > 0 else None,
            "revenue_growth": (None if prev is None else
                               (safe_div(_v(r, "revenue"), _v(prev, "revenue")) - 1 if safe_div(_v(r, "revenue"), _v(prev, "revenue")) is not None else None)),
        }
        if prev is not None and (pend - prev.name).days not in range(330, 400):
            vals["revenue_growth"] = None  # not a 12-month comparison (FYE change or gap)
        missing = {}
        for k, inputs in RATIO_INPUTS.items():
            if is_financial and k in NOT_MEANINGFUL_FOR_FINANCIALS:
                vals[k] = None
                missing[k] = ["not meaningful for financial-sector companies"]
            elif vals[k] is None:
                missing[k] = [i for i in inputs if _v(r, i) is None] or (["prior period"] if k == "revenue_growth" else ["non-positive denominator"])
        rows.append({"period_end": pend, "fiscal_label": fiscal_label(pend.date().isoformat(), "annual"), **vals,
                     "missing_inputs": json.dumps(missing)})
        prev = r
    return pd.DataFrame(rows).set_index("period_end") if rows else pd.DataFrame()


def growth_rates(fin: pd.DataFrame) -> dict:
    """3- and 5-year CAGRs for revenue, EBITDA, PAT, EPS. Undefined across a fiscal-year-end change or from losses."""
    out = {}
    if fin.empty:
        return out
    months = set(fin.index.month)
    for metric in ("revenue", "ebitda", "pat", "eps"):
        s = fin[metric].dropna() if metric in fin else pd.Series(dtype=float)
        for n in (3, 5):
            key = f"{metric}_cagr_{n}y"
            if len(months) > 1:
                out[key] = None
                continue
            if len(s) < n + 1:
                out[key] = None
                continue
            end_d, end_v = s.index[-1], s.iloc[-1]
            start_d = end_d - pd.DateOffset(years=n)
            if start_d not in s.index:
                out[key] = None
                continue
            out[key] = cagr(s.loc[start_d], end_v, n)
    return out


def ttm(conn, company_id: int, basis: str, as_of: str | None = None) -> dict:
    """Trailing-twelve-month revenue / EBITDA / PAT from the last 4 quarters of the same basis, else {}."""
    q_, b = load_financials(conn, company_id, "quarterly", basis, as_of)
    if q_.empty or len(q_) < 4:
        return {}
    last4 = q_.iloc[-4:]
    if (last4.index[-1] - last4.index[0]).days > 300:
        return {}
    out = {}
    for k in ("revenue", "ebitda", "pat"):
        col = last4[k] if k in last4 else None
        out[k] = None if col is None or col.isna().any() else float(col.sum())
    out["period_end"] = last4.index[-1].date().isoformat()
    return out


def market_ratios(conn, company_id: int, fin: pd.DataFrame, basis: str, is_financial: bool, as_of: str | None = None) -> dict:
    price, pdate = latest_price(conn, company_id, as_of)
    out = {"price": price, "price_date": pdate, "market_cap": None, "pe": None, "pb": None, "ev_ebitda": None,
           "earnings_basis": None}
    if price is None or fin.empty:
        return out
    last = fin.iloc[-1]
    shares = _v(last, "shares_outstanding")
    if not shares:
        out["note"] = "shares_outstanding missing — market cap and multiples not computed"
        return out
    mcap = price * shares
    t = ttm(conn, company_id, basis, as_of)
    pat = t.get("pat") if t.get("pat") is not None else _v(last, "pat")
    ebitda = t.get("ebitda") if t.get("ebitda") is not None else _v(last, "ebitda")
    out["earnings_basis"] = f"TTM to {t['period_end']}" if t.get("pat") is not None else f"{fiscal_label(fin.index[-1].date().isoformat())} annual"
    out["market_cap"] = mcap
    out["pe"] = mcap / pat if pat and pat > 0 else None
    out["pb"] = safe_div(mcap, _v(last, "total_equity")) if (_v(last, "total_equity") or 0) > 0 else None
    if not is_financial and _v(last, "total_debt") is not None and _v(last, "cash") is not None and ebitda and ebitda > 0:
        out["ev"] = mcap + _v(last, "total_debt") - _v(last, "cash")
        out["ev_ebitda"] = out["ev"] / ebitda
    return out


def store_ratios(conn, company_id: int, basis: str, ratios: pd.DataFrame, run_id: int | None) -> None:
    for pend, r in ratios.iterrows():
        missing = json.loads(r["missing_inputs"])
        for k in RATIO_INPUTS:
            v = r[k]
            conn.execute("INSERT OR REPLACE INTO financial_ratios VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (company_id, basis, "annual", pend.date().isoformat(), r["fiscal_label"], k,
                          None if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else float(v),
                          json.dumps(missing.get(k)) if k in missing else None, run_id, now()))
