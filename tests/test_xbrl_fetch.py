"""Real NSE XBRL filings (TCS annual FY2024 Ind-AS, HDFC Bank Q3 FY2025 banking format) and the downloader's
selection logic with a simulated NSE client (no network in tests)."""
import json
from datetime import date
from pathlib import Path

import pytest

from src.common.core import company_row
from src.data_engine import nse_fetch
from src.data_engine.financials import load_financials
from src.data_engine.master import import_master
from src.data_engine.xbrl import import_folder, import_xbrl, parse, to_long

from .conftest import MASTER_HDR, master_row, write_csv

FIX = Path(__file__).parent / "fixtures"
TCS = FIX / "INDAS_TCS_FY2024_consolidated.xml"
HDFC = FIX / "BANKING_HDFCBANK_Q3FY2025_consolidated.xml"
INTEG = FIX / "INTEGRATED_TCS_Q4FY2026_consolidated.xml"


@pytest.fixture
def master(conn, tmp_path):
    import_master(conn, write_csv(tmp_path / "EQUITY_L.csv", MASTER_HDR, [
        master_row("TCS", "Tata Consultancy Services Limited", "INE467B01029"),
        master_row("HDFCBANK", "HDFC Bank Limited", "INE040A01034")]), "MAIN", as_of="2026-12-01")
    return conn


def test_tcs_annual_matches_published_figures():
    p = parse(TCS)
    assert (p["symbol"], p["basis"], p["kind"]) == ("TCS", "consolidated", "standard")
    # FourD context <period> wrongly repeats the quarter dates; facts say 12 months -> annual
    assert {(x["context"], x["months"]) for x in p["periods"]} == {("OneD", 3), ("FourD", 12)}
    d = to_long(p)
    a = d[d.period_type == "annual"].set_index("metric")["value"]
    assert a["revenue"] == pytest.approx(240893.0)          # ₹ crore, TCS FY2024 consolidated
    assert a["pat"] == pytest.approx(45908.0)               # attributable to owners
    assert a["ebitda"] == pytest.approx(62955 + 778 + 4985 - 4422)
    assert a["eps"] == pytest.approx(125.88)
    assert a["shares_outstanding"] == pytest.approx(362.0)
    assert a["total_equity"] == pytest.approx(90489.0) and a["total_debt"] == 0.0
    assert a["cfo"] == pytest.approx(44338.0) and a["capex"] == pytest.approx(2202 + 472)
    qtr = d[d.period_type == "quarterly"].set_index("metric")["value"]
    assert qtr["revenue"] == pytest.approx(61237.0) and "cfo" not in qtr   # cash flow belongs to the 12-month context only


def test_bank_layout_and_ytd_skipped():
    p = parse(HDFC)
    assert p["kind"] == "bank"
    d = to_long(p)
    assert set(d.period_type) == {"quarterly"}               # the 9-month YTD context is not stored
    v = d.set_index("metric")["value"]
    assert v["pat"] == pytest.approx(17656.61) and v["eps"] == pytest.approx(23.0)
    assert "ebitda" not in v and "interest" not in v          # not meaningful for banks


def test_import_marks_bank_financial_and_is_idempotent(master):
    st = import_xbrl(master, HDFC)
    assert st["inserted"] > 0
    assert company_row(master, "HDFCBANK")["is_financial"] == 1
    import_xbrl(master, TCS)
    fin, basis = load_financials(master, company_row(master, "TCS")["company_id"])
    assert basis == "consolidated" and fin.loc["2024-03-31", "revenue"] == pytest.approx(240893.0)


def test_import_folder_skips_already_imported(master, tmp_path):
    folder = tmp_path / "xbrl"
    (folder / "TCS").mkdir(parents=True)
    (folder / "TCS" / TCS.name).write_bytes(TCS.read_bytes())
    assert import_folder(master, folder)["imported"] == 1
    assert import_folder(master, folder)["already_imported"] == 1


API = [  # trimmed shape of nseindia.com/api/corporates-financial-results
    {"period": "Annual", "toDate": "31-Mar-2024", "consolidated": "Consolidated", "xbrl": "https://x/INDAS_A_cons.xml", "indAs": "Ind-AS New", "bank": "N", "broadCastDate": "12-Apr-2024 21:01:55"},
    {"period": "Annual", "toDate": "31-Mar-2024", "consolidated": "Non-Consolidated", "xbrl": "https://x/INDAS_A_sa.xml", "indAs": "Ind-AS New", "bank": "N"},
    {"period": "Annual", "toDate": "31-Mar-2015", "consolidated": "Consolidated", "xbrl": "https://x/-", "indAs": "Non-Ind-AS", "bank": "N"},
    {"period": "Quarterly", "toDate": "30-Sep-2026", "consolidated": "Non-Consolidated", "xbrl": "https://x/INDAS_Q_sa.xml", "indAs": "Ind-AS New", "bank": "N"},
    {"period": "Quarterly", "toDate": "31-Mar-2010", "consolidated": "Consolidated", "xbrl": "https://x/OLD.xml", "indAs": "Ind-AS New", "bank": "N"},
]


