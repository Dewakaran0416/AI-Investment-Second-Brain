"""Downloader — the ONLY part of the system that uses the internet. Run it, then everything else works offline.

    python main.py fetch                         # NIFTY 500: masters, sectors, 1 year of prices, 5 years of results
    python main.py fetch --universe nifty50      # quicker first run
    python main.py fetch --symbols TCS,INFY,HDFCBANK
    python main.py fetch --only prices --days 30
    python main.py fetch --universe all          # every listed company incl. SME (overnight)
    python main.py fetch --universe nifty50 --reports 2   # + the last 2 annual reports per company (PDF, ~10-20 MB each)

Files land in data/raw/ exactly where `refresh` expects them; already-downloaded files are skipped, so an interrupted
run just resumes. Requests are spaced out (polite rate) — NSE blocks clients that hammer it."""
from __future__ import annotations

import csv
import gzip
import http.cookiejar
import io
import json
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from ..common.core import get_logger, path, q

log = get_logger("fetch")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
URLS = {
    "home": "https://www.nseindia.com/",
    "equity_l": "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "sme_l": "https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv",
    "nifty500": "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
    "nifty50": "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
    "totalmarket": "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
    "microcap250": "https://www.niftyindices.com/IndexConstituent/ind_niftymicrocap250_list.csv",
    "bhav": "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip",
    "ind_close": "https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv",
    "results": "https://www.nseindia.com/api/corporates-financial-results?index={index}&symbol={symbol}&period={period}",
    # since SEBI's Integrated Filing (2025) results are published here; the legacy list above stops at Dec 2024
    "integrated": ("https://www.nseindia.com/api/integrated-filing-results?index={index}&symbol={symbol}"
                   "&from_date={start}&to_date={end}&page={page}&size=20"),
    "quote": "https://www.nseindia.com/api/quote-equity?symbol={symbol}",
    "annual_reports": "https://www.nseindia.com/api/annual-reports?index={index}&symbol={symbol}",
}


class NSEClient:
    def __init__(self, delay: float = 0.6):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.delay = delay
        self._warm = False

    def _req(self, url: str, referer: str = "https://www.nseindia.com/") -> urllib.request.Request:
        return urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip",
            "Referer": referer, "Connection": "keep-alive"})

    def warm(self):
        """NSE's API needs the cookies its home page sets."""
        try:
            self.opener.open(self._req(URLS["home"]), timeout=20).read()
            self.opener.open(self._req("https://www.nseindia.com/companies-listing/corporate-filings-financial-results"), timeout=20).read()
        except Exception as e:
            log.warning("NSE warm-up failed: %s", e)
        self._warm = True

    def get(self, url: str, retries: int = 3, api: bool = False, referer: str | None = None) -> bytes | None:
        """Returns bytes, or None for 404 (e.g. a market holiday). Raises after repeated failures."""
        if api and not self._warm:
            self.warm()
        for attempt in range(retries):
            time.sleep(self.delay * (1 + attempt))
            try:
                req = self._req(url, referer) if referer else self._req(url)
                with self.opener.open(req, timeout=30) as r:
                    data = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        data = gzip.decompress(data)
                    return data
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (401, 403) and api:
                    self.warm()  # cookies expired
                last = e
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = e
        raise RuntimeError(f"{url}: {last}")


def _save(dest: Path, data: bytes) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


# ------------------------------------------------------------------------------------------------ pieces
def fetch_masters(c: NSEClient, report: list) -> None:
    today = date.today().isoformat()
    for key, name in (("equity_l", f"EQUITY_L_{today}.csv"), ("sme_l", f"SME_EQUITY_L_{today}.csv")):
        dest = path("raw") / "nse" / name
        if dest.exists():
            continue
        try:
            data = c.get(URLS[key])
            report.append(f"{name}: " + ("saved" if data and _save(dest, data) else "not found"))
        except Exception as e:
            report.append(f"{name}: FAILED ({e}) — download it in the browser instead")


def fetch_sectors(c: NSEClient, report: list) -> None:
    """NIFTY 500 + Total Market (750) + Microcap 250 = sector/industry for ~1,000 companies. The rest get NSE's own
    industry classification from fetch_industry (one call per company)."""
    for key, name in (("nifty500", "ind_nifty500list.csv"), ("totalmarket", "ind_niftytotalmarket_list.csv"),
                      ("microcap250", "ind_niftymicrocap250_list.csv")):
        dest = path("raw") / "nse" / name
        try:
            data = c.get(URLS[key])
            if data:
                _save(dest, data)
                report.append(f"{name}: saved")
        except Exception as e:
            report.append(f"{name}: FAILED ({e})")


