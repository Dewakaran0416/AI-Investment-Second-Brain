"""Financial statements import.

Accepted inputs (all amounts in ₹ crore, shares in crore, EPS in ₹):
1. Wide template  (templates/financials_template.csv): one row per company+basis+period, one column per metric.
2. Long format    : symbol, basis, period_type, period_end, metric, value [, unit, reported_on].
3. Screener.in "Export to Excel" workbook (sheet "Data Sheet") — best-effort adapter; verify against your export.

Rules enforced here
- consolidated and standalone are separate series (basis is mandatory);
- annual and quarterly are separate (period_type is mandatory);
- a blank cell is NULL (missing) — never zero; a known value is never overwritten by a missing one;
- a changed value for an existing period is a restatement: the old row is kept (is_current=0) and logged.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..common.core import (company_row, finish_source, fiscal_label, get_logger, norm_col, now, path, q, register_source,
                           to_date, to_float)

log = get_logger("data.financials")

METRICS = {
    "revenue": "Revenue from operations", "ebitda": "EBITDA (operating profit before D&A)", "depreciation": "Depreciation & amortisation",
    "interest": "Finance cost", "other_income": "Other income", "pbt": "Profit before tax", "tax": "Tax expense",
    "pat": "Profit after tax (attributable)", "eps": "Diluted EPS (₹)", "total_debt": "Total borrowings",
    "cash": "Cash & equivalents (+ liquid investments)", "cfo": "Cash flow from operations", "capex": "Capital expenditure (positive number)",
    "total_equity": "Total shareholders' equity", "shares_outstanding": "Shares outstanding (crore)",
    "total_assets": "Total assets", "order_book": "Order book (if disclosed)",
}
ALIASES = {
    "SALES": "revenue", "REVENUE_FROM_OPERATIONS": "revenue", "NET_SALES": "revenue", "TOTAL_REVENUE": "revenue", "REVENUE": "revenue",
    "OPERATING_PROFIT": "ebitda", "EBITDA": "ebitda", "DEPRECIATION": "depreciation", "D_A": "depreciation",
    "INTEREST": "interest", "FINANCE_COST": "interest", "FINANCE_COSTS": "interest", "OTHER_INCOME": "other_income",
    "PROFIT_BEFORE_TAX": "pbt", "PBT": "pbt", "TAX": "tax", "NET_PROFIT": "pat", "PAT": "pat", "PROFIT_AFTER_TAX": "pat",
    "EPS": "eps", "EPS_IN_RS": "eps", "BORROWINGS": "total_debt", "TOTAL_DEBT": "total_debt", "CASH_BANK": "cash",
    "CASH": "cash", "CASH_FROM_OPERATING_ACTIVITY": "cfo", "CFO": "cfo", "CAPEX": "capex", "TOTAL_EQUITY": "total_equity",
    "SHARES_OUTSTANDING": "shares_outstanding", "TOTAL_ASSETS": "total_assets", "ORDER_BOOK": "order_book",
}
KEY_COLS = {"SYMBOL": "symbol", "ISIN": "isin", "BASIS": "basis", "PERIOD_TYPE": "period_type", "PERIOD_END": "period_end",
            "METRIC": "metric", "VALUE": "value", "UNIT": "unit", "REPORTED_ON": "reported_on"}


# ------------------------------------------------------------------------------------------------ readers
def read_table(file: Path) -> pd.DataFrame:
    """Return long format: symbol, basis, period_type, period_end, metric, value, reported_on."""
    df = pd.read_csv(file, dtype=str, keep_default_na=False) if file.suffix.lower() == ".csv" else pd.read_excel(file, dtype=str)
    df.columns = [KEY_COLS.get(norm_col(c), ALIASES.get(norm_col(c), str(c).strip().lower())) for c in df.columns]
    for c in ("basis", "period_type", "period_end"):
        if c not in df.columns:
            raise ValueError(f"{file.name}: column '{c}' is required (consolidated/standalone, annual/quarterly, date)")
    if "symbol" not in df.columns and "isin" not in df.columns:
        raise ValueError(f"{file.name}: needs a symbol or isin column")
    ident = "symbol" if "symbol" in df.columns else "isin"
    if {"metric", "value"} <= set(df.columns):
        long = df.rename(columns={ident: "ident"})
    else:
        metric_cols = [c for c in df.columns if c in METRICS]
        unknown = [c for c in df.columns if c not in METRICS and c not in (ident, "basis", "period_type", "period_end", "reported_on", "unit", "symbol", "isin", "name")]
        if unknown:
            log.warning("%s: ignored unknown columns %s", file.name, unknown)
        long = df.melt(id_vars=[ident, "basis", "period_type", "period_end"] + (["reported_on"] if "reported_on" in df.columns else []),
                       value_vars=metric_cols, var_name="metric", value_name="value").rename(columns={ident: "ident"})
    if "reported_on" not in long.columns:
        long["reported_on"] = None
    return long[["ident", "basis", "period_type", "period_end", "metric", "value", "reported_on"]]


def read_screener(file: Path, symbol: str, basis: str) -> pd.DataFrame:
    """Best-effort reader for Screener.in's Excel export ('Data Sheet'). Labels it does not recognise are skipped and
    reported. EBITDA is derived as PBT + interest + depreciation - other income. Capex is not in this export (left missing)."""
    raw = pd.read_excel(file, sheet_name="Data Sheet", header=None, dtype=object)
    sections = {"PROFIT & LOSS": "annual", "QUARTERS": "quarterly", "BALANCE SHEET": "annual", "CASH FLOW:": "annual"}
    pl_map = {"sales": "revenue", "other income": "other_income", "depreciation": "depreciation", "interest": "interest",
              "profit before tax": "pbt", "tax": "tax", "net profit": "pat", "operating profit": "ebitda"}
    bs_map = {"borrowings": "total_debt", "cash & bank": "cash", "total": "total_assets"}
    cf_map = {"cash from operating activity": "cfo"}
    out, unmatched = [], set()
    section, dates, period_type = None, [], "annual"
    equity_parts: dict[str, dict] = {}
    for _, row in raw.iterrows():
        label = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
        up = label.upper()
        if up in sections:
            section, period_type, dates = up, sections[up], []
            continue
        if section is None or not label:
            continue
        if label.lower() == "report date":
            dates = [to_date(v) if not isinstance(v, pd.Timestamp) else v.date().isoformat() for v in row.iloc[1:]]
            continue
        lk = label.lower().rstrip(":").strip()
        mapping = pl_map if section in ("PROFIT & LOSS", "QUARTERS") else bs_map if section == "BALANCE SHEET" else cf_map
        values = list(row.iloc[1:])
        if section == "BALANCE SHEET" and lk in ("equity share capital", "reserves"):
            for d, v in zip(dates, values):
                if d:
                    equity_parts.setdefault(d, {})[lk] = to_float(v)
            continue
        if section == "BALANCE SHEET" and lk == "no. of equity shares":
            for d, v in zip(dates, values):
                if d and to_float(v) is not None:
                    out.append((d, "annual", "shares_outstanding", to_float(v) / 1e7))
            continue
        if section == "BALANCE SHEET" and lk == "total" and any(m[2] == "total_assets" for m in out):
            continue  # the second "Total" (assets side) repeats the first
        metric = mapping.get(lk)
        if not metric:
            unmatched.add(f"{section}: {label}")
            continue
        for d, v in zip(dates, values):
            if d:
                out.append((d, period_type, metric, to_float(v)))
    for d, parts in equity_parts.items():
        a, b = parts.get("equity share capital"), parts.get("reserves")
        out.append((d, "annual", "total_equity", None if a is None or b is None else a + b))
    if unmatched:
        log.info("Screener adapter skipped labels: %s", sorted(unmatched))
    long = pd.DataFrame(out, columns=["period_end", "period_type", "metric", "value"])
    long = long.drop_duplicates(["period_end", "period_type", "metric"], keep="first")
    # derived metrics, flagged in the log
    wide = long.pivot_table(index=["period_end", "period_type"], columns="metric", values="value", aggfunc="first", dropna=False)
    extra = []
    for (d, pt), r in wide.iterrows():
        if pd.isna(r.get("ebitda", float("nan"))):
            parts = [r.get(k) for k in ("pbt", "interest", "depreciation", "other_income")]
            if all(p is not None and not pd.isna(p) for p in parts):
                extra.append((d, pt, "ebitda", parts[0] + parts[1] + parts[2] - parts[3]))
        sh = wide.loc[(d, "annual")]["shares_outstanding"] if (d, "annual") in wide.index and "shares_outstanding" in wide.columns else None
        if pt == "annual" and sh is not None and not pd.isna(sh) and sh and not pd.isna(r.get("pat", float("nan"))):
            extra.append((d, pt, "eps", r["pat"] / sh))
    if extra:
        long = pd.concat([long, pd.DataFrame(extra, columns=long.columns)], ignore_index=True)
    long["ident"], long["basis"], long["reported_on"] = symbol, basis, None
    return long[["ident", "basis", "period_type", "period_end", "metric", "value", "reported_on"]]


# ------------------------------------------------------------------------------------------------ loader
def import_financials(conn, file: str | Path, label: str | None = None, fmt: str = "auto", symbol: str | None = None,
                      basis: str | None = None, force: bool = False) -> dict:
    file = Path(file)
    if fmt == "screener" or (fmt == "auto" and file.suffix.lower() in (".xlsx", ".xls") and _has_sheet(file, "Data Sheet")):
        if not symbol or not basis:
            raise ValueError("Screener export needs --symbol and --basis (consolidated|standalone)")
        long = read_screener(file, symbol, basis)
        fmt = "screener"
    else:
        long = read_table(file)
    src = register_source(conn, "financials", file, label or f"Financials {file.name} ({fmt})", force=force)
    stats = load_long(conn, long, src)
    stats["warnings"] = period_warnings(conn)
    conn.commit()
    export_financials(conn)
    return stats


def load_long(conn, long: pd.DataFrame, src: int, cid_override: int | None = None) -> dict:
    """Load long-format rows (ident, basis, period_type, period_end, metric, value, reported_on) with the
    missing-is-not-zero and restatement rules. Shared by every financials importer (CSV, Screener, XBRL)."""
    stats = {"rows": len(long), "inserted": 0, "unchanged": 0, "restated": 0, "gap_filled": 0, "kept_known": 0,
             "missing_values": 0, "rejected": 0, "unknown_company": set(), "warnings": []}
    for r in long.itertuples(index=False):
        basis_ = str(r.basis).strip().lower()
        ptype = str(r.period_type).strip().lower()
        metric = ALIASES.get(norm_col(r.metric), str(r.metric).strip().lower())
        pend = to_date(r.period_end)
        if basis_ not in ("consolidated", "standalone") or ptype not in ("annual", "quarterly") or not pend or metric not in METRICS:
            stats["rejected"] += 1
            continue
        try:
            cid = cid_override or company_row(conn, r.ident)["company_id"]
        except KeyError:
            stats["unknown_company"].add(str(r.ident))
            continue
        val = to_float(r.value)
        stats["missing_values"] += val is None
        cur = conn.execute("SELECT id, value, source_id FROM financial_results WHERE company_id=? AND basis=? AND period_type=?"
                           " AND period_end=? AND metric=? AND is_current=1", (cid, basis_, ptype, pend, metric)).fetchone()
        unit = "INR" if metric == "eps" else "crore" if metric == "shares_outstanding" else "INR crore"
        ins = ("INSERT INTO financial_results (company_id, basis, period_type, period_end, fiscal_label, metric, value, unit,"
               " is_current, source_id, reported_on, imported_at) VALUES (?,?,?,?,?,?,?,?,1,?,?,?)")
        args = (cid, basis_, ptype, pend, fiscal_label(pend, ptype), metric, val, unit, src, to_date(r.reported_on), now())
        if cur is None:
            conn.execute(ins, args)
            stats["inserted"] += 1
        elif val is None:
            stats["kept_known" if cur["value"] is not None else "unchanged"] += 1
        elif cur["value"] is None:
            conn.execute("UPDATE financial_results SET is_current=0 WHERE id=?", (cur["id"],))
            conn.execute(ins, args)
            stats["gap_filled"] += 1
        elif abs(cur["value"] - val) <= 1e-6 * max(1.0, abs(val)):
            stats["unchanged"] += 1
        else:
            conn.execute("UPDATE financial_results SET is_current=0 WHERE id=?", (cur["id"],))
            conn.execute(ins, args)
            conn.execute("INSERT INTO restatements (company_id, basis, period_type, period_end, metric, old_value, new_value,"
                         " old_source_id, new_source_id, detected_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (cid, basis_, ptype, pend, metric, cur["value"], val, cur["source_id"], src, now()))
            stats["restated"] += 1
    stats["unknown_company"] = sorted(stats["unknown_company"])
    finish_source(conn, src, stats["rows"], stats["inserted"] + stats["restated"] + stats["gap_filled"],
                  f"unknown companies: {stats['unknown_company']}" if stats["unknown_company"] else None)
    return stats


def period_warnings(conn) -> list[str]:
    """Flag fiscal-year-end changes (comparing FYE-Dec with FY-Mar periods would be wrong)."""
    out = []
    df = q(conn, "SELECT DISTINCT f.company_id, c.current_symbol, f.basis, f.period_end FROM financial_results f"
                 " JOIN companies c ON c.company_id=f.company_id WHERE f.period_type='annual' AND f.is_current=1")
    if df.empty:
        return out
    df["month"] = pd.to_datetime(df["period_end"]).dt.month
    for (cid, sym, basis), g in df.groupby(["company_id", "current_symbol", "basis"]):
        if g["month"].nunique() > 1:
            out.append(f"{sym} ({basis}): annual periods end in different months {sorted(g['month'].unique())} — "
                       "growth rates across the change are not computed")
    return out


def load_financials(conn, company_id: int, period_type: str = "annual", basis: str | None = None,
                    as_of: str | None = None) -> tuple[pd.DataFrame, str | None]:
    """Wide table (index period_end) of current values for ONE basis. Preference: consolidated, else standalone.
    With as_of, only periods whose results would have been public by then are returned (point-in-time)."""
    from ..common.core import settings
    lag = settings()["results_lag_days"][period_type]
    df = q(conn, "SELECT basis, period_end, metric, value FROM financial_results WHERE company_id=? AND period_type=? AND is_current=1",
           (company_id, period_type))
    if df.empty:
        return pd.DataFrame(), None
    if as_of:
        df = df[pd.to_datetime(df["period_end"]) + pd.Timedelta(days=lag) <= pd.Timestamp(as_of)]
    if basis is None:
        bases = set(df["basis"])
        basis = "consolidated" if "consolidated" in bases else ("standalone" if "standalone" in bases else None)
    df = df[df["basis"] == basis]
    if df.empty:
        return pd.DataFrame(), basis
    wide = df.pivot_table(index="period_end", columns="metric", values="value", aggfunc="first", dropna=False)
    wide = wide.reindex(columns=sorted(set(wide.columns) | set(METRICS)))
    wide.index = pd.to_datetime(wide.index)
    return wide.sort_index().astype(float), basis


def export_financials(conn) -> Path:
    out = path("processed") / "financials.csv"
    q(conn, "SELECT c.current_symbol AS symbol, f.basis, f.period_type, f.period_end, f.fiscal_label, f.metric, f.value, f.unit,"
            " f.source_id FROM financial_results f JOIN companies c ON c.company_id=f.company_id WHERE f.is_current=1"
            " ORDER BY symbol, f.basis, f.period_type, f.period_end, f.metric").to_csv(out, index=False)
    return out


def _has_sheet(file: Path, name: str) -> bool:
    try:
        return name in pd.ExcelFile(file).sheet_names
    except Exception:
        return False


def write_template(dest: str | Path) -> Path:
    dest = Path(dest)
    cols = ["symbol", "basis", "period_type", "period_end", "reported_on"] + list(METRICS)
    pd.DataFrame(columns=cols).to_csv(dest, index=False)
    return dest
