"""NSE / BSE financial-results XBRL (in-bse-fin taxonomy) -> financial_results.

One XBRL file = one results filing. Facts are grouped by context:
  OneD  = the quarter (or the year, in an annual-only filing)
  FourD = year-to-date (3, 6, 9 or 12 months)        <- 12 months = the annual figures
  OneI  = balance sheet at the period end (half-year and annual filings)
The context's own <period> can be wrong (NSE files repeat the quarter dates on FourD), so period dates are read from
the DateOfStart/EndOfReportingPeriod facts inside each context. Only 3-month and 12-month periods are stored;
6- and 9-month YTD figures are skipped (they are neither quarterly nor annual).

Three layouts are handled: Ind-AS companies, banks (InterestEarned…), and NBFC Ind-AS. Amounts are in rupees in the
file and stored in ₹ crore. A tag that is absent stays missing — it is never assumed to be zero."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd

from ..common.core import AlreadyImported, get_logger, register_source

log = get_logger("data.xbrl")
CRORE = 1e7


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse(file: str | Path) -> dict:
    root = ET.parse(file).getroot()
    facts: dict[str, dict[str, str]] = {}          # context -> {tag: text}
    instants: dict[str, str] = {}                   # context id -> instant date (no dimension members)
    dimensional: set[str] = set()
    for el in root:
        name = _local(el.tag)
        if name == "context":
            cid = el.get("id")
            if any(_local(x.tag) == "explicitMember" for x in el.iter()):
                dimensional.add(cid)
                continue
            for x in el.iter():
                if _local(x.tag) == "instant" and x.text:
                    instants[cid] = x.text.strip()
            continue
        ctx = el.get("contextRef")
        if ctx is None or ctx in dimensional or el.text is None:
            continue
        facts.setdefault(ctx, {}).setdefault(name, el.text.strip())
    first = next((f for f in facts.values() if "Symbol" in f), {})
    kind = "bank" if any("InterestEarned" in f for f in facts.values()) else "standard"
    periods = []
    for ctx, f in facts.items():
        s, e = f.get("DateOfStartOfReportingPeriod"), f.get("DateOfEndOfReportingPeriod")
        if s and e:
            months = round((pd.Timestamp(e) - pd.Timestamp(s)).days / 30.44)
            periods.append({"context": ctx, "start": s, "end": e, "months": months, "facts": f})
    balance = {}
    for ctx, d in instants.items():
        if ctx in facts:
            balance.setdefault(d, {}).update(facts[ctx])
    basis = (first.get("NatureOfReportStandaloneConsolidated") or
             next((f.get("NatureOfReportStandaloneConsolidated") for f in facts.values() if f.get("NatureOfReportStandaloneConsolidated")), "")).lower()
    return {"symbol": (first.get("Symbol") or "").strip().upper(), "name": first.get("NameOfTheCompany"),
            "basis": "consolidated" if basis.startswith("consolidated") else "standalone" if basis.startswith("standalone") else None,
            "kind": kind, "board_meeting": first.get("DateOfBoardMeetingWhenFinancialResultsWereApproved"),
            "rounding": first.get("LevelOfRoundingUsedInFinancialStatements"), "periods": periods, "balance": balance}


def _num(f: dict, *tags) -> float | None:
    for t in tags:
        v = f.get(t)
        if v not in (None, ""):
            try:
                return float(v)
            except ValueError:
                continue
    return None


def _sum(f: dict, *tags) -> float | None:
    vals = [_num(f, t) for t in tags]
    return None if vals[0] is None else sum(v for v in vals if v is not None)


def metrics_for(period: dict, balance: dict, kind: str) -> dict[str, float | None]:
    f = period["facts"]
    cr = lambda v: None if v is None else v / CRORE  # noqa: E731
    out: dict[str, float | None] = {}
    if kind == "bank":
        out["revenue"] = cr(_num(f, "Income"))                       # interest earned + other income
        out["pbt"] = cr(_num(f, "ProfitLossFromOrdinaryActivitiesBeforeTax", "ProfitBeforeTax"))
        out["tax"] = cr(_num(f, "TaxExpense"))
        pat_attr = _num(f, "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates")
        out["pat"] = cr(pat_attr if pat_attr not in (None, 0.0) else _num(f, "ProfitLossForThePeriod", "ProfitLossForPeriod"))
        out["eps"] = _num(f, "DilutedEarningsPerShareAfterExtraordinaryItems", "BasicEarningsPerShareAfterExtraordinaryItems")
        out["depreciation"] = None
    else:
        out["revenue"] = cr(_num(f, "RevenueFromOperations"))
        out["other_income"] = cr(_num(f, "OtherIncome"))
        out["interest"] = cr(_num(f, "FinanceCosts"))
        out["depreciation"] = cr(_num(f, "DepreciationDepletionAndAmortisationExpense"))
        out["pbt"] = cr(_num(f, "ProfitBeforeTax"))
        out["tax"] = cr(_num(f, "TaxExpense"))
        attr = _num(f, "ProfitOrLossAttributableToOwnersOfParent")
        total = _num(f, "ProfitLossForPeriod", "ProfitLossForThePeriod")
        # filers often leave the attributable line at 0.00 (standalone, or unfilled) -> use the total profit
        out["pat"] = cr(attr if attr not in (None, 0.0) or total in (None, 0.0) else total)
        out["eps"] = _num(f, "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                          "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                          "DilutedEarningsLossPerShareFromContinuingOperations")
        pbe = _num(f, "ProfitBeforeExceptionalItemsAndTax")
        parts = [pbe, _num(f, "FinanceCosts"), _num(f, "DepreciationDepletionAndAmortisationExpense"), _num(f, "OtherIncome")]
        out["ebitda"] = cr(parts[0] + parts[1] + parts[2] - parts[3]) if all(p is not None for p in parts) else None
    paid, face = _num(f, "PaidUpValueOfEquityShareCapital"), _num(f, "FaceValueOfEquityShareCapital")
    out["shares_outstanding"] = paid / face / CRORE if paid and face else None
    # cash flow (only meaningful for the 12-month / 3-month context that carries it)
    out["cfo"] = cr(_num(f, "CashFlowsFromUsedInOperatingActivities"))
    ppe = _num(f, "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities")
    out["capex"] = None if ppe is None else cr(ppe + (_num(f, "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities") or 0.0))
    # balance sheet at the period end
    b = balance.get(period["end"], {})
    if b:
        eq = _num(b, "EquityAttributableToOwnersOfParent", "Equity")
        out["total_equity"] = cr(eq)
        nc, cur = _num(b, "BorrowingsNoncurrent"), _num(b, "BorrowingsCurrent")
        out["total_debt"] = cr(nc + cur) if nc is not None and cur is not None else cr(_num(b, "Borrowings"))
        out["cash"] = cr(_sum(b, "CashAndCashEquivalents", "BankBalanceOtherThanCashAndCashEquivalents", "CurrentInvestments"))
        out["total_assets"] = cr(_num(b, "Assets"))
    if out.get("total_equity") is None:  # annual filings without a balance sheet block (or banks): paid-up + reserves
        res = _num(f, "ReserveExcludingRevaluationReserves")
        if res is not None and paid is not None:
            out["total_equity"] = cr(res + paid)
    return out


def to_long(parsed: dict, reported_on: str | None = None) -> pd.DataFrame:
    rows = []
    for p in parsed["periods"]:
        if p["months"] == 3:
            ptype = "quarterly"
        elif p["months"] == 12:
            ptype = "annual"
        else:
            continue  # 6- / 9-month year-to-date
        for metric, v in metrics_for(p, parsed["balance"], parsed["kind"]).items():
            if v is not None:
                rows.append((parsed["symbol"], parsed["basis"], ptype, p["end"], metric, v,
                             reported_on or parsed.get("board_meeting")))
    df = pd.DataFrame(rows, columns=["ident", "basis", "period_type", "period_end", "metric", "value", "reported_on"])
    # an annual filing's OneD may itself be the full year: keep one row per key
    return df.drop_duplicates(["ident", "basis", "period_type", "period_end", "metric"], keep="first")


def import_xbrl(conn, file: str | Path, meta: dict | None = None, force: bool = False) -> dict:
    """Import one XBRL file. `meta` (from the fetch index) may carry symbol, broadcast date and the NSE format flags."""
    from .financials import load_long
    file = Path(file)
    parsed = parse(file)
    meta = meta or {}
    symbol = parsed["symbol"] if parsed["symbol"] not in ("", "NOTLISTED", "N") else (meta.get("symbol") or "").upper()
    if not symbol:
        raise ValueError(f"{file.name}: no NSE symbol in the filing")
    parsed["symbol"] = symbol
    if not parsed["basis"]:
        parsed["basis"] = meta.get("basis")
    long = to_long(parsed, meta.get("broadcast_date"))
    src = register_source(conn, "xbrl", file, f"NSE results XBRL {symbol} {file.name}",
                          max((p["end"] for p in parsed["periods"]), default=None), force)
    stats = load_long(conn, long, src)
    is_fin = parsed["kind"] == "bank" or str(meta.get("ind_as", "")).upper().startswith("NBFC") or meta.get("bank") == "Y"
    if is_fin and not stats["unknown_company"]:
        conn.execute("UPDATE companies SET is_financial=1 WHERE current_symbol=?", (symbol,))
    stats.update(symbol=symbol, kind=parsed["kind"], periods=sorted({(p["end"], p["months"]) for p in parsed["periods"]}))
    return stats


def import_folder(conn, folder: str | Path) -> dict:
    """Import every new XBRL under data/raw/xbrl (skips files already imported). Uses _filings.csv metadata if present."""
    folder = Path(folder)
    meta = {}
    idx = folder / "_filings.csv"
    if idx.exists():
        m = pd.read_csv(idx, dtype=str).fillna("")
        meta = {r["file"]: r for r in m.to_dict("records")}
    done = skipped = failed = 0
    unknown, errors = set(), []
    files = sorted(folder.rglob("*.xml"))
    for i, f in enumerate(files, 1):
        try:
            st = import_xbrl(conn, f, meta.get(f.name))
            unknown.update(st["unknown_company"])
            done += 1
        except AlreadyImported:
            skipped += 1
        except Exception as e:  # malformed / old-format files are reported, not fatal
            failed += 1
            errors.append(f"{f.name}: {e}")
        if i % 200 == 0:
            conn.commit()
            print(f"  xbrl {i}/{len(files)}")
    conn.commit()
    if done:
        from .financials import export_financials
        export_financials(conn)
    return {"files": len(files), "imported": done, "already_imported": skipped, "failed": failed,
            "unknown_symbols": sorted(unknown)[:20], "errors": errors[:10]}