def fetch_industry(c: NSEClient, symbols: list[str], report: list) -> None:
    """NSE's 4-level classification (macro / sector / industry / basic industry) for every company in the universe.
    Written as ind_nse_industry.csv; `refresh` imports it after the index lists, so the finer basic industry wins."""
    dest = path("raw") / "nse" / "ind_nse_industry.csv"
    have = {}
    if dest.exists():
        old = pd.read_csv(dest, dtype=str, keep_default_na=False)
        have = {r["Symbol"]: r for r in old.to_dict("records")}
    todo = [s for s in symbols if s not in have]
    got = failed = 0
    for i, sym in enumerate(todo, 1):
        try:
            data = c.get(URLS["quote"].format(symbol=urllib.request.quote(sym)), api=True, retries=2,
                         referer=f"https://www.nseindia.com/get-quotes/equity?symbol={urllib.request.quote(sym)}")
            info = (json.loads(data.decode("utf-8", "replace")) if data else {}).get("industryInfo") or {}
            if info.get("basicIndustry") or info.get("industry"):
                have[sym] = {"Symbol": sym, "Sector": info.get("sector") or info.get("macro") or "",
                             "Industry": info.get("basicIndustry") or info.get("industry") or "",
                             "Macro": info.get("macro") or "", "NSE Industry": info.get("industry") or ""}
                got += 1
        except Exception as e:
            failed += 1
            log.warning("industry %s: %s", sym, e)
            if failed >= 10 and got == 0:
                report.append("industry classification: NSE refused the quote API (403) — skipped. Sector still comes from the"
                              " NIFTY index lists (~1,000 companies); for others copy templates\\sector_map_template.csv to data\\raw\\nse\\my_sector_map.csv and fill it in.")
                return
        if i % 50 == 0 or i == len(todo):
            print(f"  industry {i}/{len(todo)}")
            _write_industry(dest, have)
    _write_industry(dest, have)
    report.append(f"industry classification: {got} new, {len(have)} total, {failed} failures")


def _write_industry(dest: Path, have: dict) -> None:
    if have:
        dest.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(list(have.values()), columns=["Symbol", "Sector", "Industry", "Macro", "NSE Industry"]).to_csv(dest, index=False)


def trading_days(start: date, end: date):
    d = start
    while d <= end:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def fetch_prices(c: NSEClient, days: int, report: list) -> None:
    out = path("raw") / "prices"
    idx_out = out / "indices"
    end = date.today()
    got = holidays = failed = 0
    for d in trading_days(end - timedelta(days=days), end):
        bhav = out / f"BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
        ind = idx_out / f"ind_close_all_{d:%d%m%Y}.csv"
        try:
            if not bhav.exists():
                data = c.get(URLS["bhav"].format(d=d))
                if data is None:
                    holidays += 1
                    continue
                _save(bhav, data)
                got += 1
            if not ind.exists():
                data = c.get(URLS["ind_close"].format(d=d), retries=1)
                if data:
                    _save(ind, data)
        except Exception as e:
            failed += 1
            log.warning("price fetch %s: %s", d, e)
            if failed >= 5 and got == 0:
                report.append(f"prices: STOPPED — NSE refused 5 requests in a row ({e}). Try again later or download bhavcopies in the browser.")
                return
    report.append(f"prices: {got} new daily bhavcopies, {holidays} holidays/no-file days, {failed} failures")


def universe(conn, which: str, symbols: list[str] | None) -> list[str]:
    if symbols:
        return [s.strip().upper() for s in symbols if s.strip()]
    if which == "watchlist":
        return list(q(conn, "SELECT c.current_symbol FROM watchlist w JOIN companies c USING(company_id)")["current_symbol"])
    if which in ("all", "main", "sme"):
        seg = {"all": "('MAIN','SME')", "main": "('MAIN')", "sme": "('SME')"}[which]
        syms = list(q(conn, f"SELECT current_symbol FROM companies WHERE status='active' AND segment IN {seg}"
                            " ORDER BY segment, current_symbol")["current_symbol"])
        if not syms:
            raise RuntimeError("No companies in the database yet — run `fetch --only masters` and `refresh` first")
        return syms
    f = path("raw") / "nse" / ("ind_nifty500list.csv")
    if not f.exists():
        raise FileNotFoundError("ind_nifty500list.csv missing — run `fetch --only sectors` first")
    syms = list(pd.read_csv(f)["Symbol"].str.upper())
    if which == "nifty50":
        try:
            c = NSEClient()
            data = c.get(URLS["nifty50"])
            return list(pd.read_csv(io.BytesIO(data))["Symbol"].str.upper())
        except Exception:
            return syms[:50]
    return syms


def _segments(conn) -> dict[str, str]:
    try:
        return dict(conn.execute("SELECT current_symbol, segment FROM companies WHERE status='active'").fetchall())
    except Exception:
        return {}


