"""Financial quality score (0-100). Each component is scored only when its inputs exist; coverage is reported."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _lin(x, lo, hi):
    """0 at lo, 100 at hi (works for descending scales when lo > hi)."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    if math.isinf(x):
        return 100.0 if (x > 0) == (hi > lo) else 0.0
    return float(np.clip((x - lo) / (hi - lo) * 100, 0, 100))


def _mean(vals):
    vals = [v for v in vals if v is not None and not (isinstance(v, float) and math.isnan(v))]
    return sum(vals) / len(vals) if vals else None


def quality_score(fin: pd.DataFrame, ratios: pd.DataFrame, is_financial: bool) -> dict:
    if ratios.empty:
        return {"score": None, "coverage": 0.0, "components": {}, "notes": ["no annual data"]}
    last3 = ratios.iloc[-3:]
    comps: dict[str, dict] = {}

    roe = _mean(list(last3["roe"]))
    comps["profitability_roe"] = {"value": roe, "score": _lin(roe, 0.0, 0.20), "weight": 0.20, "rule": "3y avg ROE: 0%→0, 20%→100"}
    if not is_financial:
        roce = _mean(list(last3["roce"]))
        comps["profitability_roce"] = {"value": roce, "score": _lin(roce, 0.0, 0.20), "weight": 0.15, "rule": "3y avg ROCE: 0%→0, 20%→100"}
    g = ratios["revenue_growth"].dropna().iloc[-5:]
    cons = float((g > 0).mean()) if len(g) >= 3 else None
    comps["growth_consistency"] = {"value": cons, "score": None if cons is None else cons * 100, "weight": 0.15,
                                   "rule": "share of last ≤5 years with revenue growth > 0 (needs ≥3)"}
    if not is_financial:
        de = ratios["debt_to_equity"].iloc[-1]
        comps["leverage"] = {"value": de, "score": _lin(de, 2.0, 0.3), "weight": 0.15, "rule": "latest D/E: 2.0→0, 0.3→100"}
        ic = ratios["interest_coverage"].iloc[-1]
        comps["interest_cover"] = {"value": ic, "score": _lin(ic, 1.5, 8.0), "weight": 0.10, "rule": "EBIT/interest: 1.5→0, 8→100"}
        cfo, pat = fin["cfo"].iloc[-3:], fin["pat"].iloc[-3:]
        cc = None if cfo.isna().any() or pat.isna().any() or pat.sum() <= 0 else float(cfo.sum() / pat.sum())
        comps["cash_quality"] = {"value": cc, "score": _lin(cc, 0.3, 0.9), "weight": 0.15, "rule": "3y CFO/PAT: 0.3→0, 0.9→100"}
        m = ratios["ebitda_margin"].dropna().iloc[-5:]
        sd = float(m.std()) if len(m) >= 3 else None
        comps["margin_stability"] = {"value": sd, "score": _lin(sd, 0.10, 0.02), "weight": 0.10, "rule": "st.dev of EBITDA margin: 10pp→0, 2pp→100"}
    else:
        pm = _mean(list(last3["pat_margin"]))
        comps["net_margin"] = {"value": pm, "score": _lin(pm, 0.0, 0.25), "weight": 0.15, "rule": "3y avg PAT/revenue: 0→0, 25%→100"}
    total_w = sum(c["weight"] for c in comps.values())
    have = {k: c for k, c in comps.items() if c["score"] is not None}
    got_w = sum(c["weight"] for c in have.values())
    score = sum(c["score"] * c["weight"] for c in have.values()) / got_w if got_w else None
    notes = []
    if is_financial:
        notes.append("Financial-sector company: leverage, EBITDA and FCF tests skipped; asset-quality data (GNPA, NIM, CASA) is not yet modelled.")
    return {"score": score, "coverage": got_w / total_w if total_w else 0.0, "components": comps, "notes": notes}
