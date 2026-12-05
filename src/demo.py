"""Fictional demo dataset so every engine can be exercised offline before real data is downloaded.
All companies, numbers, documents and trends are invented and labelled DEMO / fictional."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .common.core import ROOT

DEMO_RAW = ROOT / "data" / "demo_raw"

# symbol, name, industry, base revenue (₹ cr, FY2020), growth, ebitda margin, D/E, quality drift for price
COMPANIES = [
    ("DEMOPOWER", "Demo Power Generation Ltd", "Power generation", 8000, 0.11, 0.32, 1.1, 0.10),
    ("DEMOSOLAR", "Demo Solar Energy Ltd", "Renewable energy", 2500, 0.24, 0.28, 1.4, 0.18),
    ("DEMOGRID", "Demo Grid Transmission Ltd", "Power generation", 5200, 0.07, 0.40, 1.6, 0.04),
    ("DEMOCHIP", "Demo Semiconductor Ltd", "Semiconductors", 1800, 0.20, 0.18, 0.2, 0.15),
    ("DEMOPHARMA", "Demo Pharma Ltd", "Pharmaceuticals", 6000, 0.12, 0.24, 0.1, 0.12),
    ("DEMOHOSP", "Demo Hospitals Ltd", "Healthcare", 3000, 0.16, 0.21, 0.5, 0.14),
    ("DEMOSTEEL", "Demo Steel Ltd", "Metals and mining", 20000, 0.05, 0.15, 0.9, 0.02),
    ("DEMOBANK", "Demo Bank Ltd", "Banks", 15000, 0.14, None, None, 0.08),
    ("DEMONBFC", "Demo Finance Ltd", "Financial services", 4000, 0.18, None, None, 0.10),
    ("DEMODEF", "Demo Defence Systems Ltd", "Defence", 2200, 0.19, 0.22, 0.05, 0.20),
    ("DEMOINFRA", "Demo Infra Projects Ltd", "Infrastructure", 9000, 0.09, 0.12, 1.3, 0.03),
    ("DEMODATA", "Demo Datacentre Ltd", "Data centres", 1500, 0.26, 0.38, 0.8, 0.16),
]


def isin(n: int) -> str:
    return f"INE{n:03d}Z01{n:03d}"


def build(dest: Path = DEMO_RAW, seed: int = 7) -> Path:
    rng = np.random.default_rng(seed)
    for sub in ("nse", "prices", "financials", "global_trends", "company_reports"):
        (dest / sub).mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- security masters (v1, then v2 a year later)
    rows = [{"SYMBOL": s, "NAME OF COMPANY": f"{n} (fictional)", " SERIES": "EQ", " DATE OF LISTING": "15-JAN-2010",
             " PAID UP VALUE": 10, " MARKET LOT": 1, " ISIN NUMBER": isin(i + 1), " FACE VALUE": 10}
            for i, (s, n, *_rest) in enumerate(COMPANIES)]
    extras = [
        {"SYMBOL": "DEMOSMALL", "NAME OF COMPANY": "Demo Small Caps Ltd (fictional)", " SERIES": "BE", " DATE OF LISTING": "01-JUN-2018",
         " PAID UP VALUE": 10, " MARKET LOT": 1, " ISIN NUMBER": isin(50), " FACE VALUE": 10},
        {"SYMBOL": "DEMOETF", "NAME OF COMPANY": "Demo Nifty ETF (fictional)", " SERIES": "EQ", " DATE OF LISTING": "01-JUN-2018",
         " PAID UP VALUE": 10, " MARKET LOT": 1, " ISIN NUMBER": "INF000Z01001", " FACE VALUE": 10},
        {"SYMBOL": "DEMONCD", "NAME OF COMPANY": "Demo Power NCD 2029 (fictional)", " SERIES": "N1", " DATE OF LISTING": "01-JUN-2019",
         " PAID UP VALUE": 1000, " MARKET LOT": 1, " ISIN NUMBER": "INE001Z07017", " FACE VALUE": 1000},
    ]
    v1 = pd.DataFrame(rows + extras + [rows[0]])  # last row = duplicate ISIN on purpose
    v1.to_csv(dest / "nse" / "EQUITY_L_2025-01-01.csv", index=False)
    v2 = pd.DataFrame(rows + extras[1:])
    v2.loc[v2["SYMBOL"] == "DEMODATA", "SYMBOL"] = "DEMODC"                     # symbol change
    v2.loc[v2["SYMBOL"] == "DEMOSTEEL", " ISIN NUMBER"] = "INE007Z01999"       # ISIN change after a stock split
    v2 = pd.concat([v2, pd.DataFrame([{"SYMBOL": "DEMONEW", "NAME OF COMPANY": "Demo New Listing Ltd (fictional)", " SERIES": "EQ",
                                       " DATE OF LISTING": "10-OCT-2026", " PAID UP VALUE": 10, " MARKET LOT": 1,
                                       " ISIN NUMBER": isin(60), " FACE VALUE": 10}])])
    v2.to_csv(dest / "nse" / "EQUITY_L_2026-11-28.csv", index=False)  # DEMOSMALL dropped -> inactive
    pd.DataFrame([{"SYMBOL": "DEMOSME", "NAME_OF_COMPANY": "Demo SME Tech Ltd (fictional)", "SERIES": "SM", "DATE_OF_LISTING": "05-MAR-2023",
                   "PAIDUP_VALUE": 10, "MARKET_LOT": 1200, "ISIN_NUMBER": isin(70), "FACE_VALUE": 10}]).to_csv(dest / "nse" / "SME_EQUITY_L_2026-11-28.csv", index=False)
    pd.DataFrame([{"Company Name": n, "Industry": ind, "Symbol": s, "Series": "EQ", "ISIN Code": isin(i + 1)}
                  for i, (s, n, ind, *_r) in enumerate(COMPANIES)]).to_csv(dest / "nse" / "ind_demo_sector_list.csv", index=False)

    # ---------------------------------------------------------------- financials FY2020..FY2026 (+ quarters)
    fin_rows, q_rows = [], []
    eps_path: dict[str, dict[int, float]] = {}
    years = list(range(2020, 2027))
    for i, (s, n, ind, rev0, g, m, de, _drift) in enumerate(COMPANIES):
        bank = m is None
        shares = float(rng.integers(50, 600))  # crore
        equity = rev0 * (1.6 if bank else 0.9)
        rev = rev0
        n_years = years if s != "DEMODEF" else years[-2:]  # DEMODEF: only 2 years -> insufficient evidence
        for y in n_years:
            rev = rev * (1 + g + rng.normal(0, 0.04)) if y > n_years[0] else rev
            if bank:
                pat = rev * (0.18 + rng.normal(0, 0.015))
                row = dict(revenue=rev, pat=pat, pbt=pat / 0.75, tax=pat / 0.75 - pat, interest=None, ebitda=None, depreciation=rev * 0.01,
                           other_income=rev * 0.05, total_debt=None, cash=rev * 0.4, cfo=None, capex=rev * 0.01)
            else:
                margin = m + rng.normal(0, 0.012)
                ebitda = rev * margin
                dep = rev * 0.04
                debt = equity * de
                interest = debt * 0.085
                oi = rev * 0.01
                pbt = ebitda - dep - interest + oi
                tax = max(pbt, 0) * 0.25
                pat = pbt - tax
                row = dict(revenue=rev, ebitda=ebitda, depreciation=dep, interest=interest, other_income=oi, pbt=pbt, tax=tax, pat=pat,
                           total_debt=debt, cash=rev * 0.06, cfo=(pat + dep) * (0.85 + rng.normal(0, 0.08)), capex=rev * (0.09 if g > 0.15 else 0.05))
            equity += row["pat"] * 0.7
            row.update(total_equity=equity, shares_outstanding=shares, eps=row["pat"] / shares)
            eps_path.setdefault(s, {})[y] = row["eps"]
            if s == "DEMOINFRA" and y == 2026:
                row["capex"] = None  # missing value stays missing
            fin_rows.append({"symbol": s, "basis": "consolidated", "period_type": "annual", "period_end": f"{y}-03-31", **row})
        # last 6 quarters for TTM
        for qe in pd.date_range("2025-06-30", periods=6, freq="QE-DEC"):
            if qe > pd.Timestamp("2026-09-30"):
                break
            qr = rev / 4 * (1 + rng.normal(0.02, 0.02))
            q_rows.append({"symbol": s, "basis": "consolidated", "period_type": "quarterly", "period_end": qe.date().isoformat(),
                           "revenue": qr, "ebitda": None if bank else qr * m, "pat": qr * (0.18 if bank else m * 0.5)})
    # one standalone series kept separate on purpose
    fin_rows.append({"symbol": "DEMOPOWER", "basis": "standalone", "period_type": "annual", "period_end": "2026-03-31",
                     "revenue": 9000.0, "pat": 900.0, "total_equity": 7000.0})
    pd.DataFrame(fin_rows).to_csv(dest / "financials" / "demo_financials_annual.csv", index=False)
    pd.DataFrame(q_rows).to_csv(dest / "financials" / "demo_financials_quarterly.csv", index=False)
    # a later file restating DEMOPHARMA FY2025 PAT
    pharma25 = next(r for r in fin_rows if r["symbol"] == "DEMOPHARMA" and r["period_end"] == "2025-03-31")
    pd.DataFrame([{"symbol": "DEMOPHARMA", "basis": "consolidated", "period_type": "annual", "period_end": "2025-03-31",
                   "metric": "pat", "value": round(pharma25["pat"] * 0.93, 2), "reported_on": "2026-05-20"}]
                 ).to_csv(dest / "financials" / "zz_demo_restatement.csv", index=False)

    # ---------------------------------------------------------------- prices (UDiFF) + NIFTY
    dates = pd.bdate_range("2022-01-03", "2026-11-30")
    nifty = 17000 * np.exp(np.cumsum(rng.normal(0.11 / 252, 0.012, len(dates))))
    pd.DataFrame({"Date": dates.strftime("%d-%b-%Y"), "Close": nifty.round(2)}).to_csv(dest / "prices" / "NIFTY50_demo.csv", index=False)
    recs = []
    pe_mult = [14, 30, 12, 45, 24, 38, 8, 16, 22, 55, 18, 60]
    for i, (s, n, ind, rev0, g, m, de, drift) in enumerate(COMPANIES):
        # price = P/E multiple x interpolated EPS x a mean-reverting sentiment term (so valuations differ realistically)
        ep = eps_path[s]
        fy_ends = pd.to_datetime([f"{y}-03-31" for y in sorted(ep)])
        eps_daily = np.interp(dates.values.astype("int64"), fy_ends.values.astype("int64"), [ep[y] for y in sorted(ep)])
        eps_daily = np.maximum(eps_daily, 0.25 * max(ep.values()))  # loss years: price on depressed but positive earnings
        dev = np.zeros(len(dates))
        shocks = rng.normal(0, 0.017, len(dates))
        for t in range(1, len(dates)):
            dev[t] = 0.996 * dev[t - 1] + shocks[t]
        px = pe_mult[i] * eps_daily * np.exp(dev)
        sym_series = np.where(dates >= pd.Timestamp("2026-11-28"), "DEMODC", s) if s == "DEMODATA" else np.full(len(dates), s)
        isin_series = np.where(dates >= pd.Timestamp("2026-11-28"), "INE007Z01999", isin(i + 1)) if s == "DEMOSTEEL" else np.full(len(dates), isin(i + 1))
        for d, p, sy, isn in zip(dates, px, sym_series, isin_series):
            recs.append((d.date().isoformat(), "CM", "STK", isn, sy, "EQ", round(p * 0.995, 2), round(p * 1.01, 2), round(p * 0.985, 2),
                         round(p, 2), round(p, 2), int(rng.integers(1e4, 1e6))))
    udiff = pd.DataFrame(recs, columns=["TradDt", "Sgmt", "FinInstrmTp", "ISIN", "TckrSymb", "SctySrs", "OpnPric", "HghPric", "LwPric",
                                        "ClsPric", "LastPric", "TtlTradgVol"])
    udiff["TtlTrfVal"] = (udiff["ClsPric"] * udiff["TtlTradgVol"]).round(2)
    udiff.to_csv(dest / "prices" / "BhavCopy_NSE_CM_demo_2022_2026.csv", index=False)

    # ---------------------------------------------------------------- trends (fictional examples)
    pd.DataFrame([
        dict(trend_id="DEMO-T1", title="Utility-scale solar build-out accelerates (fictional example)", industry="Renewable energy",
             direction="up", description="Example trend for the demo.", keywords="solar;renewable;green hydrogen",
             affected_industries="Renewable energy;Power generation", impact_hint="positive", evidence="Fictional demo evidence",
             source="Demo dataset (fictional) — replace with IEA / MNRE source", source_date="2026-06-30", confidence=0.6),
        dict(trend_id="DEMO-T2", title="Domestic chip packaging incentives (fictional example)", industry="Semiconductors", direction="up",
             description="Example.", keywords="semiconductor;packaging;OSAT", affected_industries="Semiconductors", impact_hint="positive",
             evidence="Fictional", source="Demo dataset (fictional)", source_date="2026-03-31", confidence=0.5),
        dict(trend_id="DEMO-T3", title="Defence indigenisation orders (fictional example)", industry="Defence", direction="up",
             description="Example.", keywords="defence;indigenisation;order book", affected_industries="Defence;Aerospace",
             impact_hint="positive", evidence="Fictional", source="Demo dataset (fictional)", source_date="2026-02-01", confidence=0.6),
        dict(trend_id="DEMO-T4", title="Global steel oversupply (fictional example)", industry="Metals and mining", direction="down",
             description="Example.", keywords="steel;oversupply;imports", affected_industries="Metals and mining", impact_hint="negative",
             evidence="Fictional", source="Demo dataset (fictional)", source_date="2026-05-15", confidence=0.5),
        dict(trend_id="DEMO-T5", title="AI workloads lift data-centre demand (fictional example)", industry="Data centres", direction="up",
             description="Example.", keywords="data centre;AI;hyperscale", affected_industries="Data centres", impact_hint="positive",
             evidence="Fictional", source="Demo dataset (fictional)", source_date="2026-04-01", confidence=0.6),
    ]).to_csv(dest / "global_trends" / "demo_trends.csv", index=False)

    # ---------------------------------------------------------------- PDFs
    _pdf(dest / "company_reports" / "DEMOPOWER" / "annual_report_2024-08-15_Annual_Report_FY2024.pdf", [
        "DEMO POWER GENERATION LTD — ANNUAL REPORT FY2024 (FICTIONAL)\n\nChairman's message\nFY2024 was a year of steady execution.",
        "Management Discussion and Analysis\n\nWe plan to invest Rs 2,500 crore to commission a 600 MW solar power plant at Jaisalmer, Rajasthan by FY2026. "
        "The company will also enter the Middle East market by FY2025 through a joint venture. "
        "For FY2025 we expect revenue growth of 12-14% driven by new capacity.",
        "Risk management\n\nDelay in land acquisition and regulatory approvals is a key risk to project timelines. "
        "Volatility in imported coal prices may put pressure on margins.",
    ])
    _pdf(dest / "company_reports" / "DEMOPOWER" / "annual_report_2025-08-20_Annual_Report_FY2025.pdf", [
        "DEMO POWER GENERATION LTD — ANNUAL REPORT FY2025 (FICTIONAL)",
        "Operational highlights\n\nThe 600 MW Jaisalmer solar power plant in Rajasthan was commissioned in March 2025, ahead of schedule. "
        "We plan a capex of Rs 4,000 crore over FY2026-FY2028 for 1 GW of solar and battery storage capacity. "
        "For FY2027 we expect revenue growth of 14-16%, supported by green hydrogen pilots.",
        "Outlook\n\nThe company aims to add 1 GW of renewable capacity by FY2028 and will expand its transmission network.",
    ])
    _pdf(dest / "company_reports" / "DEMOPHARMA" / "investor_presentation_2026-05-25_Q4FY26_Investor_Presentation.pdf", [
        "DEMO PHARMA LTD — Q4 FY2026 INVESTOR PRESENTATION (FICTIONAL)",
        "Strategy\n\nWe will launch 12 new products in the US generics market by FY2028. "
        "We plan to invest Rs 800 crore in a new injectables facility at Hyderabad to be commissioned by FY2027. "
        "We target revenue growth of 11-13% in FY2027.",
        "Risks\n\nUS FDA regulatory observations at the oral solids plant remain a risk. Pricing pressure in US generics continues.",
    ])
    _pdf(dest / "company_reports" / "DEMODEF" / "annual_report_2026-08-10_Annual_Report_FY2026.pdf", [
        "DEMO DEFENCE SYSTEMS LTD — ANNUAL REPORT FY2026 (FICTIONAL)",
        "Order book\n\nThe order book stands at Rs 9,600 crore, and we expect order inflow of Rs 4,000 crore in FY2027 from indigenisation programmes. "
        "The company will set up a new radar facility at Bengaluru by FY2028.",
    ])
    return dest


def _pdf(file: Path, pages: list[str]) -> None:
    import pymupdf
    file.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 545, 800), text, fontsize=11)
    doc.save(file)
    doc.close()