def _when(f: dict) -> datetime:
    for k in ("broadCastDate", "broadcast_Date", "filingDate"):
        v = (f.get(k) or "").strip()
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
            try:
                return datetime.strptime(v, fmt)
            except ValueError:
                pass
    return datetime.min


def integrated_to_legacy(r: dict) -> dict | None:
    """Map an integrated-filing record onto the legacy shape _choose understands. Governance filings are skipped."""
    if "financ" not in (r.get("type") or "").lower():
        return None
    basis = (r.get("consolidated") or "").strip()
    basis = "Consolidated" if basis.lower().startswith("consol") else "Non-Consolidated"
    return {"period": "Annual" if (r.get("qe_Date") or "").upper().startswith("31-MAR") else "Quarterly",
            "toDate": (r.get("qe_Date") or "").title(), "consolidated": basis, "xbrl": r.get("xbrl") or "",
            "indAs": "Integrated Filing", "bank": r.get("bank") or "", "broadCastDate": r.get("broadcast_Date") or "",
            "revision": r.get("type_Sub") or ""}


def _choose(filings: list[dict], years: int, quarters: int) -> list[dict]:
    """Prefer consolidated; fall back to standalone for a period with no consolidated filing.
    Keep: annual filings for `years`, all quarters for the last `quarters`, and every March quarter (it carries the year)."""
    cutoff_y = date.today() - timedelta(days=365 * years + 120)
    cutoff_q = date.today() - timedelta(days=92 * quarters + 60)
    by_key: dict[tuple, dict] = {}
    for f in filings:
        x = f.get("xbrl") or ""
        if not x.endswith(".xml"):
            continue
        try:
            to = datetime.strptime(f["toDate"], "%d-%b-%Y").date()
        except (KeyError, ValueError):
            continue
        annual = f.get("period") == "Annual" or to.month == 3
        if (annual and to < cutoff_y) or (not annual and to < cutoff_q):
            continue
        key = (f["toDate"], "A" if annual else "Q")  # one filing per period end: the annual and Q4 filings carry the same year
        cons = (f.get("consolidated") or "").startswith("Consolidated")
        cur = by_key.get(key)
        cur_cons = cur is not None and (cur.get("consolidated") or "").startswith("Consolidated")
        if cur is None or (cons and not cur_cons) or (cons == cur_cons and _when(f) > _when(cur)):
            by_key[key] = f  # consolidated beats standalone; within the same basis the latest filing (a revision) wins
    return list(by_key.values())


def list_filings(c, sym: str, index: str = "equities") -> list[dict]:
    """Legacy list (results up to Dec 2024) + integrated-filing list (2025 onward), paged."""
    filings = []
    q_sym = urllib.request.quote(sym)
    for period in ("Annual", "Quarterly"):
        data = c.get(URLS["results"].format(index=index, symbol=q_sym, period=period), api=True)
        if data:
            got = json.loads(data.decode("utf-8", "replace") or "[]")
            filings += got if isinstance(got, list) else got.get("data", [])
    start, end = "01-01-2025", date.today().strftime("%d-%m-%Y")
    for page in range(1, 20):
        data = c.get(URLS["integrated"].format(index=index, symbol=q_sym, start=start, end=end, page=page), api=True)
        if not data:
            break
        js = json.loads(data.decode("utf-8", "replace") or "{}")
        rows = js.get("data", []) if isinstance(js, dict) else js
        filings += [x for x in (integrated_to_legacy(r) for r in rows) if x]
        total = js.get("totalCount", 0) if isinstance(js, dict) else 0
        if not rows or page * 20 >= total:
            break
    return filings


def fetch_results(c: NSEClient, symbols: list[str], years: int, quarters: int, report: list, segments: dict | None = None) -> None:
    root = path("raw") / "xbrl"
    root.mkdir(parents=True, exist_ok=True)
    idx_file = root / "_filings.csv"
    cols = ["file", "symbol", "period", "to_date", "basis", "ind_as", "bank", "broadcast_date", "url"]
    seen = set()
    if idx_file.exists():
        seen = set(pd.read_csv(idx_file, dtype=str)["file"])
    new_rows, ok, failed, no_xbrl = [], 0, [], []
    t0 = time.time()
    for i, sym in enumerate(symbols, 1):
        try:
            index = "sme" if (segments or {}).get(sym) == "SME" else "equities"
            filings = list_filings(c, sym, index)
            if not filings and index == "sme":
                filings = list_filings(c, sym, "equities")
            chosen = _choose(filings, years, quarters)
            if not chosen:
                no_xbrl.append(sym)
            for f in chosen:
                name = f["xbrl"].rsplit("/", 1)[-1]
                dest = root / sym.replace("&", "_") / name
                if not dest.exists():
                    data = c.get(f["xbrl"])
                    if not data:
                        continue
                    _save(dest, data)
                if name not in seen:
                    seen.add(name)
                    new_rows.append([name, sym, f.get("period"), f.get("toDate"), f.get("consolidated"), f.get("indAs"),
                                     f.get("bank"), f.get("broadCastDate") or f.get("filingDate"), f["xbrl"]])
            ok += 1
        except Exception as e:
            failed.append(sym)
            log.warning("results %s: %s", sym, e)
        if i % 10 == 0 or i == len(symbols):
            rate = (time.time() - t0) / i
            print(f"  results {i}/{len(symbols)}  ({sym})  ~{rate * (len(symbols) - i) / 60:.0f} min left")
            _append_index(idx_file, cols, new_rows)
            new_rows = []
        if len(failed) >= 10 and ok == 0:
            report.append("results: STOPPED — NSE's results API refused 10 companies in a row. Open nseindia.com in your"
                          " browser once, wait a few minutes and re-run; or download XBRL files manually into data/raw/xbrl.")
            return
    _append_index(idx_file, cols, new_rows)
    report.append(f"results: {ok}/{len(symbols)} companies, failures: {failed[:15]}{'…' if len(failed) > 15 else ''}"
                  + (f"; no XBRL filings found for {no_xbrl[:10]}" if no_xbrl else ""))


