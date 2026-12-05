import pytest
import pandas as pd

from src.common.core import company_row, fiscal_label, q, to_date
from src.data_engine.financials import import_financials, load_financials
from src.data_engine.master import import_master
from src.data_engine.prices import import_bhavcopy, read_bhavcopy

from .conftest import MASTER_HDR, master_row, write_csv


def _master_v1(tmp_path):
    return write_csv(tmp_path / "EQUITY_L_v1.csv", MASTER_HDR, [
        master_row("ALPHA", "Alpha Industries Limited", "INE001A01011"),
        master_row("BETA", "Beta Steel Ltd", "INE002A01012"),
        master_row("GAMMA", "Gamma Tech Ltd", "INE003A01013"),
        master_row("NIFTYBEES", "Some Nifty ETF", "INF204K01ZH0"),        # fund ISIN -> excluded
        master_row("ALPHANCD", "Alpha NCD 2030", "INE001A07015", "N1"),   # debt ISIN type 07 -> excluded
        master_row("ALPHA", "Alpha Industries Limited", "INE001A01011"),  # duplicate row
    ])


def test_master_initial_load_and_exclusions(conn, tmp_path):
    st = import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    assert st["equity"] == 3 and st["excluded"] == 2 and st["duplicates_in_file"] == 1
    assert st["new_listings"] == 0  # initial load is not reported as new listings
    reasons = dict(q(conn, "SELECT symbol, exclusion_reason FROM securities WHERE is_equity=0").values)
    assert "non-company ISIN" in reasons["NIFTYBEES"] and "not an equity share" in reasons["ALPHANCD"]


def test_master_identity_across_changes(conn, tmp_path):
    import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    alpha = company_row(conn, "ALPHA")["company_id"]
    beta = company_row(conn, "BETA")["company_id"]
    v2 = write_csv(tmp_path / "EQUITY_L_v2.csv", MASTER_HDR, [
        master_row("ALPHAIND", "Alpha Industries Limited", "INE001A01011"),   # symbol change
        master_row("BETA", "Beta Steel Ltd", "INE002A01099"),                 # ISIN change (split)
        master_row("DELTA", "Delta New Ltd", "INE004A01014"),                 # new listing; GAMMA missing
    ])
    st = import_master(conn, v2, "MAIN", as_of="2026-01-01")
    assert (st["symbol_changes"], st["isin_changes"], st["new_listings"], st["inactive"]) == (1, 1, 1, 1)
    assert company_row(conn, "ALPHAIND")["company_id"] == alpha
    assert company_row(conn, "ALPHA")["company_id"] == alpha            # old symbol still resolves via history
    assert company_row(conn, "BETA")["company_id"] == beta
    assert company_row(conn, "BETA")["current_isin"] == "INE002A01099"
    assert conn.execute("SELECT status FROM securities WHERE isin='INE002A01012'").fetchone()[0] == "superseded"
    assert company_row(conn, "GAMMA")["status"] == "inactive"
    hist = q(conn, "SELECT symbol, valid_from, valid_to FROM security_history WHERE isin='INE001A01011' ORDER BY id")
    assert list(hist["symbol"]) == ["ALPHA", "ALPHAIND"] and hist["valid_to"].iloc[0] == "2026-01-01" and pd.isna(hist["valid_to"].iloc[1])


def test_sme_to_main_migration_keeps_identity(conn, tmp_path):
    sme = write_csv(tmp_path / "SME_EQUITY_L.csv", ["SYMBOL", "NAME_OF_COMPANY", "SERIES", "ISIN_NUMBER"],
                    [["SMEX", "SME X Ltd", "SM", "INE009B01019"]])
    import_master(conn, sme, "SME", as_of="2025-01-01")
    cid = company_row(conn, "SMEX")["company_id"]
    main = write_csv(tmp_path / "EQUITY_L.csv", MASTER_HDR, [master_row("SMEX", "SME X Ltd", "INE009B01019")])
    import_master(conn, main, "MAIN", as_of="2026-01-01")
    assert company_row(conn, "SMEX")["company_id"] == cid and company_row(conn, "SMEX")["segment"] == "MAIN"


def test_dates_are_never_day_month_swapped():
    assert to_date("2026-03-04") == "2026-03-04"
    assert to_date("04-03-2026") == "2026-03-04"
    assert to_date("04-MAR-2026") == "2026-03-04"
    assert to_date("20260304") == "2026-03-04"
    assert fiscal_label("2026-03-31") == "FY2026" and fiscal_label("2025-12-31", "quarterly") == "Q3FY2026"
    assert fiscal_label("2025-12-31") == "FYE-Dec2025"


def _fin_csv(tmp_path, name, rows):
    return write_csv(tmp_path / name, ["symbol", "basis", "period_type", "period_end", "revenue", "pat", "total_equity"], rows)


def test_financials_missing_restatement_and_basis(conn, tmp_path):
    import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    f1 = _fin_csv(tmp_path, "f1.csv", [["ALPHA", "consolidated", "annual", "2024-03-31", 1000, 100, ""],
                                       ["ALPHA", "consolidated", "annual", "2025-03-31", 1200, 130, 900],
                                       ["ALPHA", "standalone", "annual", "2025-03-31", 800, 90, 700]])
    st = import_financials(conn, f1)
    assert st["missing_values"] == 1
    v = conn.execute("SELECT value FROM financial_results WHERE metric='total_equity' AND period_end='2024-03-31'").fetchone()[0]
    assert v is None                                              # blank -> NULL, never 0
    f2 = _fin_csv(tmp_path, "f2.csv", [["ALPHA", "consolidated", "annual", "2025-03-31", 1200, 125, ""]])
    st2 = import_financials(conn, f2)
    assert st2["restated"] == 1 and st2["kept_known"] == 1        # PAT restated; known equity not wiped by a blank
    r = q(conn, "SELECT old_value, new_value FROM restatements")
    assert (r["old_value"].iloc[0], r["new_value"].iloc[0]) == (130, 125)
    fin, basis = load_financials(conn, company_row(conn, "ALPHA")["company_id"])
    assert basis == "consolidated" and fin.loc["2025-03-31", "pat"] == 125 and fin.loc["2025-03-31", "revenue"] == 1200
    sfin, sb = load_financials(conn, company_row(conn, "ALPHA")["company_id"], basis="standalone")
    assert sb == "standalone" and sfin.loc["2025-03-31", "revenue"] == 800


