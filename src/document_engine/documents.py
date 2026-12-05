"""Company documents: PDF text extraction (PyMuPDF), page-level full-text index (SQLite FTS5), management-commitment
extraction with document + page references, and the promise tracker.

Extraction is rule-based on purpose: it is fast, fully offline, reproducible, and every row points at the exact page.
The local LLM (assistant.py) reads these pages later; it never replaces the page reference."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from ..common.core import company_row, finish_source, fy_of_date, get_logger, now, q, register_source, to_date

log = get_logger("documents")

DOC_TYPES = {"annual_report", "investor_presentation", "earnings_call", "announcement", "board_outcome", "other"}
CHUNK_CHARS, CHUNK_OVERLAP = 1200, 150

SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z₹(\"'0-9])|\n\s*[•\-–▪●]\s*|\n{2,}")
AMOUNT = re.compile(r"(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?)\s*(crore|cr\b|cr\.|lakh|billion|bn|million|mn)", re.I)
CAPACITY = re.compile(r"([\d,]+(?:\.\d+)?)\s*(GW|MW|MWh|GWh|MTPA|KTPA|TPA|tonnes|tons|beds|stores|outlets|lakh units|million units|units|sq\.?\s?ft)\b", re.I)
FY_RE = re.compile(r"\b(?:(Q[1-4]|H[12])\s?)?FY\s?'?(\d{4}|\d{2})\b", re.I)
YEAR_RE = re.compile(r"\b(?:by|in|during|before|until|till|end of|end-)\s+(?:calendar\s+)?(?:year\s+)?(20[2-5]\d)\b", re.I)
GUIDANCE_GROWTH = re.compile(r"(revenue|top[- ]?line|sales|turnover)[^.;%]{0,80}?(\d{1,2}(?:\.\d)?)\s*%?\s*(?:-|–|to)\s*(\d{1,2}(?:\.\d)?)\s*%"
                             r"|(revenue|top[- ]?line|sales|turnover)[^.;%]{0,80}?(\d{1,2}(?:\.\d)?)\s*%", re.I)

CATEGORIES = {
    "capex": ["capex", "capital expenditure", "invest ", "investment of", "outlay", "spend"],
    "capacity": ["capacity", "commission", "plant", "facility", "line ", "greenfield", "brownfield", "debottleneck"],
    "expansion": ["expand", "expansion", "scale up", "new plant", "new facility", "add "],
    "acquisition": ["acqui", "merger", "amalgamat", "stake in", "takeover"],
    "new_market": ["new market", "export", "international", "overseas", "enter ", "foray", "new geograph"],
    "order_book": ["order book", "order backlog", "order inflow", "orders worth", "l1 position"],
    "guidance": ["guidance", "we expect", "target", "aim to", "outlook", "growth of", "margin of", "ebitda margin"],
    "new_business": ["launch", "new business", "new product", "new segment", "diversif", "pilot", "foray"],
}
FUTURE = ["will", "plan", "plans", "planned", "planning", "expect", "expects", "target", "targets", "aim", "aims", "propose",
          "proposed", "intend", "intends", "envisage", "envisaged", "to be", "going to", "on track", "under construction",
          "upcoming", "would", "shall", "by fy", "guidance", "pipeline"]
FUTURE_RE = re.compile(r"\b(?:" + "|".join(re.escape(f) for f in FUTURE) + r")\b", re.I)
RISK = ["risk", "headwind", "uncertain", "volatil", "delay", "slowdown", "regulatory", "litigation", "competition",
        "pressure on margin", "default", "currency", "raw material price", "dependence on"]
DONE = ["commissioned", "completed", "commenced commercial", "commenced operations", "became operational", "now operational",
        "successfully started", "achieved", "closed the acquisition", "completed the acquisition", "inaugurated"]


# ------------------------------------------------------------------------------------------------ import + index
def import_pdf(conn, file: str | Path, symbol: str, doc_type: str = "annual_report", doc_date: str | None = None,
               title: str | None = None, label: str | None = None, force: bool = False) -> dict:
    import pymupdf

    file = Path(file)
    if doc_type not in DOC_TYPES:
        raise ValueError(f"doc_type must be one of {sorted(DOC_TYPES)}")
    comp = company_row(conn, symbol)
    doc_date = to_date(doc_date) or now()[:10]
    src = register_source(conn, "document", file, label or f"{doc_type} {file.name}", doc_date, force)
    pdf = pymupdf.open(file)
    pages = [(i + 1, page.get_text("text")) for i, page in enumerate(pdf)]
    pdf.close()
    from ..common.core import sha256
    cur = conn.execute("INSERT INTO company_documents (company_id, doc_type, title, doc_date, fiscal_label, file_name, file_sha256,"
                       " pages, source_id, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (comp["company_id"], doc_type, title or file.stem, doc_date, f"FY{fy_of_date(doc_date)}", file.name,
                        sha256(file), len(pages), src, now()))
    doc_id = cur.lastrowid
    n_chunks = 0
    empty_pages = 0
    for pno, text in pages:
        text = re.sub(r"[ \t]+", " ", text).strip()
        if len(text) < 20:
            empty_pages += 1
            continue
        for chunk in _chunks(text):
            conn.execute("INSERT INTO document_chunks (text, doc_id, company_id, page) VALUES (?,?,?,?)",
                         (chunk, doc_id, comp["company_id"], pno))
            n_chunks += 1
    plans = extract_commitments(conn, doc_id, comp["company_id"], pages, doc_date)
    refresh_promise_status(conn, comp["company_id"])
    finish_source(conn, src, len(pages), n_chunks,
                  f"{empty_pages} pages had no extractable text (scanned images need OCR)" if empty_pages else None)
    conn.commit()
    return {"doc_id": doc_id, "pages": len(pages), "chunks": n_chunks, "commitments": plans, "empty_pages": empty_pages}


def _chunks(text: str):
    if len(text) <= CHUNK_CHARS:
        yield text
        return
    start = 0
    while start < len(text):
        yield text[start:start + CHUNK_CHARS]
        start += CHUNK_CHARS - CHUNK_OVERLAP


# ------------------------------------------------------------------------------------------------ extraction
def _sentences(text: str):
    lines = []
    for line in text.split("\n"):
        t = line.strip()
        if t and len(t) < 60 and not t.endswith((".", ":", ";", ",", "-")):
            t += "."  # short line without punctuation = heading / label, not part of the next sentence
        lines.append(t)
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", "\n".join(lines))  # re-join wrapped lines
    for s in SENT_SPLIT.split(text):
        s = re.sub(r"\s+", " ", s or "").strip(" •-–▪●")
        if 25 <= len(s) <= 600:
            yield s


def _fy(sentence: str) -> str | None:
    found = list(FY_RE.finditer(sentence))
    if found:  # "over FY2026-FY2028" -> the commitment runs to the LAST year named
        m = max(found, key=lambda x: (int(x.group(2)) + (2000 if len(x.group(2)) == 2 else 0)))
        y = int(m.group(2))
        y = 2000 + y if y < 100 else y
        return f"{(m.group(1) or '').upper()}FY{y}"
    m = YEAR_RE.search(sentence)
    return f"FY{int(m.group(1)) + 1}" if m else None  # "by 2027" (calendar) ends inside FY2028 — conservative


def classify_sentence(s: str) -> tuple[str | None, float]:
    low = s.lower()
    is_future = FUTURE_RE.search(s) is not None or FY_RE.search(s) is not None
    cat = "guidance" if GUIDANCE_GROWTH.search(s) else None
    for c, words in ([] if cat else CATEGORIES.items()):
        if any(w in low for w in words):
            cat = c
            break
    if cat and is_future:
        conf = 0.4 + 0.2 * bool(AMOUNT.search(s) or CAPACITY.search(s)) + 0.2 * bool(_fy(s)) + 0.1 * bool(FUTURE_RE.search(s))
        return cat, round(min(conf, 0.9), 2)
    if any(r in low for r in RISK) and len(s) > 40:
        return "risk", 0.5
    return None, 0.0


def extract_commitments(conn, doc_id: int, company_id: int, pages: list[tuple[int, str]], doc_date: str,
                        max_commitments: int = 60, max_risks: int = 20) -> int:
    """A 300-page annual report yields thousands of candidate sentences; keep the strongest per document
    (highest confidence, then those with an amount/capacity/period, then earliest page) so the promise tracker stays readable."""
    doc_fy = fy_of_date(doc_date)
    cands, seen = [], set()
    for pno, text in pages:
        for s in _sentences(text):
            cat, conf = classify_sentence(s)
            if not cat or s in seen:
                continue
            fy_n = _fy_num(_fy(s))
            if cat != "risk" and fy_n is not None and fy_n < doc_fy and not FUTURE_RE.search(s):
                continue  # a past-year result ("In FY24 revenue grew…"), not a commitment
            seen.add(s)
            amount, unit = None, None
            m = AMOUNT.search(s)
            if m:
                amount, unit = float(m.group(1).replace(",", "")), m.group(2).lower().rstrip(".")
                unit = {"cr": "crore", "bn": "billion", "mn": "million"}.get(unit, unit)
                unit = f"INR {unit}"
            if cat == "guidance":
                g = GUIDANCE_GROWTH.search(s)
                if g:
                    lo, hi = (g.group(2), g.group(3)) if g.group(2) else (g.group(5), None)
                    amount = (float(lo) + float(hi)) / 2 if hi else float(lo)
                    unit = "% revenue growth"
            capm = CAPACITY.search(s)
            period = _fy(s)
            cands.append(dict(cat=cat, s=s, amount=amount, unit=unit, cap=f"{capm.group(1)} {capm.group(2)}" if capm else None,
                              period=period, pno=pno, conf=conf,
                              rank=(-conf, -(amount is not None) - (capm is not None) - (period is not None), pno)))
    risks = sorted([c for c in cands if c["cat"] == "risk"], key=lambda c: c["rank"])[:max_risks]
    plans = sorted([c for c in cands if c["cat"] != "risk"], key=lambda c: c["rank"])[:max_commitments]
    n = 0
    for c in plans + risks:
        status = "Risk noted" if c["cat"] == "risk" else ("Not verified" if not c["period"] else "Pending")
        cur = conn.execute("INSERT OR IGNORE INTO management_plans (company_id, category, commitment, amount, amount_unit, capacity,"
                           " expected_period, status, doc_id, page, confidence, extracted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (company_id, c["cat"], c["s"], c["amount"], c["unit"], c["cap"], c["period"], status, doc_id,
                            c["pno"], c["conf"], now()))
        n += cur.rowcount
    return n


def _fy_num(label: str | None) -> int | None:
    m = re.search(r"FY(\d{4})", label) if isinstance(label, str) else None
    return int(m.group(1)) if m else None


def refresh_promise_status(conn, company_id: int, as_of: str | None = None) -> None:
    """Pending -> 'Due - verify' once the target FY has ended; -> 'Completed' when a LATER document reports completion
    using the same key words (the evidence sentence and page are stored in status_note)."""
    as_of = as_of or now()[:10]
    current_fy = fy_of_date(as_of)
    plans = q(conn, "SELECT p.*, d.doc_date FROM management_plans p JOIN company_documents d ON d.doc_id=p.doc_id"
                    " WHERE p.company_id=? AND p.category<>'risk'", (company_id,))
    docs = q(conn, "SELECT doc_id, doc_date, title FROM company_documents WHERE company_id=?", (company_id,))
    for p in plans.itertuples():
        if p.status in ("Completed", "Met guidance", "Missed guidance"):
            continue
        new_status, note = p.status, p.status_note
        if p.category == "guidance" and p.amount_unit == "% revenue growth" and _fy_num(p.expected_period):
            actual = _actual_revenue_growth(conn, company_id, _fy_num(p.expected_period))
            if actual is not None:
                met = actual >= p.amount / 100 - 0.02
                conn.execute("UPDATE management_plans SET status=?, status_note=? WHERE plan_id=?",
                             ("Met guidance" if met else "Missed guidance",
                              f"actual revenue growth {actual:.1%} vs guided ~{p.amount:.1f}% (tolerance 2 pp)", p.plan_id))
                continue
        later = docs[docs["doc_date"] > p.doc_date]
        if not later.empty:
            keys = _keywords(p.commitment)
            for d in later.itertuples():
                hits = conn.execute("SELECT page, text FROM document_chunks WHERE doc_id=? AND document_chunks MATCH ?",
                                    (d.doc_id, " OR ".join(f'"{w}"' for w in DONE[:6]))).fetchall()
                for h in hits:
                    for s in _sentences(h["text"]):
                        low = s.lower()
                        if any(w in low for w in DONE) and len(keys & _keywords(s)) >= 3:
                            new_status, note = "Completed", f"'{s[:200]}' — {d.title}, p.{h['page']}"
                            break
                    if new_status == "Completed":
                        break
                if new_status == "Completed":
                    break
        fy = _fy_num(p.expected_period)
        if new_status != "Completed" and fy is not None:
            new_status = "Due - verify" if fy < current_fy else "Pending"
        if (new_status, note) != (p.status, p.status_note):
            conn.execute("UPDATE management_plans SET status=?, status_note=? WHERE plan_id=?", (new_status, note, p.plan_id))
    conn.commit()


def _actual_revenue_growth(conn, company_id: int, fy: int) -> float | None:
    """Reported revenue growth for FY<fy> vs FY<fy-1>, same basis (consolidated preferred)."""
    for basis in ("consolidated", "standalone"):
        r = {row["fiscal_label"]: row["value"] for row in conn.execute(
            "SELECT fiscal_label, value FROM financial_results WHERE company_id=? AND basis=? AND period_type='annual' AND metric='revenue'"
            " AND is_current=1 AND fiscal_label IN (?,?)", (company_id, basis, f"FY{fy}", f"FY{fy - 1}"))}
        if r.get(f"FY{fy}") and r.get(f"FY{fy - 1}"):
            return r[f"FY{fy}"] / r[f"FY{fy - 1}"] - 1
    return None


STOP = set("the a an and or of to in for on by with from at as is are was were be been will shall would our we its it this that"
           " which into over fy crore rs inr company year years new plant per cent".split())


def _keywords(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9]{2,}", s.lower()) if w not in STOP}


# ------------------------------------------------------------------------------------------------ search
def search(conn, company_id: int | None, query: str, k: int = 6, as_of: str | None = None) -> list[dict]:
    terms = [t for t in re.findall(r"[A-Za-z0-9]{3,}", query) if t.lower() not in STOP]
    if not terms:
        return []
    match = " OR ".join(f'"{t}"' for t in terms)
    sql = ("SELECT c.text, c.page, c.doc_id, d.title, d.doc_type, d.doc_date, bm25(document_chunks) AS rank"
           " FROM document_chunks c JOIN company_documents d ON d.doc_id=c.doc_id WHERE document_chunks MATCH ?")
    args: list = [match]
    if company_id is not None:
        sql += " AND c.company_id=?"
        args.append(company_id)
    if as_of:
        sql += " AND d.doc_date<=?"
        args.append(as_of)
    sql += " ORDER BY rank LIMIT ?"
    args.append(k)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def plans_table(conn, company_id: int, as_of: str | None = None) -> pd.DataFrame:
    return q(conn, "SELECT p.category, p.commitment, p.amount, p.amount_unit, p.capacity, p.expected_period, p.status, p.status_note,"
                   " d.title AS source_document, d.doc_date, p.page, p.confidence FROM management_plans p"
                   " JOIN company_documents d ON d.doc_id=p.doc_id WHERE p.company_id=? AND d.doc_date<=COALESCE(?, '9999')"
                   " ORDER BY d.doc_date DESC, p.page", (company_id, as_of))
