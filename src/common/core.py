"""Shared plumbing: settings, paths, logging, database, provenance and small numeric helpers."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[2]
_SETTINGS: dict | None = None


# ---------------------------------------------------------------- settings / paths / logging
def settings(reload: bool = False) -> dict:
    global _SETTINGS
    if _SETTINGS is None or reload:
        _SETTINGS = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    return _SETTINGS


def path(key: str) -> Path:
    p = ROOT / settings()["paths"][key]
    (p.parent if p.suffix else p).mkdir(parents=True, exist_ok=True)
    return p


def get_logger(name: str = "brain") -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        log.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        fh = logging.FileHandler(path("logs") / "investment_brain.log", encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
        sh = logging.StreamHandler()
        sh.setLevel(logging.WARNING)
        sh.setFormatter(fmt)
        log.addHandler(sh)
    return log


# ---------------------------------------------------------------- database
def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else path("db")
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript((Path(__file__).parent / "schema.sql").read_text(encoding="utf-8"))
    return conn


def q(conn: sqlite3.Connection, sql: str, params: Iterable = ()) -> pd.DataFrame:
    return pd.read_sql_query(sql, conn, params=list(params))


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today() -> str:
    return date.today().isoformat()


def sha256(file: str | Path) -> str:
    h = hashlib.sha256()
    with open(file, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class AlreadyImported(Exception):
    pass


def register_source(conn, source_type: str, file: str | Path | None, label: str, reporting_date: str | None = None,
                    force: bool = False, notes: str | None = None) -> int:
    """Create a provenance row. Re-importing the identical file is refused unless force=True."""
    digest = sha256(file) if file else None
    if digest:
        row = conn.execute("SELECT source_id FROM data_sources WHERE file_sha256=?", (digest,)).fetchone()
        if row and not force:
            raise AlreadyImported(f"{Path(file).name} was already imported (source_id {row['source_id']}). Use --force to re-import.")
        if row and force:
            conn.execute("UPDATE data_sources SET file_sha256=NULL WHERE source_id=?", (row["source_id"],))
    cur = conn.execute(
        "INSERT INTO data_sources (source_type, source_label, file_name, file_sha256, reporting_date, imported_at, notes)"
        " VALUES (?,?,?,?,?,?,?)",
        (source_type, label, Path(file).name if file else None, digest, reporting_date, now(), notes))
    return cur.lastrowid


def finish_source(conn, source_id: int, rows_read: int, rows_loaded: int, notes: str | None = None) -> None:
    conn.execute("UPDATE data_sources SET rows_read=?, rows_loaded=?, notes=COALESCE(?, notes) WHERE source_id=?",
                 (rows_read, rows_loaded, notes, source_id))


def start_run(conn, run_type: str, params: dict, as_of: str | None = None) -> int:
    cur = conn.execute("INSERT INTO model_runs (run_type, version, params_json, as_of, started_at, status) VALUES (?,?,?,?,?, 'running')",
                       (run_type, settings()["version"], json.dumps(params, default=str), as_of, now()))
    return cur.lastrowid


def finish_run(conn, run_id: int, status: str = "ok", notes: str | None = None) -> None:
    conn.execute("UPDATE model_runs SET finished_at=?, status=?, notes=? WHERE run_id=?", (now(), status, notes, run_id))


# ---------------------------------------------------------------- normalisation helpers
def norm_col(c: Any) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", str(c).strip().upper()).strip("_")


def norm_name(s: str) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", str(s).upper())
    s = re.sub(r"\b(LIMITED|LTD|PRIVATE|PVT|THE|AND|CO|COMPANY|INDIA|CORPORATION|CORP)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def to_date(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() in ("", "-", "nan", "NaT"):
        return None
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(v).date().isoformat()
    s = str(v).strip()
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):          # ISO: never day-first
            return pd.Timestamp(s[:10]).date().isoformat()
        if re.match(r"^\d{8}$", s):                      # 20261201
            return pd.to_datetime(s, format="%Y%m%d").date().isoformat()
        return pd.to_datetime(s, dayfirst=True).date().isoformat()  # 01-12-2026, 01-DEC-2026, 1 Dec 2026
    except (ValueError, TypeError):
        return None


def to_float(v) -> float | None:
    """Parse a number. Blank, '-', 'NA' -> None (missing). Never converts missing to zero."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if (isinstance(v, float) and math.isnan(v)) else float(v)
    s = str(v).strip().replace(",", "").replace("₹", "")
    if s in ("", "-", "--", "NA", "N/A", "na", "nan", "None"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        x = float(s)
        return -x if neg else x
    except ValueError:
        return None


def fiscal_label(period_end: str, period_type: str = "annual") -> str:
    """Indian fiscal labels. Mar-2025 year end -> FY2025; Dec-2024 quarter -> Q3FY2025.
    Non-March year ends are labelled explicitly (FYE-Dec2024) so they are never confused with Indian FYs."""
    d = pd.Timestamp(period_end)
    if period_type == "annual":
        return f"FY{d.year}" if d.month == 3 else f"FYE-{d.strftime('%b%Y')}"
    if d.month in (3, 6, 9, 12):
        fy = d.year + (1 if d.month > 3 else 0)
        q_ = {6: 1, 9: 2, 12: 3, 3: 4}[d.month]
        return f"Q{q_}FY{fy}"
    return f"Q-{d.strftime('%b%Y')}"


def fy_of_date(d: str | date) -> int:
    d = pd.Timestamp(d)
    return d.year + (1 if d.month > 3 else 0)


def safe_div(a, b):
    if a is None or b is None:
        return None
    try:
        if math.isnan(a) or math.isnan(b) or b == 0:
            return None
    except TypeError:
        return None
    return a / b


def cagr(start, end, years):
    """Undefined (None) when either end is missing or non-positive — growth from a loss is not a rate."""
    if start is None or end is None or years is None or years <= 0:
        return None
    if any(isinstance(x, float) and math.isnan(x) for x in (start, end)):
        return None
    if start <= 0 or end <= 0:
        return None
    return (end / start) ** (1 / years) - 1


def clean(x):
    """JSON-safe value: NaN/inf -> None, numpy -> python, rounded floats."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if hasattr(x, "item") and not isinstance(x, (str, bytes)):
        try:
            x = x.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(x, float):
        return None if (math.isnan(x) or math.isinf(x)) else round(x, 6)
    if isinstance(x, (pd.Timestamp, datetime, date)):
        return x.isoformat()[:10]
    return x


def is_financial_sector(*texts: str | None) -> bool:
    words = settings().get("financial_sector_keywords", [])
    blob = " ".join(t for t in texts if t).lower()
    return any(w in blob for w in words)


def company_row(conn, symbol_or_id) -> sqlite3.Row:
    """Resolve a company by current symbol, any historical symbol, ISIN or id."""
    s = str(symbol_or_id).strip().upper()
    if s.isdigit():
        r = conn.execute("SELECT * FROM companies WHERE company_id=?", (int(s),)).fetchone()
        if r:
            return r
    r = conn.execute("SELECT * FROM companies WHERE current_symbol=? OR current_isin=?", (s, s)).fetchone()
    if r:
        return r
    r = conn.execute("SELECT c.* FROM security_history h JOIN companies c ON c.company_id=h.company_id"
                     " WHERE h.symbol=? ORDER BY h.valid_from DESC LIMIT 1", (s,)).fetchone()
    if r:
        return r
    raise KeyError(f"No company found for '{symbol_or_id}'. Import the NSE master first.")
