"""NSE security master (EQUITY_L.csv / SME_EQUITY_L.csv) -> companies + securities with stable identity.

Identity rules
- A security is identified by its ISIN; a company by company_id.
- Symbol change (same ISIN, new symbol)          -> history row closed/opened, event `symbol_change`.
- ISIN change (old ISIN vanishes, a new ISIN appears with the same symbol or the same normalised name,
  e.g. after a face-value split)                -> same company_id, old ISIN `superseded`, event `isin_change`.
- ISIN missing from a fresh master               -> `inactive` (delisted / suspended / moved), never deleted.
- Duplicate ISIN inside one file                 -> first row kept, event `duplicate_isin_in_file`.
- Two active ISINs sharing one symbol            -> event `duplicate_symbol` (needs a human look).
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from ..common.core import (finish_source, get_logger, is_financial_sector, norm_col, norm_name, now, path,
                           register_source, settings, to_date, to_float)

log = get_logger("data.master")

ALIASES = {
    "SYMBOL": "symbol", "NAME_OF_COMPANY": "name", "COMPANY_NAME": "name", "NAME": "name",
    "SERIES": "series", "DATE_OF_LISTING": "listing_date", "LISTING_DATE": "listing_date",
    "PAID_UP_VALUE": "paid_up_value", "PAIDUP_VALUE": "paid_up_value", "MARKET_LOT": "market_lot",
    "ISIN_NUMBER": "isin", "ISIN": "isin", "ISIN_CODE": "isin", "FACE_VALUE": "face_value",
    "INDUSTRY": "industry", "SECTOR": "sector",
}
ISIN_RE = re.compile(r"^IN[A-Z0-9]{10}$")


def read_master(file: str | Path) -> pd.DataFrame:
    df = pd.read_csv(file, dtype=str, keep_default_na=False)
    df.columns = [ALIASES.get(norm_col(c), norm_col(c).lower()) for c in df.columns]
    missing = {"symbol", "name", "series", "isin"} - set(df.columns)
    if missing:
        raise ValueError(f"{Path(file).name}: not an NSE master file, missing columns {sorted(missing)}")
    for c in ("symbol", "series", "isin"):
        df[c] = df[c].str.strip().str.upper()
    df["name"] = df["name"].str.strip()
    return df


def classify(row: pd.Series, segment: str) -> tuple[int, str | None]:
    """Is this an ordinary equity share for the company universe? Returns (is_equity, exclusion_reason)."""
    u = settings()["universe"]
    allowed = u["sme_series"] if segment == "SME" else u["main_series"]
    isin = row["isin"]
    if not ISIN_RE.match(isin):
        return 0, "invalid ISIN"
    if not isin.startswith("INE"):
        return 0, f"non-company ISIN ({isin[:3]}: funds/ETFs/govt securities)"
    if isin[7:9] != "01":
        return 0, f"ISIN security type {isin[7:9]} is not an equity share"
    if row["series"] not in allowed:
        return 0, f"series {row['series']} not in {allowed}"
    up = row["name"].upper()
    for w in u.get("exclude_name_words", []):
        if re.search(rf"\b{re.escape(w)}\b", up):
            return 0, f"name contains '{w}'"
    return 1, None


def import_master(conn, file: str | Path, segment: str = "MAIN", label: str | None = None,
                  as_of: str | None = None, force: bool = False) -> dict:
    segment = segment.upper()
    as_of = as_of or now()[:10]
    df = read_master(file)
    src = register_source(conn, "sme_master" if segment == "SME" else "nse_master", file,
                          label or f"NSE {'SME ' if segment == 'SME' else ''}security master {Path(file).name}", as_of, force)
    stats = {"rows": len(df), "equity": 0, "excluded": 0, "new_listings": 0, "symbol_changes": 0, "isin_changes": 0,
             "name_changes": 0, "inactive": 0, "reactivated": 0, "duplicates_in_file": 0, "duplicate_symbols": 0}

    def event(kind, company_id, isin, old=None, new=None):
        conn.execute("INSERT INTO security_events (event_date, event_type, company_id, isin, old_value, new_value, source_id)"
                     " VALUES (?,?,?,?,?,?,?)", (as_of, kind, company_id, isin, old, new, src))

    dup = df[df.duplicated("isin", keep="first")]
    for _, r in dup.iterrows():
        event("duplicate_isin_in_file", None, r["isin"], None, r["symbol"])
    stats["duplicates_in_file"] = len(dup)
    df = df.drop_duplicates("isin", keep="first")

    existing = {r["isin"]: dict(r) for r in conn.execute("SELECT * FROM securities WHERE segment=?", (segment,))}
    initial_load = not existing
    incoming = set(df["isin"])
    vanished = {i: s for i, s in existing.items() if i not in incoming and s["status"] == "active"}
    by_symbol = {s["symbol"]: s for s in vanished.values()}
    by_name = {norm_name(s["name"]): s for s in vanished.values()}

    for _, r in df.iterrows():
        is_eq, reason = classify(r, segment)
        stats["equity" if is_eq else "excluded"] += 1
        rec = dict(symbol=r["symbol"], name=r["name"], series=r["series"], segment=segment,
                   listing_date=to_date(r.get("listing_date")), face_value=to_float(r.get("face_value")),
                   paid_up_value=to_float(r.get("paid_up_value")),
                   market_lot=int(to_float(r.get("market_lot")) or 0) or None, is_equity=is_eq, exclusion_reason=reason)
        old = existing.get(r["isin"])
        if old is None:  # same ISIN in the other segment = SME -> main board migration, identity kept
            other = conn.execute("SELECT * FROM securities WHERE isin=?", (r["isin"],)).fetchone()
            if other:
                old = dict(other)
                event("segment_migration", old["company_id"], r["isin"], old["segment"], segment)
                conn.execute("UPDATE securities SET segment=? WHERE isin=?", (segment, r["isin"]))
                if old["company_id"]:
                    conn.execute("UPDATE companies SET segment=? WHERE company_id=?", (segment, old["company_id"]))
        if old:
            cid = old["company_id"]
            if old["symbol"] != rec["symbol"]:
                stats["symbol_changes"] += 1
                event("symbol_change", cid, r["isin"], old["symbol"], rec["symbol"])
                _close_history(conn, r["isin"], as_of)
                _open_history(conn, r["isin"], cid, rec, as_of, src)
            if norm_name(old["name"]) != norm_name(rec["name"]):
                stats["name_changes"] += 1
                event("name_change", cid, r["isin"], old["name"], rec["name"])
            if old["status"] != "active":
                stats["reactivated"] += 1
                event("reactivated", cid, r["isin"], old["status"], "active")
            conn.execute("UPDATE securities SET symbol=?, name=?, series=?, listing_date=COALESCE(?, listing_date), face_value=?,"
                         " paid_up_value=?, market_lot=?, is_equity=?, exclusion_reason=?, status='active', last_seen=?, source_id=?"
                         " WHERE isin=?", (rec["symbol"], rec["name"], rec["series"], rec["listing_date"], rec["face_value"],
                                           rec["paid_up_value"], rec["market_lot"], is_eq, reason, as_of, src, r["isin"]))
        else:
            prior = by_symbol.get(rec["symbol"]) or by_name.get(norm_name(rec["name"]))
            if prior and prior["company_id"] and is_eq:
                cid = prior["company_id"]
                stats["isin_changes"] += 1
                event("isin_change", cid, r["isin"], prior["isin"], r["isin"])
                conn.execute("UPDATE securities SET status='superseded', last_seen=? WHERE isin=?", (as_of, prior["isin"]))
                _close_history(conn, prior["isin"], as_of)
                vanished.pop(prior["isin"], None)
            elif is_eq:
                cur = conn.execute("INSERT INTO companies (name, current_symbol, current_isin, segment, status, first_seen, last_seen, source_id)"
                                   " VALUES (?,?,?,?, 'active', ?, ?, ?)", (rec["name"], rec["symbol"], r["isin"], segment, as_of, as_of, src))
                cid = cur.lastrowid
                if not initial_load:
                    stats["new_listings"] += 1
                    event("new_listing", cid, r["isin"], None, rec["symbol"])
            else:
                cid = None
            conn.execute("INSERT INTO securities (isin, company_id, symbol, name, series, segment, listing_date, face_value, paid_up_value,"
                         " market_lot, is_equity, exclusion_reason, status, first_seen, last_seen, source_id)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'active', ?, ?, ?)",
                         (r["isin"], cid, rec["symbol"], rec["name"], rec["series"], segment, rec["listing_date"], rec["face_value"],
                          rec["paid_up_value"], rec["market_lot"], is_eq, reason, as_of, as_of, src))
            _open_history(conn, r["isin"], cid, rec, as_of, src)
        if cid and is_eq:
            conn.execute("UPDATE companies SET name=?, current_symbol=?, current_isin=?, status='active', last_seen=? WHERE company_id=?",
                         (rec["name"], rec["symbol"], r["isin"], as_of, cid))

    for isin, s in vanished.items():
        if s["is_equity"]:  # funds/debt instruments come and go; only equity disappearances are events
            stats["inactive"] += 1
            event("missing_from_master", s["company_id"], isin, "active", "inactive")
        conn.execute("UPDATE securities SET status='inactive' WHERE isin=?", (isin,))
        _close_history(conn, isin, as_of)
        if s["company_id"]:
            still = conn.execute("SELECT 1 FROM securities WHERE company_id=? AND status='active' AND is_equity=1",
                                 (s["company_id"],)).fetchone()
            if not still:
                conn.execute("UPDATE companies SET status='inactive' WHERE company_id=?", (s["company_id"],))

    for r in conn.execute("SELECT symbol, GROUP_CONCAT(isin) AS isins FROM securities WHERE status='active' AND is_equity=1"
                          " GROUP BY symbol HAVING COUNT(*) > 1").fetchall():
        stats["duplicate_symbols"] += 1
        event("duplicate_symbol", None, r["isins"], None, r["symbol"])

    finish_source(conn, src, len(df) + stats["duplicates_in_file"], len(df))
    conn.commit()
    export_company_master(conn)
    log.info("master import %s: %s", Path(file).name, stats)
    return stats


def _open_history(conn, isin, cid, rec, as_of, src):
    conn.execute("INSERT INTO security_history (isin, company_id, symbol, series, name, valid_from, valid_to, source_id)"
                 " VALUES (?,?,?,?,?,?,NULL,?)", (isin, cid, rec["symbol"], rec["series"], rec["name"], as_of, src))


def _close_history(conn, isin, as_of):
    conn.execute("UPDATE security_history SET valid_to=? WHERE isin=? AND valid_to IS NULL", (as_of, isin))


def import_sector_map(conn, file: str | Path, label: str | None = None, force: bool = False) -> dict:
    """Sector/industry from an NSE index constituents file (ind_nifty500list.csv: Company Name, Industry, Symbol, Series,
    ISIN Code) or any CSV with symbol|isin + sector|industry columns."""
    df = pd.read_csv(file, dtype=str, keep_default_na=False)
    df.columns = [ALIASES.get(norm_col(c), norm_col(c).lower()) for c in df.columns]
    if not ({"industry", "sector"} & set(df.columns)) or not ({"symbol", "isin"} & set(df.columns)):
        raise ValueError("Sector file needs symbol or isin, and industry or sector columns")
    src = register_source(conn, "sector_map", file, label or f"Sector map {Path(file).name}", force=force)
    matched = 0
    for _, r in df.iterrows():
        isin = str(r.get("isin", "")).strip().upper()
        sym = str(r.get("symbol", "")).strip().upper()
        row = conn.execute("SELECT company_id FROM securities WHERE (isin=? AND ?<>'') OR (symbol=? AND status='active' AND is_equity=1)",
                           (isin, isin, sym)).fetchone()
        if not row or not row["company_id"]:
            continue
        industry = (r.get("industry") or "").strip() or None
        sector = (r.get("sector") or "").strip() or industry
        conn.execute("UPDATE companies SET sector=COALESCE(?, sector), industry=COALESCE(?, industry), is_financial=? WHERE company_id=?",
                     (sector, industry, int(is_financial_sector(sector, industry)), row["company_id"]))
        matched += 1
    finish_source(conn, src, len(df), matched)
    conn.commit()
    export_company_master(conn)
    return {"rows": len(df), "matched": matched}


def export_company_master(conn) -> Path:
    out = path("processed") / "company_master.csv"
    pd.read_sql_query("SELECT company_id, current_symbol AS symbol, name, current_isin AS isin, segment, sector, industry,"
                      " is_financial, status, first_seen, last_seen FROM companies ORDER BY current_symbol", conn).to_csv(out, index=False)
    return out
