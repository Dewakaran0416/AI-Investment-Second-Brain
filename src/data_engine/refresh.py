"""Offline refresh: import every NEW file dropped into data/raw/, validate, keep history, then re-run analyses.

Folder conventions
  data/raw/nse/                 EQUITY_L*.csv (main board), SME_EQUITY_L*.csv (SME), ind_*list.csv / *sector*.csv (sector map)
  data/raw/prices/              bhavcopy CSVs; files with NIFTY in the name are index closes
  data/raw/financials/          template/long CSVs; Screener exports named <SYMBOL>_<consolidated|standalone>.xlsx
  data/raw/company_reports/<SYMBOL>/<doc_type>_<YYYY-MM-DD>[_title].pdf
  data/raw/global_trends/       trend CSVs
Files already imported (same SHA-256) are skipped automatically."""
from __future__ import annotations

import re
from pathlib import Path

from ..common.core import AlreadyImported, get_logger, path

log = get_logger("refresh")
DOC_RE = re.compile(r"^(annual_report|investor_presentation|earnings_call|announcement|board_outcome|other)[_-]+(\d{4}-\d{2}-\d{2})(?:[_-](.*))?$")


def folder_symbol(conn, folder: str) -> str:
    """Windows-safe folder names: `fetch` saves M&M as M_M. Map the folder back to the real NSE symbol."""
    sym = folder.upper()
    hit = conn.execute("SELECT 1 FROM companies WHERE current_symbol=?", (sym,)).fetchone()
    if not hit and "_" in sym:
        alt = sym.replace("_", "&")
        if conn.execute("SELECT 1 FROM companies WHERE current_symbol=?", (alt,)).fetchone():
            return alt
    return sym


def refresh(conn, analyse: bool = True) -> list[str]:
    from ..document_engine.documents import import_pdf
    from ..trend_engine.trends import import_trends, map_trends
    from .financials import import_financials
    from .master import import_master, import_sector_map
    from .prices import import_bhavcopy, import_index_prices

    raw = path("raw")
    log_lines: list[str] = []

    def attempt(desc, fn, *a, **kw):
        try:
            res = fn(*a, **kw)
            log_lines.append(f"imported {desc}: {res}")
            return True
        except AlreadyImported:
            return False
        except Exception as e:  # report and keep going: one bad file must not block the rest
            log.exception("refresh failed on %s", desc)
            log_lines.append(f"FAILED {desc}: {e}")
            return False

    def file_date(f: Path) -> str | None:  # EQUITY_L_2026-12-01.csv / EQUITY_L_20261201.csv -> as-of date of that master
        m = re.search(r"(\d{4})-?(\d{2})-?(\d{2})", f.stem)
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None

    nse = sorted((raw / "nse").glob("*.csv"), key=lambda f: (file_date(f) or "9999", f.name))
    for f in [f for f in nse if "SME" not in f.name.upper() and "EQUITY_L" in f.name.upper()]:
        attempt(f.name, import_master, conn, f, "MAIN", as_of=file_date(f))
    for f in [f for f in nse if "SME" in f.name.upper()]:
        attempt(f.name, import_master, conn, f, "SME", as_of=file_date(f))
    for f in [f for f in nse if "EQUITY_L" not in f.name.upper() and "SME" not in f.name.upper()]:
        if f.name.lower().startswith("ind_") or "sector" in f.name.lower():
            attempt(f.name, import_sector_map, conn, f)
        else:
            log_lines.append(f"skipped {f.name}: not a file this system uses (expected EQUITY_L, SME_EQUITY_L, ind_*list or *sector*)")
    prices = sorted(list((raw / "prices").glob("*.csv")) + list((raw / "prices").glob("*.zip")))
    for f in prices:
        if f.name.upper().startswith(("CMVOLT", "CF-FR")):
            log_lines.append(f"skipped {f.name}: not a price file")
        elif "NIFTY" in f.name.upper():
            attempt(f.name, import_index_prices, conn, f)
        else:
            attempt(f.name, import_bhavcopy, conn, f)
    for f in sorted((raw / "prices" / "indices").glob("ind_close_all_*.csv")):
        attempt(f.name, import_index_prices, conn, f)
    xdir = raw / "xbrl"
    if xdir.exists():
        from .xbrl import import_folder
        res = import_folder(conn, xdir)
        if res["imported"]:
            log_lines.append(f"imported XBRL results: {res}")
        elif res["failed"]:
            log_lines.append(f"XBRL: {res}")
    for f in sorted((raw / "financials").glob("*")):
        if f.suffix.lower() == ".csv":
            attempt(f.name, import_financials, conn, f)
        elif f.suffix.lower() in (".xlsx", ".xls"):
            m = re.match(r"^([A-Z0-9&\-]+)_(consolidated|standalone)", f.stem, re.I)
            if m:
                attempt(f.name, import_financials, conn, f, symbol=m.group(1).upper(), basis=m.group(2).lower())
            else:
                log_lines.append(f"skipped {f.name}: name it <SYMBOL>_<consolidated|standalone>.xlsx")
    for d in sorted(p for p in (raw / "company_reports").glob("*") if p.is_dir()):
        for f in sorted(d.glob("*.pdf")):
            m = DOC_RE.match(f.stem)
            if not m:
                log_lines.append(f"skipped {d.name}/{f.name}: name it <doc_type>_<YYYY-MM-DD>[_title].pdf")
                continue
            attempt(f"{d.name}/{f.name}", import_pdf, conn, f, folder_symbol(conn, d.name), m.group(1), m.group(2),
                    (m.group(3) or m.group(1)).replace("_", " ").title())
    new_trends = False
    for f in sorted((raw / "global_trends").glob("*.csv")):
        new_trends |= attempt(f.name, import_trends, conn, f)
    imported = any(l.startswith("imported") for l in log_lines)
    if imported:
        log_lines.append(f"trend mapping: {map_trends(conn)}")
        if analyse:
            from ..intelligence_engine.analysis import analyse_all
            res = analyse_all(conn)
            log_lines.append(f"re-analysed {len(res)} companies")
    else:
        log_lines.append("nothing new to import")
    return log_lines
