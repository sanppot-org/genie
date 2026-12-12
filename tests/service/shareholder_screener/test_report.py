from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from src.database.database import Database
from src.providers.pykrx_ticker_client import MarketCapRow
from src.service.shareholder_screener.config import load_config
from src.service.shareholder_screener.models import METRIC_KEYS, ScreenResult
from src.service.shareholder_screener.provider import KrDataProvider
from src.service.shareholder_screener.report import METRIC_HEADERS, SHEETS, raw_table, summary_lines, write_charts, write_excel
from src.service.shareholder_screener.service import ShareholderScreenerService

from .test_provider import seed_ticker
from .test_service import _seed_company

CFG = load_config(None)


@pytest.fixture
def result(db: Database) -> ScreenResult:
    _seed_company(db, "A00010", roe=0.20)  # 통과
    _seed_company(db, "D00040", roe=0.15)  # 통과 (점수 낮음)
    _seed_company(db, "B00020", roe=0.02)  # ROE 탈락
    seed_ticker(db, "C00030", "재무없음")  # 데이터 부족
    pykrx = MagicMock()
    pykrx.fetch_market_cap.return_value = [MarketCapRow(c, 15000.0, 1e12, 1) for c in ("A00010", "B00020", "D00040")]
    return ShareholderScreenerService(KrDataProvider(db, pykrx, CFG, lambda: date(2026, 12, 12)), CFG).screen(None, 2025, 10)


def test_write_excel_has_four_sheets_with_expected_content(result: ScreenResult, tmp_path: Path) -> None:
    write_excel(result, tmp_path / "r.xlsx")
    book = pd.read_excel(tmp_path / "r.xlsx", sheet_name=None, dtype={"종목코드": str})

    assert list(book) == list(SHEETS)
    passed = book["통과"]
    assert list(passed["종목코드"]) == ["A00010", "D00040"]
    assert list(passed["종합점수"]) == sorted(passed["종합점수"], reverse=True)
    assert passed["시가총액"].iloc[0] == 1e12
    assert list(passed.columns[4:-1]) == [METRIC_HEADERS[k] for k in METRIC_KEYS if k != "sbc_to_buyback"]  # 지표 순서 유지, 한국어 열 이름
    everything = book["전체"].set_index("종목코드")
    assert everything.loc["B00020", "ROE"] == "탈락" and "ROE" in everything.loc["B00020", "탈락 사유"]
    assert list(book["데이터 부족·플래그"]["종목코드"]).count("C00030") == 1
    raw = book["연도별 원자료"]
    assert set(raw["종목코드"]) == {"A00010", "D00040"} and "접수번호" in raw.columns
    assert list(raw[raw["종목코드"] == "A00010"]["연도"]) == list(range(2015, 2026))

    write_excel(result, tmp_path / "r2.xlsx", raw_codes={"C00030"})
    assert set(pd.read_excel(tmp_path / "r2.xlsx", sheet_name="연도별 원자료", dtype={"종목코드": str})["종목코드"]) == set()


def test_empty_result_still_writes_all_sheets(tmp_path: Path) -> None:
    write_excel(ScreenResult(rows=(), as_of_year=2025, years=10), tmp_path / "e.xlsx")
    book = pd.read_excel(tmp_path / "e.xlsx", sheet_name=None)
    assert list(book) == list(SHEETS) and all(len(df) == 0 and len(df.columns) > 0 for df in book.values())


def test_summary_counts_failures_per_criterion(result: ScreenResult) -> None:
    lines = summary_lines(result)
    assert lines[:2] == ["전체 종목: 4", "통과: 2 / 탈락: 1 / 데이터 부족: 1"]
    assert "ROE 기준 탈락: 1" in lines and "DPS 감소 기준 탈락: 0" in lines and lines[-1] == "최종 통과: 2"


def test_raw_table_matches_sheet_columns(result: ScreenResult) -> None:
    table = raw_table(result.rows[0])
    assert "종목코드" not in table.columns and list(table["연도"]) == list(range(2015, 2026))
    assert table["FCF"].iloc[0] == 3e10 - 5e9 and table["보정계수 g"].iloc[0] == 1.0


def test_write_charts_creates_png_per_passer(result: ScreenResult, tmp_path: Path) -> None:
    paths = write_charts(result, tmp_path / "charts")
    assert sorted(p.name for p in paths) == ["A00010.png", "D00040.png"] and all(p.stat().st_size > 0 for p in paths)