def test_choose_prefers_consolidated_and_respects_window():
    chosen = nse_fetch._choose(API, years=5, quarters=8)
    names = {c["xbrl"].rsplit("/", 1)[-1] for c in chosen}
    assert names == {"INDAS_A_cons.xml", "INDAS_Q_sa.xml"}   # standalone only where no consolidated; no '-' links; nothing too old


def test_fetch_results_with_simulated_client(conn, tmp_path, monkeypatch):
    class Fake:
        calls = []
        def get(self, url, retries=3, api=False):
            self.calls.append(url)
            if "api/corporates" in url:
                return json.dumps(API if "Annual" in url else []).encode()
            if "integrated-filing" in url:
                return json.dumps({"data": [], "totalCount": 0}).encode()
            return TCS.read_bytes()
    report = []
    nse_fetch.fetch_results(Fake(), ["TCS"], 5, 8, report)
    root = Path(conn.execute("SELECT 1").fetchone() and nse_fetch.path("raw")) / "xbrl"
    saved = sorted(p.name for p in (root / "TCS").glob("*.xml"))
    assert saved == ["INDAS_A_cons.xml", "INDAS_Q_sa.xml"] and "1/1 companies" in report[0]
    idx = (root / "_filings.csv").read_text()
    assert "12-Apr-2024 21:01:55" in idx                      # broadcast date kept for point-in-time use
    n_before = len(Fake.calls)
    nse_fetch.fetch_results(Fake(), ["TCS"], 5, 8, [])        # second run: files exist, only the 2 list calls repeat
    assert len(Fake.calls) - n_before == 3                    # 2 legacy list calls + 1 integrated-filing page


def test_trading_days_skip_weekends():
    days = list(nse_fetch.trading_days(date(2026, 11, 27), date(2026, 12, 1)))
    assert [d.isoformat() for d in days] == ["2026-11-27", "2026-11-30", "2026-12-01"]


def test_integrated_filing_2026_parses():
    """SEBI Integrated Filing (in-capmkt namespace) — FY2026 annual figures for TCS."""
    d = to_long(parse(INTEG))
    a = d[d.period_type == "annual"].set_index("metric")["value"]
    assert a["revenue"] == pytest.approx(267021.0) and a["pat"] == pytest.approx(49210.0)
    assert a["eps"] == pytest.approx(136.01) and a["cfo"] == pytest.approx(52094.0)


INTEG_API = [
    {"qe_Date": "31-MAR-2026", "consolidated": "Consolidated", "type": "Integrated Filing- Financials", "type_Sub": "Original",
     "broadcast_Date": "10-Apr-2026 18:00:00", "xbrl": "https://x/INT_Q4_cons_orig.xml"},
    {"qe_Date": "31-MAR-2026", "consolidated": "Consolidated", "type": "Integrated Filing- Financials", "type_Sub": "Revised",
     "broadcast_Date": "12-Apr-2026 10:00:00", "xbrl": "https://x/INT_Q4_cons_rev.xml"},
    {"qe_Date": "31-MAR-2026", "consolidated": "Standalone", "type": "Integrated Filing- Financials",
     "broadcast_Date": "13-Apr-2026 10:00:00", "xbrl": "https://x/INT_Q4_sa.xml"},
    {"qe_Date": "30-SEP-2026", "consolidated": None, "type": "Integrated Filing- Financials",
     "broadcast_Date": "10-Oct-2026 10:00:00", "xbrl": "https://x/INT_Q2_sa.xml"},
    {"qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "type": "Integrated Filing- Governance",
     "broadcast_Date": "20-Oct-2026 10:00:00", "xbrl": "https://x/GOV.xml"},
]


def test_integrated_records_choose_latest_consolidated_revision():
    legacy = [x for x in (nse_fetch.integrated_to_legacy(r) for r in INTEG_API) if x]
    assert len(legacy) == 4                                   # governance filing dropped
    names = {c["xbrl"].rsplit("/", 1)[-1] for c in nse_fetch._choose(legacy, years=5, quarters=8)}
    assert names == {"INT_Q4_cons_rev.xml", "INT_Q2_sa.xml"}


def test_list_filings_pages_integrated_endpoint():
    class Fake:
        def get(self, url, retries=3, api=False):
            if "api/corporates" in url:
                return b"[]"
            page = int(url.split("page=")[1].split("&")[0])
            rows = INTEG_API[:3] if page == 1 else INTEG_API[3:]
            return json.dumps({"data": rows, "totalCount": 25}).encode()
    assert len(nse_fetch.list_filings(Fake(), "TCS")) == 4
