"""Investment research score: six sector-aware factors, each 0-100 or None (no evidence).
Missing factors are NOT filled in — their weight is reported as missing evidence, and low coverage forces the
classification 'Insufficient evidence'."""
from __future__ import annotations

import math

import numpy as np

from ..common.core import settings
from ..financial_engine.quality import _lin, _mean


def growth_factor(growth: dict, fcst_eps_cagr: float | None) -> tuple[float | None, dict]:
    parts = {"hist_revenue_cagr_3y": growth.get("revenue_cagr_3y"), "hist_pat_cagr_3y": growth.get("pat_cagr_3y"),
             "base_case_eps_cagr_5y": fcst_eps_cagr}
    scores = [_lin(v, 0.0, 0.20) for v in parts.values()]
    return _mean(scores), parts


def trend_factor(trends) -> tuple[float | None, dict]:
    if trends is None or trends.empty:
        return None, {"links": 0}
    sign = trends["impact"].map({"positive": 1.0, "negative": -1.0}).fillna(0.0)
    conf = trends["confidence"].astype(float)
    net = float((sign * conf).sum() / conf.sum()) if conf.sum() else 0.0
    strength = min(1.0, float(conf.sum()))
    return 50 + 50 * net * strength, {"links": len(trends), "net_direction": net, "evidence_strength": strength}


def management_factor(plans, n_docs: int, restatements: int, n_years: int, point_in_time: bool) -> tuple[float | None, dict]:
    if n_docs == 0:
        return None, {"note": "no company documents imported"}
    parts = {}
    if plans is not None and not plans.empty and not point_in_time:
        done = int(plans["status"].isin(["Completed", "Met guidance"]).sum())
        due = int(plans["status"].isin(["Due - verify", "Missed guidance"]).sum())
        parts["promises_kept"], parts["promises_missed_or_unverified"] = done, due
        parts["delivery_score"] = None if done + due == 0 else 100 * done / (done + due)
    parts["restatement_score"] = (_lin(restatements, 3, 0) if n_years >= 3 else None)
    parts["restatements"] = restatements
    parts["commitments_disclosed"] = 0 if plans is None else int((plans["category"] != "risk").sum())
    disclosure = None if plans is None else _lin(parts["commitments_disclosed"], 0, 8)
    parts["disclosure_score"] = disclosure
    return _mean([parts.get("delivery_score"), parts["restatement_score"], disclosure]), parts


def valuation_factor(price: float | None, estimates: dict[str, float | None]) -> tuple[float | None, dict]:
    vals = [max(v, 0.0) for v in estimates.values() if v is not None and not math.isnan(v)]  # negative equity value -> worth 0
    if price is None or not vals:
        return None, {"note": "no price or no intrinsic value estimate", "estimates": estimates}
    fair = float(np.median(vals))
    upside = fair / price - 1
    return _lin(upside, -0.30, 0.30), {"fair_value_median": fair, "price": price, "upside": upside, "estimates": estimates}


def risk_factor(ratios, fin, price_vol: float | None, is_financial: bool) -> tuple[float | None, dict]:
    parts = {}
    if not ratios.empty and not is_financial:
        parts["debt_to_equity"] = ratios["debt_to_equity"].iloc[-1]
        parts["interest_coverage"] = ratios["interest_coverage"].iloc[-1]
    pat = fin["pat"].dropna().iloc[-5:] if "pat" in fin else []
    parts["loss_years_last5"] = int((pat < 0).sum()) if len(pat) >= 3 else None
    parts["price_volatility_1y"] = price_vol
    scores = [
        _lin(parts.get("debt_to_equity"), 2.0, 0.3),
        _lin(parts.get("interest_coverage"), 1.5, 8.0),
        None if parts["loss_years_last5"] is None else _lin(parts["loss_years_last5"], 2, 0),
        _lin(price_vol, 0.60, 0.20),
    ]
    return _mean(scores), parts


def combine(factors: dict[str, float | None]) -> dict:
    s = settings()["scoring"]
    w = s["weights"]
    have = {k: v for k, v in factors.items() if v is not None}
    coverage = sum(w[k] for k in have)
    total = sum(v * w[k] for k, v in have.items()) / coverage if coverage else None
    return {"total": total, "coverage": coverage, "weights": w, "missing": [k for k in factors if factors[k] is None]}


def classify(f: dict[str, float | None], combined: dict, n_years: int) -> tuple[str, list[str], list[str]]:
    s = settings()["scoring"]
    reasons = []
    if n_years < s["min_annual_periods"]:
        reasons.append(f"only {n_years} annual periods (< {s['min_annual_periods']})")
    if combined["coverage"] < s["min_evidence_coverage"]:
        reasons.append(f"evidence covers {combined['coverage']:.0%} of the score weight (< {s['min_evidence_coverage']:.0%}); missing: "
                       + ", ".join(combined["missing"]))
    if f.get("financial_health") is None:
        reasons.append("financial health could not be scored")
    if reasons:
        return "Insufficient evidence", ["Insufficient evidence"], reasons
    labels = []
    g = lambda k: f.get(k)  # noqa: E731
    if g("risk") is not None and g("risk") < 35:
        labels.append("High risk")
    if g("valuation") is not None and g("valuation") < 30:
        labels.append("Overvalued")
    if g("financial_health") >= 70 and (g("risk") or 50) >= 50:
        labels.append("Strong fundamentals")
    if g("growth") is not None and g("growth") >= 65 and g("financial_health") >= 50:
        labels.append("Growth opportunity")
    if g("valuation") is not None and g("valuation") >= 70 and g("financial_health") >= 55:
        labels.append("Attractive valuation")
    priority = ["High risk", "Overvalued", "Attractive valuation", "Growth opportunity", "Strong fundamentals"]
    primary = next((p for p in priority if p in labels), "Watchlist")
    return primary, labels or ["Watchlist"], []
