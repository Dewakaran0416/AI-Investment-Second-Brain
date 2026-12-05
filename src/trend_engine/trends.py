"""Global trend intelligence: import curated trend records (with sources), map them to listed companies by
industry and by what each company's own documents say, and keep the evidence + confidence for every link."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..common.core import finish_source, get_logger, norm_col, now, q, register_source, to_date, to_float
from ..document_engine.documents import search

log = get_logger("trends")

TRACKED_INDUSTRIES = ["Artificial intelligence", "Semiconductors", "Renewable energy", "Electric vehicles", "Batteries", "Defence",
                      "Aerospace", "Infrastructure", "Power generation", "Data centres", "Pharmaceuticals", "Healthcare",
                      "Metals and mining", "Oil and gas", "Financial services"]
COLUMNS = ["trend_id", "title", "industry", "direction", "description", "keywords", "affected_industries", "impact_hint",
           "evidence", "source", "source_date", "confidence"]


def import_trends(conn, file: str | Path, label: str | None = None, force: bool = False) -> dict:
    df = pd.read_csv(file, dtype=str, keep_default_na=False)
    df.columns = [norm_col(c).lower() for c in df.columns]
    missing = {"trend_id", "title", "industry", "affected_industries", "impact_hint", "source"} - set(df.columns)
    if missing:
        raise ValueError(f"Trend file missing columns {sorted(missing)} (see templates/global_trends_template.csv)")
    src = register_source(conn, "trends", file, label or f"Global trends {Path(file).name}", force=force)
    loaded, warnings = 0, []
    for r in df.to_dict("records"):
        if not r.get("source", "").strip():
            warnings.append(f"{r['trend_id']}: skipped — every trend needs a source")
            continue
        if r["industry"] not in TRACKED_INDUSTRIES:
            warnings.append(f"{r['trend_id']}: industry '{r['industry']}' is not in the tracked list (kept)")
        conn.execute("INSERT OR REPLACE INTO global_trends (trend_id, title, industry, direction, description, keywords, affected_industries,"
                     " impact_hint, evidence, source, source_date, confidence, source_id, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (r["trend_id"], r["title"], r["industry"], r.get("direction"), r.get("description"), r.get("keywords"),
                      r["affected_industries"], r["impact_hint"].lower(), r.get("evidence"), r["source"], to_date(r.get("source_date")),
                      to_float(r.get("confidence")) or 0.5, src, now()))
        loaded += 1
    finish_source(conn, src, len(df), loaded, "; ".join(warnings) or None)
    conn.commit()
    return {"rows": len(df), "loaded": loaded, "warnings": warnings}


def map_trends(conn, as_of: str | None = None) -> dict:
    """Link each trend to companies. Sector match alone = weak evidence (0.35); the company's own documents
    mentioning the trend's keywords = stronger (up to 0.75); both = +0.10. Financial impact is not invented."""
    trends = q(conn, "SELECT * FROM global_trends")
    comps = q(conn, "SELECT company_id, current_symbol, name, sector, industry FROM companies WHERE status='active'")
    conn.execute("DELETE FROM trend_company_mapping")
    links = 0
    with_docs = {r[0] for r in conn.execute("SELECT DISTINCT company_id FROM company_documents").fetchall()}
    for t in trends.itertuples():
        affected = [a.strip().lower() for a in (t.affected_industries or "").split(";") if a.strip()]
        keywords = [k.strip() for k in (t.keywords or "").split(";") if k.strip()]
        for c in comps.itertuples():
            blob = f"{c.sector or ''} {c.industry or ''}".lower()
            sector_hit = next((a for a in affected if a and a in blob), None)
            doc_hits = search(conn, c.company_id, " ".join(keywords), k=5, as_of=as_of) if keywords and c.company_id in with_docs else []
            doc_hits = [h for h in doc_hits if any(k.lower() in h["text"].lower() for k in keywords)]
            if not sector_hit and not doc_hits:
                continue
            conf, evidence, basis = 0.0, [], []
            if sector_hit:
                conf, basis = 0.35, ["sector"]
                evidence.append(f"Industry '{c.industry or c.sector}' matches affected industry '{sector_hit}'")
            if doc_hits:
                dconf = min(0.35 + 0.1 * len(doc_hits), 0.75)
                conf = max(conf, dconf) + (0.10 if sector_hit else 0.0)
                basis.append("documents")
                h = doc_hits[0]
                evidence.append(f"{len(doc_hits)} passage(s) in company documents mention it, e.g. {h['title']} p.{h['page']}")
            conf = round(min(conf * (t.confidence or 0.5) / 0.5, 0.95), 2) if t.confidence else round(conf, 2)
            conn.execute("INSERT OR REPLACE INTO trend_company_mapping VALUES (?,?,?,?,?,?,?,?)",
                         (t.trend_id, c.company_id, t.impact_hint, "+".join(basis), " | ".join(evidence), conf,
                          "Not quantified — needs an analyst estimate (revenue share exposed × trend growth)", now()))
            links += 1
    conn.commit()
    return {"trends": len(trends), "links": links}


def company_trends(conn, company_id: int) -> pd.DataFrame:
    return q(conn, "SELECT t.trend_id, t.title, t.industry, m.impact, m.exposure_basis, m.confidence, m.evidence,"
                   " m.est_financial_impact, t.source, t.source_date FROM trend_company_mapping m JOIN global_trends t"
                   " ON t.trend_id=m.trend_id WHERE m.company_id=? ORDER BY m.confidence DESC", (company_id,))
