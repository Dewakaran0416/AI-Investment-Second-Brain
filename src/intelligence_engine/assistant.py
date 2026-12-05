"""AI research assistant (bring your own model + retrieval). The model only sees verified facts from the database and
page-referenced passages from the company's own documents, and must cite them.

Each user connects their OWN model in config/settings.yaml -> llm:
  provider: ollama              local, free, private (default)        host: http://localhost:11434
  provider: openai_compatible   LM Studio, llama.cpp, vLLM, or a cloud API (OpenAI, Groq, OpenRouter, …)
                                base_url: http://localhost:1234/v1     api_key_env: NAME_OF_ENV_VAR (never the key itself)
With no model connected the assistant answers in extractive mode: it returns the facts and passages themselves."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from ..common.core import company_row, now, settings
from ..document_engine.documents import search

SYSTEM = """You are an equity research assistant for Indian listed companies.
Answer ONLY from the FACTS and SOURCES below. Cite every claim: [F] for facts from the database, [S1], [S2]… for passages.
Never invent numbers, announcements, guidance or dates. If the material does not answer the question, reply exactly:
"I don't have sufficient evidence to answer that." and say which document or data would be needed.
Label forecasts as model estimates and guidance as management guidance. Be concise. Amounts are in ₹ crore unless stated."""


def _cfg() -> dict:
    return settings()["llm"]


def _provider() -> str:
    return (_cfg().get("provider") or "ollama").lower()


def _api_key() -> str | None:
    env = _cfg().get("api_key_env")
    return os.environ.get(env) if env else None


def _post(url: str, body: dict, headers: dict | None = None, timeout: float = 180) -> dict:
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def llm_status() -> tuple[bool, str]:
    """(connected?, one-line description) — shown in the dashboard and the CLI."""
    cfg = _cfg()
    if not cfg.get("enabled", True):
        return False, "AI model disabled in config/settings.yaml (llm.enabled: false)"
    model = cfg.get("model", "")
    try:
        if _provider() == "ollama":
            with urllib.request.urlopen(cfg["host"].rstrip("/") + "/api/tags", timeout=2) as r:
                models = [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
            if any(m.split(":")[0] == model.split(":")[0] for m in models):
                return True, f"Ollama · {model}"
            return False, f"Ollama is running but model '{model}' is not pulled — run `ollama pull {model}`"
        if _provider() == "openai_compatible":
            if cfg.get("api_key_env") and not _api_key():
                return False, f"environment variable {cfg['api_key_env']} is not set (it should hold your API key)"
            headers = {"Authorization": f"Bearer {_api_key()}"} if _api_key() else {}
            req = urllib.request.Request(cfg["base_url"].rstrip("/") + "/models", headers=headers)
            with urllib.request.urlopen(req, timeout=4):
                pass
            return True, f"{cfg['base_url']} · {model}"
        return False, f"unknown llm.provider '{cfg.get('provider')}' (use ollama or openai_compatible)"
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        where = cfg.get("host") if _provider() == "ollama" else cfg.get("base_url")
        return False, f"no AI model reachable at {where} ({e.__class__.__name__}) — see README › Set up your AI assistant"


def llm_available() -> bool:
    return llm_status()[0]


ollama_available = llm_available  # backwards compatibility


def llm_check() -> tuple[bool, str]:
    """Status plus one tiny test completion, so a user knows their model really answers."""
    ok, desc = llm_status()
    if not ok:
        return False, desc
    try:
        reply = _complete("Reply with the single word READY.")
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
        return False, f"{desc} — reachable, but a test question failed: {e}"
    return True, f"{desc} — test reply: {reply[:60]!r}"


def _complete(prompt: str) -> str:
    cfg = _cfg()
    timeout = cfg.get("timeout_seconds", 180)
    temp = cfg.get("temperature", 0.1)
    if _provider() == "openai_compatible":
        headers = {"Authorization": f"Bearer {_api_key()}"} if _api_key() else {}
        js = _post(cfg["base_url"].rstrip("/") + "/chat/completions",
                   {"model": cfg["model"], "temperature": temp,
                    "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]},
                   headers, timeout)
        return (js.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    js = _post(cfg["host"].rstrip("/") + "/api/generate",
               {"model": cfg["model"], "system": SYSTEM, "prompt": prompt, "stream": False, "options": {"temperature": temp}},
               timeout=timeout)
    return js.get("response", "").strip()


def _facts(report: dict | None) -> dict:
    if not report:
        return {}
    fin = report["financials"]
    base = report["forecast"]["scenarios"].get("base") or []
    return {
        "company": report["company"]["name"], "as_of": report["as_of"], "basis": fin["basis"],
        "classification": report["classification"], "score": report["score"]["total"], "evidence_coverage": report["score"]["evidence_coverage"],
        "reported_history": fin["history_reported"][-5:], "growth": fin["growth"],
        "latest_ratios": (fin["ratios"][-1] if fin["ratios"] else {}), "market": fin["market"],
        "quality_score": fin["quality"]["score"],
        "base_case_forecast_MODEL_ESTIMATE": [{k: r.get(k) for k in ("fiscal_year", "revenue", "pat", "eps", "total_debt")} for r in base],
        "valuation_estimates_per_share": report["valuation"].get("estimates"),
        "management_commitments": [{k: p.get(k) for k in ("commitment", "expected_period", "status", "source_document", "page")}
                                   for p in report["management"]["commitments"][:12]],
        "trends": [{k: t.get(k) for k in ("title", "impact", "confidence", "exposure_basis")} for t in report["trends"][:8]],
        "risks_disclosed": [p["commitment"] for p in report["management"]["risks_disclosed"][:6]],
        "data_gaps": report["data_gaps"],
        "thesis_invalidation": report["thesis"]["what_would_invalidate"],
    }


def ask(conn, symbol: str, question: str, use_llm: bool = True) -> dict:
    comp = company_row(conn, symbol)
    row = conn.execute("SELECT report_json FROM research_reports WHERE company_id=? ORDER BY id DESC LIMIT 1", (comp["company_id"],)).fetchone()
    report = json.loads(row["report_json"]) if row else None
    facts = _facts(report)
    passages = search(conn, comp["company_id"], question, k=settings()["llm"]["top_k_chunks"])
    sources = [{"id": f"S{i + 1}", "document": p["title"], "doc_type": p["doc_type"], "date": p["doc_date"], "page": p["page"],
                "text": p["text"][:900]} for i, p in enumerate(passages)]
    if not facts and not sources:
        answer, mode = ("I don't have sufficient evidence to answer that. Import this company's financials and documents, "
                        "then run `python main.py analyse " + comp["current_symbol"] + "`."), "none"
    elif use_llm and llm_available():
        prompt = (f"QUESTION: {question}\n\nFACTS [F] (verified, from the local database):\n{json.dumps(facts, default=str)[:9000]}\n\n"
                  "SOURCES:\n" + "\n\n".join(f"[{s['id']}] {s['document']} ({s['date']}), page {s['page']}:\n{s['text']}" for s in sources))
        try:
            answer, mode = _complete(prompt), "llm"
            cited = set(re.findall(r"\[(S\d+|F)\]", answer))
            bad = {c for c in cited if c.startswith("S")} - {s["id"] for s in sources}
            if bad:
                answer += f"\n\n⚠ The model cited sources that do not exist ({', '.join(sorted(bad))}); treat those claims as unverified."
            if not cited and "sufficient evidence" not in answer.lower():
                answer += "\n\n⚠ No citations were given; treat this answer as unverified."
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            answer, mode = _extractive(question, facts, sources) + f"\n\n(AI model call failed: {e})", "extractive"
    else:
        answer, mode = _extractive(question, facts, sources), "extractive"
    conn.execute("INSERT INTO research_conversations (company_id, asked_at, question, answer, citations_json, mode) VALUES (?,?,?,?,?,?)",
                 (comp["company_id"], now(), question, answer, json.dumps([{k: s[k] for k in ("id", "document", "page")} for s in sources]), mode))
    conn.commit()
    return {"answer": answer, "mode": mode, "sources": sources, "facts_used": bool(facts)}


KEYMAP = {
    "debt": ["reported_history", "latest_ratios"], "grow": ["growth", "reported_history", "base_case_forecast_MODEL_ESTIMATE"],
    "eps": ["base_case_forecast_MODEL_ESTIMATE", "reported_history"], "plan": ["management_commitments"],
    "risk": ["risks_disclosed", "thesis_invalidation", "data_gaps"], "trend": ["trends"], "valu": ["valuation_estimates_per_share", "market"],
    "invalidat": ["thesis_invalidation"], "compet": ["trends"], "forecast": ["base_case_forecast_MODEL_ESTIMATE"],
}


def _extractive(question: str, facts: dict, sources: list[dict]) -> str:
    low = question.lower()
    keys = sorted({k for w, ks in KEYMAP.items() if w in low for k in ks}) or ["classification", "growth", "latest_ratios"]
    out = ["Extractive mode (local model not running) — verified material relevant to your question:"]
    for k in keys:
        if facts.get(k) not in (None, [], {}):
            out.append(f"[F] {k}: {json.dumps(facts[k], default=str)[:1200]}")
    for s in sources[:4]:
        out.append(f"[{s['id']}] {s['document']} p.{s['page']}: …{s['text'][:400]}…")
    if len(out) == 1:
        out.append("I don't have sufficient evidence to answer that.")
    return "\n".join(out)
