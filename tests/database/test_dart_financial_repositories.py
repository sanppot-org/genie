"""Tests for DartRawReportRepository / StockAnnualFinancialRepository."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.models import DartRawReport, StockAnnualFinancial, Ticker
from src.database.stock_annual_financial_repository import StockAnnualFinancialRepository
from src.database.ticker_repository import TickerRepository

T1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
T2 = T1 + timedelta(days=1)


@pytest.fixture
def kr_ticker_id(session: Session) -> int:
    ticker = TickerRepository(session).save(
        Ticker(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value)
    )
    session.flush()
    assert ticker.id is not None
    return ticker.id


def _raw(status: str, payload: list[dict[str, Any]], fetched_at: datetime) -> DartRawReport:
    return DartRawReport(
        corp_code="00126380", endpoint="alotMatter", bsns_year=2024, reprt_code="11011",
        fs_div="", stock_code="005930", status=status, payload=payload, fetched_at=fetched_at,
    )


def _annual(ticker_id: int, year: int, eps: float, flags: list[str] | None = None) -> StockAnnualFinancial:
    return StockAnnualFinancial(
        ticker_id=ticker_id, fiscal_year=year, eps=eps, source_accounts={}, flags=flags or [], normalized_at=T1,
    )


def test_raw_report_upsert_overwrites_and_keys(session: Session) -> None:
    repo = DartRawReportRepository(session)
    repo.upsert(_raw("013", [], T1))
    repo.upsert(_raw("000", [{"se": "주당 현금배당금(원)"}], T2))

    keys = repo.find_keys("00126380")
    assert keys[("alotMatter", 2024, "11011", "")][0] == "000"
    assert keys[("alotMatter", 2024, "11011", "")][1].replace(tzinfo=UTC) == T2
    assert repo.find_by_corp("00126380")[0].payload == [{"se": "주당 현금배당금(원)"}]
    assert repo.count_fetched_since(T2 - timedelta(seconds=1)) == 1


def test_annual_financial_upsert_and_find(session: Session, kr_ticker_id: int) -> None:
    repo = StockAnnualFinancialRepository(session)
    repo.bulk_upsert([_annual(kr_ticker_id, 2023, eps=2131.0), _annual(kr_ticker_id, 2024, eps=4950.0)])
    repo.bulk_upsert([_annual(kr_ticker_id, 2024, eps=4951.0, flags=["별도재무제표"])])

    rows = repo.find_by_tickers([kr_ticker_id])[kr_ticker_id]
    assert [r.fiscal_year for r in rows] == [2023, 2024]
    assert rows[1].eps == 4951.0 and rows[1].flags == ["별도재무제표"]
