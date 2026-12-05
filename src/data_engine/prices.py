"""Daily prices from NSE bhavcopy files (legacy cm*bhav.csv and the UDiFF BhavCopy_NSE_CM_*.csv format),
plus index closes (e.g. NIFTY 50 historical CSV) for benchmarking. One file may hold one day or many days."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..common.core import finish_source, get_logger, norm_col, path, q, register_source, settings, to_date, to_float

log = get_logger("data.prices")

PRICE_ALIASES = {
    # legacy bhavcopy
    "SYMBOL": "symbol", "SERIES": "series", "OPEN": "open", "HIGH": "high", "LOW": "low", "CLOSE": "close",
    "PREVCLOSE": "prev_close", "TOTTRDQTY": "volume", "TOTTRDVAL": "turnover", "TIMESTAMP": "trade_date", "ISIN": "isin",
    # sec_bhavdata_full style
    "DATE1": "trade_date", "OPEN_PRICE": "open", "HIGH_PRICE": "high", "LOW_PRICE": "low", "CLOSE_PRICE": "close",
    "PREV_CLOSE": "prev_close", "TTL_TRD_QNTY": "volume", "TURNOVER_LACS": "turnover_lacs",
    # UDiFF
    "TRADDT": "trade_date", "TCKRSYMB": "symbol", "SCTYSRS": "series", "OPNPRIC": "open", "HGHPRIC": "high",
    "LWPRIC": "low", "CLSPRIC": "close", "PRVSCLSGPRIC": "prev_close", "TTLTRADGVOL": "volume", "TTLTRFVAL": "turnover",
    # generic
    "DATE": "trade_date", "TRADE_DATE": "trade_date", "VOLUME": "volume",
}


def read_bhavcopy(file: str | Path) -> pd.DataFrame:
    df = pd.read_csv(file, dtype=str, keep_default_na=False)
    df.columns = [PRICE_ALIASES.get(norm_col(c), norm_col(c).lower()) for c in df.columns]
    need = {"symbol", "close", "trade_date"}
    if need - set(df.columns):
        raise ValueError(f"{Path(file).name}: not a bhavcopy, missing {sorted(need - set(df.columns))}")
    if "series" not in df.columns:
        df["series"] = "EQ"
    if "turnover_lacs" in df.columns and "turnover" not in df.columns:
        df["turnover"] = df["turnover_lacs"].map(lambda v: (to_float(v) or 0) * 1e5 if to_float(v) is not None else None)
    for c in ("symbol", "series"):
        df[c] = df[c].str.strip().str.upper()
    if "isin" in df.columns:
        df["isin"] = df["isin"].str.strip().str.upper()
    df["trade_date"] = df["trade_date"].map(to_date)
    for c in ("open", "high", "low", "close", "prev_close", "volume", "turnover"):
        df[c] = df[c].map(to_float) if c in df.columns else None
    return df[df["trade_date"].notna() & df["close"].notna()]


def import_bhavcopy(conn, file: str | Path, label: str | None = None, force: bool = False) -> dict:
    df = read_bhavcopy(file)
    u = settings()["universe"]
    df = df[df["series"].isin(u["main_series"] + u["sme_series"])]
    dates = sorted(df["trade_date"].unique())
    src = register_source(conn, "bhavcopy", file, label or f"NSE bhavcopy {Path(file).name}", dates[-1] if dates else None, force)
    sec = q(conn, "SELECT isin, symbol FROM securities WHERE is_equity=1")
    sym_to_isin = dict(zip(sec["symbol"], sec["isin"]))
    known_isins = set(sec["isin"])
    loaded = unmatched = 0
    rows = []
    for r in df.itertuples(index=False):
        isin = getattr(r, "isin", None) if "isin" in df.columns else None
        if not isin or isin not in known_isins:
            isin = sym_to_isin.get(r.symbol)
        if not isin:
            unmatched += 1
            continue
        rows.append((isin, r.trade_date, r.symbol, r.series, r.open, r.high, r.low, r.close, r.prev_close,
                     r.volume, r.turnover, src))
    conn.executemany("INSERT OR REPLACE INTO prices_daily (isin, trade_date, symbol, series, open, high, low, close, prev_close,"
                     " volume, turnover, source_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    loaded = len(rows)
    finish_source(conn, src, len(df), loaded, f"{unmatched} rows not in the equity master (ETFs, bonds, rights entitlements, or a newer listing)" if unmatched else None)
    conn.commit()
    export_market_snapshot(conn)
    return {"rows": len(df), "loaded": loaded, "unmatched": unmatched, "dates": f"{dates[0]}..{dates[-1]}" if dates else ""}


def import_index_prices(conn, file: str | Path, index_name: str | None = None, label: str | None = None, force: bool = False) -> dict:
    index_name = index_name or settings()["validation"]["benchmark"]
    df = pd.read_csv(file, dtype=str, keep_default_na=False)
    cols = {norm_col(c): c for c in df.columns}
    if "INDEX_NAME" in cols:  # NSE ind_close_all_DDMMYYYY.csv: every index for one day -> keep the benchmark row
        df = df[df[cols["INDEX_NAME"]].str.strip().str.upper() == index_name.upper()]
    dcol = next((cols[k] for k in ("DATE", "INDEX_DATE", "TIMESTAMP", "TRADE_DATE", "HISTORICALDATE") if k in cols), None)
    ccol = next((cols[k] for k in ("CLOSE", "CLOSING_INDEX_VALUE", "CLOSE_INDEX_VALUE", "CLOSING_VALUE") if k in cols), None)
    if not dcol or not ccol:
        raise ValueError("Index file needs a date column and a close column")
    src = register_source(conn, "index_prices", file, label or f"{index_name} closes {Path(file).name}", force=force)
    rows = [(index_name, to_date(d), to_float(c), src) for d, c in zip(df[dcol], df[ccol]) if to_date(d) and to_float(c) is not None]
    conn.executemany("INSERT OR REPLACE INTO index_prices (index_name, trade_date, close, source_id) VALUES (?,?,?,?)", rows)
    finish_source(conn, src, len(df), len(rows))
    conn.commit()
    return {"rows": len(df), "loaded": len(rows), "index": index_name}


def latest_price(conn, company_id: int, as_of: str | None = None) -> tuple[float | None, str | None]:
    sql = ("SELECT p.close, p.trade_date FROM prices_daily p JOIN securities s ON s.isin=p.isin WHERE s.company_id=?"
           + (" AND p.trade_date<=?" if as_of else "") + " ORDER BY p.trade_date DESC LIMIT 1")
    r = conn.execute(sql, (company_id, as_of) if as_of else (company_id,)).fetchone()
    return (r["close"], r["trade_date"]) if r else (None, None)


def price_series(conn, company_id: int, start: str | None = None, end: str | None = None) -> pd.Series:
    df = q(conn, "SELECT p.trade_date, p.close FROM prices_daily p JOIN securities s ON s.isin=p.isin WHERE s.company_id=?"
           " AND p.trade_date>=COALESCE(?, '0000') AND p.trade_date<=COALESCE(?, '9999') ORDER BY p.trade_date",
           (company_id, start, end))
    return pd.Series(df["close"].values, index=pd.to_datetime(df["trade_date"]), dtype=float)


def export_market_snapshot(conn) -> Path:
    out = path("processed") / "market_snapshot.csv"
    q(conn, "SELECT c.company_id, c.current_symbol AS symbol, c.name, p.trade_date, p.close, p.volume"
            " FROM companies c JOIN securities s ON s.company_id=c.company_id AND s.status='active'"
            " JOIN prices_daily p ON p.isin=s.isin"
            " WHERE p.trade_date=(SELECT MAX(trade_date) FROM prices_daily p2 WHERE p2.isin=s.isin)").to_csv(out, index=False)
    return out
