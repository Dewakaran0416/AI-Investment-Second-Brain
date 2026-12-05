"""Phase 10 — does the research system actually work?
- forecast accuracy: stored base-case estimates vs actuals imported later (APE by metric and horizon);
- score backtest: forward return of each scored company vs the benchmark, net of costs, grouped by classification;
- completeness: how much of the universe has enough data to analyse.
Every output carries the caveats that apply to it."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..common.core import fy_of_date, q, settings
from ..data_engine.prices import price_series

CAVEATS = [
    "Survivorship bias: companies delisted before your master file was downloaded are absent unless you imported older masters.",
    "Restated figures: imported financials are the latest restated values, not always the numbers first reported.",
    "Corporate actions: bhavcopy prices are unadjusted; windows containing a >40% one-day drop (likely split/bonus) are excluded.",
    "Small samples: fewer than ~30 scored observations per class say almost nothing.",
    "Past results do not establish future returns.",
]


def forecast_accuracy(conn) -> tuple[pd.DataFrame, pd.DataFrame]:
    f = q(conn, "SELECT f.company_id, c.current_symbol AS symbol, f.as_of, f.fiscal_year, f.metric, f.value AS forecast"
                " FROM forecasts f JOIN companies c ON c.company_id=f.company_id WHERE f.scenario='base' AND f.metric IN ('revenue','pat','eps')")
    if f.empty:
        return pd.DataFrame(), pd.DataFrame()
    f = f.drop_duplicates(["company_id", "as_of", "fiscal_year", "metric"], keep="last")
    a = q(conn, "SELECT company_id, fiscal_label AS fiscal_year, metric, value AS actual FROM financial_results"
                " WHERE period_type='annual' AND is_current=1 AND metric IN ('revenue','pat','eps') AND value IS NOT NULL")
    m = f.merge(a, on=["company_id", "fiscal_year", "metric"])
    if m.empty:
        return m, pd.DataFrame()
    m["horizon_years"] = m["fiscal_year"].str.extract(r"(\d{4})").astype(int)[0] - m["as_of"].map(fy_of_date)
    m["ape"] = (m["forecast"] - m["actual"]).abs() / m["actual"].abs().replace(0, np.nan)
    m["bias"] = np.sign(m["forecast"] - m["actual"])
    summary = (m.groupby(["metric", "horizon_years"]).agg(n=("ape", "size"), mape=("ape", "mean"), median_ape=("ape", "median"),
                                                          over_forecast_share=("bias", lambda s: float((s > 0).mean())))
               .reset_index())
    return m, summary


def score_backtest(conn, horizon_days: int | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    v = settings()["validation"]
    horizon_days = horizon_days or v["horizons_days"][-1]
    cost = v["transaction_cost_pct"]
    s = q(conn, "SELECT s.company_id, c.current_symbol AS symbol, s.as_of, s.classification, s.total, s.evidence_coverage, s.price_at_score"
                " FROM investment_scores s JOIN companies c ON c.company_id=s.company_id WHERE s.price_at_score IS NOT NULL")
    if s.empty:
        return pd.DataFrame(), pd.DataFrame()
    s = s.drop_duplicates(["company_id", "as_of"], keep="last")
    bench = q(conn, "SELECT trade_date, close FROM index_prices WHERE index_name=? ORDER BY trade_date", (v["benchmark"],))
    bser = pd.Series(bench["close"].values, index=pd.to_datetime(bench["trade_date"])) if not bench.empty else None
    rows = []
    for r in s.itertuples():
        start = pd.Timestamp(r.as_of)
        px = price_series(conn, r.company_id, start.date().isoformat())
        px = px[px.index >= start]
        if len(px) <= horizon_days:
            continue
        window = px.iloc[: horizon_days + 1]
        if (window.pct_change().dropna() < -0.40).any():
            continue  # a >40% one-day drop in unadjusted bhavcopy prices is almost always a split/bonus, not a return
        p0, p1 = px.iloc[0], px.iloc[horizon_days]
        end_date = px.index[horizon_days]
        ret = p1 / p0 - 1 - cost
        b = None
        if bser is not None:
            b0, b1 = bser[bser.index >= start], bser[bser.index >= end_date]
            if len(b0) and len(b1):
                b = b1.iloc[0] / b0.iloc[0] - 1
        rows.append({"symbol": r.symbol, "as_of": r.as_of, "classification": r.classification, "score": r.total,
                     "fwd_return_net": ret, "benchmark_return": b, "excess": None if b is None else ret - b})
    obs = pd.DataFrame(rows)
    if obs.empty:
        return obs, pd.DataFrame()
    grp = (obs.groupby("classification").agg(n=("fwd_return_net", "size"), mean_return=("fwd_return_net", "mean"),
                                             mean_excess=("excess", "mean"), hit_rate_vs_benchmark=("excess", lambda x: float((x > 0).mean())))
           .reset_index().sort_values("mean_excess", ascending=False))
    if obs["score"].notna().sum() >= 10:
        grp.attrs["rank_correlation_score_vs_excess"] = float(obs[["score", "excess"]].corr(method="spearman").iloc[0, 1])
    return obs, grp


def completeness(conn) -> pd.DataFrame:
    return q(conn, """
      SELECT c.current_symbol AS symbol, c.segment, c.industry,
        (SELECT COUNT(DISTINCT period_end) FROM financial_results f WHERE f.company_id=c.company_id AND f.period_type='annual' AND f.is_current=1) AS annual_periods,
        (SELECT COUNT(DISTINCT period_end) FROM financial_results f WHERE f.company_id=c.company_id AND f.period_type='quarterly' AND f.is_current=1) AS quarters,
        (SELECT COUNT(*) FROM prices_daily p JOIN securities s ON s.isin=p.isin WHERE s.company_id=c.company_id) AS price_days,
        (SELECT COUNT(*) FROM company_documents d WHERE d.company_id=c.company_id) AS documents,
        (SELECT COUNT(*) FROM trend_company_mapping m WHERE m.company_id=c.company_id) AS trend_links
      FROM companies c WHERE c.status='active' ORDER BY annual_periods DESC, symbol""")