def _append_index(idx_file: Path, cols: list[str], rows: list[list]) -> None:
    if not rows:
        return
    new = not idx_file.exists()
    with open(idx_file, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(cols)
        w.writerows(rows)


def fetch_reports(c: NSEClient, symbols: list[str], n: int, report: list, segments: dict | None = None) -> None:
    """Latest `n` annual reports per company as PDF into company_reports/SYMBOL/annual_report_<date>_FY<year>.pdf.
    Older years are published as .zip; the largest PDF inside is extracted."""
    import zipfile
    got = skipped = failed = 0
    for i, sym in enumerate(symbols, 1):
        try:
            index = "sme" if (segments or {}).get(sym) == "SME" else "equities"
            data = c.get(URLS["annual_reports"].format(index=index, symbol=urllib.request.quote(sym)), api=True)
            rows = (json.loads(data.decode("utf-8", "replace")) if data else {}).get("data", [])
            rows = sorted((r for r in rows if r.get("fileName")), key=lambda r: str(r.get("toYr")), reverse=True)[:n]
            for r in rows:
                fy = str(r.get("toYr") or "")
                when = _when({"broadCastDate": (r.get("broadcast_dttm") or "").title()})
                day = when.date().isoformat() if when != datetime.min else f"{fy}-09-30"  # unknown -> typical AGM month
                dest = path("raw") / "company_reports" / sym.replace("&", "_") / f"annual_report_{day}_FY{fy}.pdf"
                if dest.exists():
                    skipped += 1
                    continue
                blob = c.get(r["fileName"], retries=2)
                if not blob:
                    continue
                if r["fileName"].lower().endswith(".zip"):
                    with zipfile.ZipFile(io.BytesIO(blob)) as z:
                        pdfs = sorted((x for x in z.infolist() if x.filename.lower().endswith(".pdf")), key=lambda x: -x.file_size)
                        if not pdfs:
                            continue
                        blob = z.read(pdfs[0])
                _save(dest, blob)
                got += 1
        except Exception as e:
            failed += 1
            log.warning("annual report %s: %s", sym, e)
        if i % 10 == 0 or i == len(symbols):
            print(f"  annual reports {i}/{len(symbols)}")
    report.append(f"annual reports: {got} downloaded, {skipped} already present, {failed} companies failed")


def fetch(conn, which: str = "nifty500", symbols: list[str] | None = None, years: int = 5, quarters: int = 8,
          days: int = 400, only: str | None = None, reports: int = 0) -> list[str]:
    c = NSEClient()
    report: list[str] = []
    parts = [only] if only else ["masters", "sectors", "prices", "industry", "results"] + (["reports"] if reports else [])
    if "masters" in parts:
        print("1/6 security masters"); fetch_masters(c, report)
    if "sectors" in parts:
        print("2/6 sector lists"); fetch_sectors(c, report)
    if "prices" in parts:
        print(f"3/6 daily prices, last {days} days (≈1 file per trading day)"); fetch_prices(c, days, report)
    need = {"industry", "results", "reports"} & set(parts)
    syms = universe(conn, which, symbols) if need else []
    segs = _segments(conn)
    if "industry" in parts:
        print(f"4/6 NSE industry classification for {len(syms)} companies"); fetch_industry(c, syms, report)
    if "results" in parts:
        print(f"5/6 financial results (XBRL) for {len(syms)} companies — {years} years + {quarters} quarters each")
        fetch_results(c, syms, years, quarters, report, segs)
    if "reports" in parts:
        print(f"6/6 annual reports (last {reports or 1}) for {len(syms)} companies")
        fetch_reports(c, syms, reports or 1, report, segs)
    return report
