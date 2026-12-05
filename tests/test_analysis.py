
import pandas as pd
import pytest

from src.common.core import cagr
from src.financial_engine.quality import quality_score
from src.financial_engine.ratios import compute_period_ratios, growth_rates
from src.forecasting_engine.forecast import run_forecast
from src.forecasting_engine.valuation import dcf, justified_pb
from src.intelligence_engine import scoring



def _fin(rows):
    df = pd.DataFrame(rows).set_index("period_end")
    df.index = pd.to_datetime(df.index)
    for c in ("revenue", "ebitda", "depreciation", "interest", "other_income", "pbt", "tax", "pat", "eps", "total_debt", "cash", "cfo",
              "capex", "total_equity", "shares_outstanding"):
        if c not in df:
            df[c] = float("nan")
    return df.astype(float)


HAND = _fin([
    {"period_end": "2024-03-31", "revenue": 1000, "ebitda": 200, "pbt": 120, "interest": 30, "pat": 90, "total_debt": 400,
     "cash": 50, "cfo": 110, "capex": 60, "total_equity": 800},
    {"period_end": "2025-03-31", "revenue": 1100, "ebitda": 231, "pbt": 140, "interest": 28, "pat": 105, "total_debt": 380,
     "cash": 70, "cfo": 120, "capex": -70, "total_equity": 900},
])


def test_ratios_match_hand_calculation():
    r = compute_period_ratios(HAND).loc["2025-03-31"]
    assert r["ebitda_margin"] == pytest.approx(0.21)
    assert r["pat_margin"] == pytest.approx(105 / 1100)
    assert r["debt_to_equity"] == pytest.approx(380 / 900)
    assert r["net_debt"] == pytest.approx(310)
    assert r["interest_coverage"] == pytest.approx(168 / 28)                     # EBIT = PBT + interest
    assert r["free_cash_flow"] == pytest.approx(50)                              # capex sign-agnostic
    assert r["roe"] == pytest.approx(105 / 850)                                  # average equity
    assert r["roce"] == pytest.approx(168 / ((900 + 380 + 800 + 400) / 2))       # average capital employed
    assert r["cash_conversion"] == pytest.approx(120 / 105)
    assert r["revenue_growth"] == pytest.approx(0.10)


def test_missing_inputs_are_named_not_zeroed():
    f = HAND.copy()
    f.loc["2025-03-31", "cfo"] = float("nan")
    r = compute_period_ratios(f).loc["2025-03-31"]
    assert pd.isna(r["free_cash_flow"]) and "cfo" in r["missing_inputs"]


def test_financial_sector_skips_leverage_metrics():
    r = compute_period_ratios(HAND, is_financial=True).loc["2025-03-31"]
    assert r["debt_to_equity"] is None and "not meaningful" in r["missing_inputs"]
    q_ = quality_score(HAND, compute_period_ratios(HAND, True), True)
    assert "leverage" not in q_["components"] and q_["notes"]


def test_cagr_undefined_from_losses_and_across_fye_change():
    assert cagr(-10, 50, 3) is None and cagr(100, 133.1, 3) == pytest.approx(0.10)
    f = _fin([{"period_end": d, "revenue": v} for d, v in [("2021-03-31", 100), ("2022-03-31", 110), ("2023-03-31", 121), ("2024-12-31", 140)]])
    assert growth_rates(f)["revenue_cagr_3y"] is None


def test_dcf_matches_closed_form():
    proj = pd.DataFrame({"free_cash_flow": [100.0] * 5})
    r = dcf(proj, net_debt=200, shares=10, wacc=0.10, g=0.0)
    annuity = sum(100 / 1.1 ** t for t in range(1, 6))
    tv = 100 / 0.10 / 1.1 ** 5
    assert r["ev"] == pytest.approx(annuity + tv)              # = 1000 for a flat perpetuity
    assert r["per_share"] == pytest.approx((1000 - 200) / 10)
    assert dcf(proj, 0, 10, 0.05, 0.05) is None               # WACC must exceed g


def test_justified_pb():
    r = justified_pb(0.18, 100.0)
    assert r["justified_pb"] == pytest.approx((0.18 - 0.05) / (0.13 - 0.05))


def test_forecast_separates_guidance_and_scenarios():
    f = _fin([{"period_end": f"{y}-03-31", "revenue": 1000 * 1.1 ** i, "ebitda": 200 * 1.1 ** i, "depreciation": 40 * 1.1 ** i, "interest": 20,
               "pbt": 150 * 1.1 ** i, "tax": 37.5 * 1.1 ** i, "pat": 112.5 * 1.1 ** i, "capex": 60 * 1.1 ** i, "total_debt": 300, "cash": 50,
               "total_equity": 800 + 50 * i, "shares_outstanding": 10} for i, y in enumerate(range(2020, 2026))])
    a, scen = run_forecast(f, {"value": 0.20, "source": "AR p.4"}, False)
    assert a["start_growth"]["value"] == pytest.approx(0.10, abs=1e-6) and "history" in a["start_growth"]["basis"]
    assert scen["base"]["revenue_growth"].iloc[0] == pytest.approx(0.20)        # guidance used in base years 1-2
    assert scen["bear"]["revenue"].iloc[-1] < scen["base"]["revenue"].iloc[-1] < scen["bull"]["revenue"].iloc[-1]
    assert list(scen["base"]["fiscal_year"]) == ["FY2026", "FY2027", "FY2028", "FY2029", "FY2030"]


def test_insufficient_evidence_rule():
    f = {"financial_health": 80, "growth": 70, "trends": None, "management": None, "valuation": None, "risk": 60}
    comb = scoring.combine(f)
    assert comb["coverage"] == pytest.approx(0.55)
    cls, labels, reasons = scoring.classify(f, comb, 6)
    assert cls == "Insufficient evidence" and "missing" in reasons[0]
    full = {"financial_health": 80, "growth": 70, "trends": 60, "management": 60, "valuation": 80, "risk": 70}
    cls2, labels2, _ = scoring.classify(full, scoring.combine(full), 6)
    assert cls2 == "Attractive valuation" and "Strong fundamentals" in labels2
    cls3, _, _ = scoring.classify(full, scoring.combine(full), 2)
    assert cls3 == "Insufficient evidence"


def test_negative_equity_value_counts_as_overvalued():
    v, d = scoring.valuation_factor(100.0, {"dcf_base": -20.0})
    assert v == 0 and d["upside"] == -1


def test_zero_revenue_company_is_not_forecast():
    """Shell / holding companies with zero revenue used to crash analyse-all (ZeroDivisionError)."""
    shell = _fin([{"period_end": f"{y}-03-31", "revenue": 0.0, "ebitda": -2.0, "pbt": -1.5, "pat": -1.5, "total_equity": 50.0}
                  for y in (2023, 2024, 2025)])
    with pytest.raises(ValueError, match="zero or negative"):
        run_forecast(shell, None, False)
