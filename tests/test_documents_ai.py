import pymupdf
import pytest

from src.common.core import company_row, q
from src.data_engine.financials import import_financials
from src.data_engine.master import import_master
from src.document_engine.documents import classify_sentence, import_pdf, search
from src.intelligence_engine import assistant
from src.trend_engine.trends import import_trends, map_trends

from .conftest import MASTER_HDR, master_row, write_csv


def _pdf(path, pages):
    d = pymupdf.open()
    for t in pages:
        d.new_page().insert_textbox(pymupdf.Rect(50, 50, 545, 800), t, fontsize=11)
    d.save(path)
    d.close()
    return path


@pytest.fixture
def co(conn, tmp_path):
    import_master(conn, write_csv(tmp_path / "EQUITY_L.csv", MASTER_HDR, [master_row("ALPHA", "Alpha Ltd", "INE001A01011")]),
                  "MAIN", as_of="2024-01-01")
    conn.execute("UPDATE companies SET industry='Renewable energy'")
    return company_row(conn, "ALPHA")["company_id"]


def test_commitments_have_page_refs_and_completion_is_detected(conn, tmp_path, co):
    a = _pdf(tmp_path / "ar24.pdf", ["Cover page", "We plan to invest Rs 1,200 crore to commission a 300 MW wind power project at Kutch, Gujarat by FY2026. "
                                                   "In FY2023 revenue grew 12% on higher volumes."])
    r = import_pdf(conn, a, "ALPHA", "annual_report", "2024-08-01", "AR FY2024")
    plans = q(conn, "SELECT category, amount, amount_unit, capacity, expected_period, page FROM management_plans")
    assert r["commitments"] == 1                                         # the past-year sentence is not a commitment
    p = plans.iloc[0]
    assert (p["category"], p["amount"], p["amount_unit"], p["capacity"], p["expected_period"], p["page"]) == \
           ("capex", 1200.0, "INR crore", "300 MW", "FY2026", 2)
    b = _pdf(tmp_path / "ar25.pdf", ["Highlights", "The 300 MW Kutch wind power project in Gujarat was commissioned in February 2025."])
    import_pdf(conn, b, "ALPHA", "annual_report", "2025-08-01", "AR FY2025")
    st = q(conn, "SELECT status, status_note FROM management_plans WHERE amount=1200").iloc[0]
    assert st["status"] == "Completed" and "AR FY2025, p.2" in st["status_note"]


def test_guidance_checked_against_actuals(conn, tmp_path, co):
    write_csv(tmp_path / "f.csv", ["symbol", "basis", "period_type", "period_end", "revenue"],
              [["ALPHA", "consolidated", "annual", "2024-03-31", 1000], ["ALPHA", "consolidated", "annual", "2025-03-31", 1080]])
    import_financials(conn, tmp_path / "f.csv")
    a = _pdf(tmp_path / "ar.pdf", ["For FY2025 we expect revenue growth of 15-17% led by new orders."])
    import_pdf(conn, a, "ALPHA", "annual_report", "2024-06-01")
    st = q(conn, "SELECT category, status, status_note FROM management_plans").iloc[0]
    assert st["category"] == "guidance" and st["status"] == "Missed guidance" and "8.0%" in st["status_note"]


def test_sentence_classifier():
    assert classify_sentence("The plant was commissioned in March 2025 ahead of schedule.")[0] is None  # 'plant' is not 'plan'
    assert classify_sentence("We will acquire a 51% stake in a German pump maker by FY2027.")[0] == "acquisition"
    assert classify_sentence("Rising raw material price volatility is a key risk to margins.")[0] == "risk"


def test_trend_mapping_sector_and_documents(conn, tmp_path, co):
    import_pdf(conn, _pdf(tmp_path / "p.pdf", ["We are adding solar and green hydrogen capacity across three states."]), "ALPHA",
               "investor_presentation", "2025-01-10")
    t = write_csv(tmp_path / "t.csv", ["trend_id", "title", "industry", "keywords", "affected_industries", "impact_hint", "source", "confidence"],
                  [["T1", "Solar build-out", "Renewable energy", "solar;green hydrogen", "Renewable energy", "positive", "IEA report 2026", 0.5],
                   ["T2", "No source trend", "Renewable energy", "solar", "Renewable energy", "positive", "", 0.5]])
    res = import_trends(conn, t)
    assert res["loaded"] == 1 and "needs a source" in res["warnings"][0]
    map_trends(conn)
    m = q(conn, "SELECT exposure_basis, confidence, evidence FROM trend_company_mapping").iloc[0]
    assert m["exposure_basis"] == "sector+documents" and m["confidence"] > 0.35 and "p.1" in m["evidence"]


def test_assistant_abstains_without_evidence(conn, co):
    r = assistant.ask(conn, "ALPHA", "What is the expected EPS in FY2030?", use_llm=False)
    assert "don't have sufficient evidence" in r["answer"]