def test_point_in_time_excludes_unpublished_results(conn, tmp_path):
    import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    import_financials(conn, _fin_csv(tmp_path, "f.csv", [["ALPHA", "consolidated", "annual", "2024-03-31", 1000, 100, 500],
                                                         ["ALPHA", "consolidated", "annual", "2025-03-31", 1200, 130, 600]]))
    cid = company_row(conn, "ALPHA")["company_id"]
    fin, _ = load_financials(conn, cid, as_of="2025-04-30")   # FY2025 results not public until ~60 days after March
    assert list(fin.index.strftime("%Y-%m-%d")) == ["2024-03-31"]


def test_fiscal_year_end_change_is_flagged(conn, tmp_path):
    import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    st = import_financials(conn, _fin_csv(tmp_path, "f.csv", [["BETA", "consolidated", "annual", "2023-12-31", 1000, 100, 500],
                                                              ["BETA", "consolidated", "annual", "2025-03-31", 1300, 130, 600]]))
    assert any("different months" in w for w in st["warnings"])


def test_bhavcopy_formats(conn, tmp_path):
    import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    legacy = write_csv(tmp_path / "cm01DEC2025bhav.csv",
                       ["SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE", "LAST", "PREVCLOSE", "TOTTRDQTY", "TOTTRDVAL", "TIMESTAMP", "TOTALTRADES", "ISIN"],
                       [["ALPHA", "EQ", 10, 11, 9, 10.5, 10.5, 10, 1000, 10500, "01-DEC-2025", 10, "INE001A01011"],
                        ["NIFTYBEES", "EQ", 1, 1, 1, 1, 1, 1, 1, 1, "01-DEC-2025", 1, "INF204K01ZH0"]])
    udiff = write_csv(tmp_path / "BhavCopy_NSE_CM_20251202.csv",
                      ["TradDt", "ISIN", "TckrSymb", "SctySrs", "OpnPric", "HghPric", "LwPric", "ClsPric", "PrvsClsgPric", "TtlTradgVol", "TtlTrfVal"],
                      [["2025-12-02", "INE001A01011", "ALPHA", "EQ", 10.5, 12, 10, 11.5, 10.5, 2000, 23000]])
    assert read_bhavcopy(legacy)["trade_date"].iloc[0] == "2025-12-01"
    assert import_bhavcopy(conn, legacy)["unmatched"] == 1          # ETF has no company
    import_bhavcopy(conn, udiff)
    closes = q(conn, "SELECT trade_date, close FROM prices_daily ORDER BY trade_date")
    assert list(closes["close"]) == [10.5, 11.5]


def test_screener_export_adapter(conn, tmp_path):
    """Synthetic workbook in the layout of Screener.in's 'Data Sheet' export."""
    import_master(conn, _master_v1(tmp_path), "MAIN", as_of="2025-01-01")
    d = [pd.Timestamp("2024-03-31"), pd.Timestamp("2025-03-31")]
    rows = [["COMPANY NAME", "ALPHA"], [], ["PROFIT & LOSS"], ["Report Date", *d], ["Sales", 1000, 1200], ["Raw Material Cost", 400, 450],
            ["Other Income", 10, 12], ["Depreciation", 40, 45], ["Interest", 20, 18], ["Profit before tax", 150, 190], ["Tax", 38, 48],
            ["Net profit", 112, 142], [], ["BALANCE SHEET"], ["Report Date", *d], ["Equity Share Capital", 50, 50], ["Reserves", 650, 760],
            ["Borrowings", 300, 280], ["Total", 1400, 1500], ["Cash & Bank", 60, 90], ["No. of Equity Shares", 500000000, 500000000],
            [], ["CASH FLOW:"], ["Report Date", *d], ["Cash from Operating Activity", 130, 160]]
    f = tmp_path / "ALPHA_consolidated.xlsx"
    pd.DataFrame(rows).to_excel(f, sheet_name="Data Sheet", header=False, index=False)
    st = import_financials(conn, f, symbol="ALPHA", basis="consolidated")
    assert st["inserted"] > 10
    fin, _ = load_financials(conn, company_row(conn, "ALPHA")["company_id"])
    r = fin.loc["2025-03-31"]
    assert r["revenue"] == 1200 and r["total_equity"] == 810 and r["total_debt"] == 280 and r["shares_outstanding"] == 50
    assert r["ebitda"] == 190 + 18 + 45 - 12 and r["eps"] == pytest.approx(142 / 50)
    assert pd.isna(r["capex"])                                     # not in the export -> missing, not zero


def test_report_folder_with_ampersand_maps_to_symbol(conn, tmp_path):
    from src.data_engine.refresh import folder_symbol
    import_master(conn, write_csv(tmp_path / "EQUITY_L.csv", MASTER_HDR, [master_row("M&M", "Mahindra & Mahindra Limited", "INE101A01026")]),
                  "MAIN", as_of="2026-12-01")
    assert folder_symbol(conn, "M_M") == "M&M"               # fetch saves M&M reports in a Windows-safe M_M folder
    assert folder_symbol(conn, "TCS") == "TCS"
