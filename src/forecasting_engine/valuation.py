"""Valuation: FCFF DCF with sensitivity grid, justified P/B for financials, and peer multiples."""
from __future__ import annotations


import numpy as np
import pandas as pd

from ..common.core import q, settings


def dcf(proj: pd.DataFrame, net_debt: float, shares: float, wacc: float, g: float) -> dict | None:
    """Enterprise value = PV of 5 years of FCFF + Gordon terminal value; equity = EV - net debt."""
    f = proj["free_cash_flow"]
    if f.isna().any() or not shares or wacc <= g:
        return None
    disc = np.array([(1 + wacc) ** -(t + 1) for t in range(len(f))])
    pv = float((f.values * disc).sum())
    tv = float(f.iloc[-1]) * (1 + g) / (wacc - g)
    pv_tv = tv * disc[-1]
    ev = pv + pv_tv
    equity = ev - (net_debt or 0.0)
    return {"ev": ev, "pv_fcff": pv, "pv_terminal": pv_tv, "terminal_share": pv_tv / ev if ev else None,
            "equity_value": equity, "per_share": equity / shares, "wacc": wacc, "g": g}


def sensitivity(proj: pd.DataFrame, net_debt: float, shares: float) -> pd.DataFrame:
    v = settings()["valuation"]
    rows = {}
    for dg in v["growth_sensitivity"]:
        g = v["terminal_growth"] + dg
        rows[f"g={g:.1%}"] = {f"WACC {v['wacc'] + dw:.1%}": (lambda r: None if r is None else r["per_share"])(
            dcf(proj, net_debt, shares, v["wacc"] + dw, g)) for dw in v["wacc_sensitivity"]}
    return pd.DataFrame(rows).T


def justified_pb(roe: float | None, bvps: float | None) -> dict | None:
    """Gordon-growth P/B = (ROE - g) / (Ke - g). Used for banks/NBFCs/insurers instead of FCFF."""
    v = settings()["valuation"]
    ke, g = v["cost_of_equity"], v["terminal_growth"]
    if roe is None or bvps is None or bvps <= 0 or ke <= g:
        return None
    pb = max((roe - g) / (ke - g), 0.0)
    return {"justified_pb": pb, "per_share": pb * bvps, "roe": roe, "ke": ke, "g": g}


def peer_valuation(conn, company_id: int, industry: str | None, eps: float | None, bvps: float | None,
                   ebitda: float | None, net_debt: float | None, shares: float | None, run_id: int | None = None) -> dict:
    """Median multiples of same-industry companies (from their latest stored market ratios)."""
    if not industry:
        return {"status": "no industry classification — import a sector map"}
    peers = q(conn, "SELECT r.company_id, c.current_symbol AS symbol, r.details_json FROM valuations r JOIN companies c ON c.company_id=r.company_id"
                    " WHERE r.method='market_multiples' AND c.industry=? AND r.company_id<>? AND r.id IN"
                    " (SELECT MAX(id) FROM valuations WHERE method='market_multiples' GROUP BY company_id)", (industry, company_id))
    import json
    rows = []
    for p in peers.itertuples():
        d = json.loads(p.details_json)
        rows.append({"symbol": p.symbol, "pe": d.get("pe"), "pb": d.get("pb"), "ev_ebitda": d.get("ev_ebitda")})
    df = pd.DataFrame(rows, columns=["symbol", "pe", "pb", "ev_ebitda"])
    need = settings()["valuation"]["min_peers"]
    out = {"peers": df.to_dict("records"), "n_peers": len(df)}
    if len(df) < need:
        out["status"] = f"insufficient peers ({len(df)} < {need}) in '{industry}' — analyse more companies in this industry"
        return out
    med = {k: (float(df[k].dropna().median()) if df[k].notna().sum() >= need else None) for k in ("pe", "pb", "ev_ebitda")}
    out["median"] = med
    out["implied"] = {
        "peer_pe": med["pe"] * eps if med["pe"] and eps and eps > 0 else None,
        "peer_pb": med["pb"] * bvps if med["pb"] and bvps and bvps > 0 else None,
        "peer_ev_ebitda": ((med["ev_ebitda"] * ebitda - (net_debt or 0)) / shares
                           if med["ev_ebitda"] and ebitda and ebitda > 0 and shares else None),
    }
    out["status"] = "ok"
    return out
