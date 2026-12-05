import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.common import core  # noqa: E402


@pytest.fixture
def conn(tmp_path, monkeypatch):
    """Fresh database; reports/processed/log output redirected to a temp folder."""
    s = core.settings(reload=True)
    paths = dict(s["paths"])
    for k in ("processed", "reports", "backups", "logs", "raw"):
        paths[k] = str(tmp_path / k)
    paths["db"] = str(tmp_path / "test.db")
    monkeypatch.setitem(s, "paths", paths)
    c = core.connect(tmp_path / "test.db")
    yield c
    c.close()


def write_csv(path: Path, header: list[str], rows: list[list]) -> Path:
    import csv
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


MASTER_HDR = ["SYMBOL", "NAME OF COMPANY", " SERIES", " DATE OF LISTING", " PAID UP VALUE", " MARKET LOT", " ISIN NUMBER", " FACE VALUE"]


def master_row(sym, name, isin, series="EQ"):
    return [sym, name, series, "01-JAN-2010", 10, 1, isin, 10]