def test_assistant_flags_invented_citations(conn, tmp_path, co, monkeypatch):
    import_pdf(conn, _pdf(tmp_path / "x.pdf", ["We plan to enter the Japanese market by FY2028."]), "ALPHA", "annual_report", "2025-01-01")
    monkeypatch.setattr(assistant, "llm_available", lambda: True)
    monkeypatch.setattr(assistant, "_complete", lambda prompt: "It will enter Japan [S1] and Korea [S7].")
    r = assistant.ask(conn, "ALPHA", "Which new markets is it entering?")
    assert r["mode"] == "llm" and "S7" in r["answer"] and "do not exist" in r["answer"]
    assert search(conn, co, "Japanese market")[0]["page"] == 1


def test_demo_end_to_end(tmp_path, monkeypatch):
    """The whole pipeline on the fictional dataset, in an isolated database."""
    from src.common import core
    s = core.settings(reload=True)
    paths = dict(s["paths"])
    for k in ("processed", "reports", "logs"):
        paths[k] = str(tmp_path / k)
    monkeypatch.setitem(s, "paths", paths)
    monkeypatch.setattr("src.demo.DEMO_RAW", tmp_path / "demo_raw")
    import main
    main.main(["--db", str(tmp_path / "demo.db"), "demo"])
    c = core.connect(tmp_path / "demo.db")
    classes = dict(c.execute("SELECT c.current_symbol, s.classification FROM investment_scores s JOIN companies c USING(company_id)"
                             " WHERE s.as_of=(SELECT MAX(as_of) FROM investment_scores)").fetchall())
    assert classes["DEMODEF"] == "Insufficient evidence"            # only 2 years of history
    assert "DEMODC" in classes and "DEMODATA" not in classes         # symbol change followed
    assert c.execute("SELECT COUNT(*) FROM management_plans WHERE status='Completed'").fetchone()[0] >= 1
    assert c.execute("SELECT COUNT(*) FROM restatements").fetchone()[0] == 1


def test_commitments_capped_per_document(conn, co):
    from src.document_engine.documents import extract_commitments
    doc_id = conn.execute("SELECT COALESCE(MAX(doc_id),0)+1 FROM company_documents").fetchone()[0]
    pages = [(i, f"We plan to invest Rs {100 + i} crore to commission a {10 + i} MW solar plant at site {i} by FY2028. "
                 f"Regulatory delay at site {i} is a key risk that could hurt execution materially.") for i in range(1, 120)]
    n = extract_commitments(conn, doc_id, co, pages, "2026-08-01", max_commitments=60, max_risks=20)
    cats = q(conn, "SELECT category, COUNT(*) n FROM management_plans GROUP BY category").set_index("category")["n"]
    assert n == 80 and cats["risk"] == 20 and cats.drop("risk").sum() == 60


def test_starter_trend_file_imports_with_sources(conn, co):
    from pathlib import Path
    f = Path(__file__).resolve().parents[1] / "templates" / "starter_trends_india_2026-12.csv"
    r = import_trends(conn, f)
    assert r["loaded"] == r["rows"] >= 12
    assert q(conn, "SELECT COUNT(*) n FROM global_trends WHERE source NOT LIKE '%https://%'")["n"][0] == 0
    map_trends(conn)
    assert q(conn, "SELECT COUNT(*) n FROM trend_company_mapping")["n"][0] >= 1   # ALPHA is in 'Renewable energy'


def _stub_server(handler_cls):
    import threading
    from http.server import HTTPServer
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_openai_compatible_provider_with_key_from_env(conn, co, monkeypatch):
    """Bring-your-own model: an OpenAI-compatible server (LM Studio, vLLM, a cloud API), key read from an env var."""
    import json as _json
    from http.server import BaseHTTPRequestHandler
    from src.common import core
    seen = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen["auth"] = self.headers.get("Authorization")
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"data":[{"id":"m"}]}')

        def do_POST(self):
            body = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["model"], seen["system"] = body["model"], body["messages"][0]["content"]
            out = {"choices": [{"message": {"content": "READY [F]"}}]}
            self.send_response(200); self.end_headers(); self.wfile.write(_json.dumps(out).encode())

    srv = _stub_server(H)
    llm = dict(core.settings()["llm"], provider="openai_compatible", base_url=f"http://127.0.0.1:{srv.server_port}/v1",
               model="my-model", api_key_env="IB_TEST_KEY")
    monkeypatch.setitem(core.settings(), "llm", llm)
    monkeypatch.delenv("IB_TEST_KEY", raising=False)
    ok, msg = assistant.llm_status()
    assert not ok and "IB_TEST_KEY" in msg                  # key missing -> clear message, no call made
    monkeypatch.setenv("IB_TEST_KEY", "secret-123")
    ok, msg = assistant.llm_check()
    assert ok and "READY" in msg and seen["auth"] == "Bearer secret-123"
    assert seen["model"] == "my-model" and "Cite every claim" in seen["system"]
    srv.shutdown()


def test_no_model_falls_back_to_extractive(conn, co, monkeypatch):
    from src.common import core
    monkeypatch.setitem(core.settings(), "llm", dict(core.settings()["llm"], provider="ollama", host="http://127.0.0.1:9"))
    ok, msg = assistant.llm_status()
    assert not ok and "README" in msg
