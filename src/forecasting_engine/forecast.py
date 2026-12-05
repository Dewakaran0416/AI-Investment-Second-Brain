"""Five-year bear / base / bull projections. Every assumption carries its basis (history, guidance or default),
and every projected number is stored as value_type='estimate' — separate from reported actuals and from guidance."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ..common.core import cagr, fiscal_label, settings


def _med(series: pd.Series, n: int = 3):
    s = series.dropna().iloc[-n:]
    return float(s.median()) if len(s) else None


def build_assumptions(fin: pd.DataFrame, guidance_growth: dict | None = None, is_financial: bool = False) -> dict:
    """Returns {name: {"value": x, "basis": "..."}}. `guidance_growth` = {"value": 0.15, "source": "Annual report p.12"}."""
    cfg = settings()["forecast"]
    a: dict[str, dict] = {}
    rev = fin["revenue"].dropna()
    g_hist = []
    for n in (3, 5):
        if len(rev) >= n + 1 and len(set(fin.index.month)) == 1:
            g = cagr(rev.iloc[-n - 1], rev.iloc[-1], n)
            if g is not None:
                g_hist.append((n, g))
    if g_hist:
        g0 = float(np.mean([g for _, g in g_hist]))
        a["start_growth"] = {"value": float(np.clip(g0, cfg["growth_floor"], cfg["growth_cap"])),
                             "basis": "history: mean of " + ", ".join(f"{n}y revenue CAGR {g:.1%}" for n, g in g_hist)
                                      + f" (clamped to {cfg['growth_floor']:.0%}..{cfg['growth_cap']:.0%})"}
    else:
        a["start_growth"] = {"value": cfg["long_run_growth"], "basis": "default: too little history for a CAGR"}
    if guidance_growth and guidance_growth.get("value") is not None:
        a["guidance_growth"] = {"value": float(guidance_growth["value"]),
                                "basis": f"management guidance — {guidance_growth.get('source', 'document')} (used for years 1-2 of base case)"}
    a["long_run_growth"] = {"value": cfg["long_run_growth"], "basis": "settings: growth fades linearly to this by year 5"}

    def ratio(num, den, name, default, basis_default):
        r = (fin[num] / fin[den]).replace([np.inf, -np.inf], np.nan) if num in fin and den in fin else pd.Series(dtype=float)
        v = _med(r)
        a[name] = {"value": v, "basis": f"history: median {num}/{den}, last 3 years"} if v is not None else {"value": default, "basis": basis_default}

    ratio("ebitda", "revenue", "ebitda_margin", None, "missing")
    if a["ebitda_margin"]["value"] is None:  # financial companies / no EBITDA: project PAT margin directly
        ratio("pat", "revenue", "pat_margin", None, "missing")
    ratio("depreciation", "revenue", "dep_pct", 0.03, "default 3% of revenue (no history)")
    ratio("other_income", "revenue", "other_income_pct", 0.0, "default 0 (no history)")
    capex = fin["capex"].abs() if "capex" in fin else pd.Series(dtype=float)
    cp = _med((capex / fin["revenue"]).replace([np.inf, -np.inf], np.nan)) if len(capex.dropna()) else None
    a["capex_pct"] = ({"value": cp, "basis": "history: median capex/revenue, last 3 years"} if cp is not None else
                      {"value": a["dep_pct"]["value"], "basis": "assumed = depreciation (maintenance capex) — capex history missing"})
    t = (fin["tax"] / fin["pbt"]).where(fin["pbt"] > 0) if "tax" in fin and "pbt" in fin else pd.Series(dtype=float)
    tv = _med(t)
    a["tax_rate"] = ({"value": float(np.clip(tv, 0.15, 0.35)), "basis": "history: median tax/PBT (clamped 15-35%)"} if tv is not None else
                     {"value": cfg["default_tax_rate"], "basis": "default: Indian new-regime corporate rate 25.17%"})
    last = fin.iloc[-1]
    for k in ("interest", "total_debt", "cash", "total_equity", "shares_outstanding", "revenue"):
        v = last.get(k)
        a[f"last_{k}"] = {"value": None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v),
                          "basis": f"reported {fiscal_label(fin.index[-1].date().isoformat())}"}
    a["interest_held_flat"] = {"value": a["last_interest"]["value"] or 0.0, "basis": "assumption: debt and finance cost held at last reported level"}
    a["payout"] = {"value": cfg["default_payout"], "basis": "default dividend payout (retained earnings grow equity)"}
    a["wc_pct"] = {"value": cfg["wc_pct_of_incremental_revenue"], "basis": "default: working capital = 10% of incremental revenue"}
    a["is_financial"] = {"value": bool(is_financial), "basis": "sector classification"}
    return a


SCENARIOS = ("bear", "base", "bull")


def project(fin: pd.DataFrame, a: dict, scenario: str) -> pd.DataFrame:
    cfg = settings()["forecast"]
    n = cfg["years"]
    g_shift = {"bear": cfg["bear_growth_shift"], "base": 0.0, "bull": cfg["bull_growth_shift"]}[scenario]
    m_shift = {"bear": cfg["bear_margin_shift"], "base": 0.0, "bull": cfg["bull_margin_shift"]}[scenario]
    g0, g_lr = a["start_growth"]["value"], a["long_run_growth"]["value"]
    last_end = fin.index[-1]
    rev = a["last_revenue"]["value"]
    eq = a["last_total_equity"]["value"]
    debt = a["last_total_debt"]["value"] or 0.0
    shares = a["last_shares_outstanding"]["value"]
    tax = a["tax_rate"]["value"]
    use_ebitda = a.get("ebitda_margin", {}).get("value") is not None
    rows = []
    for t in range(1, n + 1):
        g = g0 + (g_lr - g0) * (t - 1) / max(n - 1, 1)
        if scenario == "base" and "guidance_growth" in a and t <= 2:
            g = a["guidance_growth"]["value"]
        g = float(np.clip(g + g_shift, cfg["growth_floor"], cfg["growth_cap"] + 0.05))
        new_rev = rev * (1 + g)
        dep = new_rev * a["dep_pct"]["value"]
        oi = new_rev * a["other_income_pct"]["value"]
        interest = a["interest_held_flat"]["value"]
        if use_ebitda:
            ebitda = new_rev * (a["ebitda_margin"]["value"] + m_shift)
            ebit = ebitda - dep
            pbt = ebit - interest + oi
            pat = pbt * (1 - tax) if pbt > 0 else pbt
        else:
            pm = (a.get("pat_margin", {}).get("value") or 0.0) + m_shift
            pat, ebitda, ebit, pbt = new_rev * pm, None, None, None
        capex = new_rev * a["capex_pct"]["value"]
        fcff = None if ebit is None else ebit * (1 - tax) + dep - capex - a["wc_pct"]["value"] * (new_rev - rev)
        prev_eq = eq
        if eq is not None:
            eq = eq + pat * (1 - a["payout"]["value"]) if pat > 0 else eq + pat
        end = last_end + pd.DateOffset(years=t)
        rows.append({
            "fiscal_year": fiscal_label(end.date().isoformat()), "revenue_growth": g, "revenue": new_rev, "ebitda": ebitda,
            "ebitda_margin": None if ebitda is None else ebitda / new_rev, "depreciation": dep, "ebit": ebit, "interest": interest,
            "pbt": pbt, "pat": pat, "eps": None if not shares else pat / shares, "capex": capex, "free_cash_flow": fcff,
            "total_debt": debt, "total_equity": eq,
            "roe": None if eq is None or prev_eq is None else pat / ((eq + prev_eq) / 2),
            "roce": None if ebit is None or eq is None else ebit / (eq + debt),
        })
        rev = new_rev
    return pd.DataFrame(rows)


def run_forecast(fin: pd.DataFrame, guidance_growth: dict | None, is_financial: bool) -> tuple[dict, dict[str, pd.DataFrame]]:
    a = build_assumptions(fin, guidance_growth, is_financial)
    if a["last_revenue"]["value"] is None:
        raise ValueError("latest revenue missing — cannot forecast")
    if a["last_revenue"]["value"] <= 0:
        raise ValueError("latest revenue is zero or negative (shell, holding or pre-revenue company) — growth forecasts are not meaningful")
    return a, {s: project(fin, a, s) for s in SCENARIOS}
