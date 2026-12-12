from collections.abc import Callable
from datetime import UTC, date, datetime
import logging
from unittest.mock import MagicMock

import pytest

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.database import Database
from src.database.models import StockAnnualFinancial, StockDailyCandle, Ticker
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, KrxAuthError, MarketCapRow
from src.service.shareholder_screener.config import load_config
from src.service.shareholder_screener.provider import KrDataProvider

CFG = load_config(None)
TODAY = date(2026, 12, 12)


def seed_ticker(db: Database, code: str, name: str, **kw: object) -> int:
    with db.session_scope() as s:
        t = Ticker(ticker=code, name=name, asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX, active=True, **kw)
        s.add(t)
        s.flush()
        return t.id


def seed_annual(db: Database, tid: int, year: int, stlm_dt: date | None = None, **kw: object) -> None:
    with db.session_scope() as s:
        s.add(
            StockAnnualFinancial(
                ticker_id=tid, fiscal_year=year, stlm_dt=stlm_dt, source_accounts={"net_income": "ifrs"}, flags=["연결 없음"], normalized_at=datetime.now(UTC), **kw
            )
        )


def seed_candle(db: Database, tid: int, d: date, close: float, adj_close: float | None) -> None:
    with db.session_scope() as s:
        s.add(StockDailyCandle(ticker_id=tid, date=d, open=close, high=close, low=close, close=close, volume=1, adj_close=adj_close))


def provider(db: Database | None, pykrx: MagicMock | None = None, clock: Callable[[], date] = lambda: TODAY) -> KrDataProvider:
    return KrDataProvider(db, pykrx or MagicMock(), CFG, clock)  # type: ignore[arg-type]


def test_load_filters_universe_and_builds_records(db: Database, caplog: pytest.LogCaptureFixture) -> None:
    samsung = seed_ticker(db, "005930", "삼성전자", industry_name="반도체", sector_large_name="전기전자")
    seed_ticker(db, "005935", "삼성전자우")
    seed_ticker(db, "123456", "하나스팩10호")
    seed_annual(db, samsung, 2024, stlm_dt=date(2024, 12, 31), dps=1000.0, issued_shares=100, controlling_net_income=5_000_000_000_000)
    seed_annual(db, samsung, 2026, dps=1.0)  # as_of_year 초과 → 제외
    seed_candle(db, samsung, date(2024, 12, 30), 70_000.0, 35_000.0)  # 12/31 휴장 → 12/30, 분할 후 factor 0.5

    companies = provider(db).load(None, 2025, 10)
    with caplog.at_level(logging.WARNING):
        assert [c.code for c in provider(db).load(["005930", "005935", "999999"], 2025, 10)] == ["005930"]
    assert [c.code for c in companies] == ["005930"]  # 005935(우선주)·스팩 제외
    assert "005935" in caplog.text and "999999" in caplog.text

    c = companies[0]
    assert [r.fiscal_year for r in c.records] == [2024]
    r = c.records[0]
    assert (r.controlling_net_income, r.dps, r.issued_shares, r.eps) == (5_000_000_000_000.0, 1000.0, 100.0, None)
    assert r.fy_close == 70_000.0 and c.price_factors == {2024: 0.5}
    assert r.flags == ("연결 없음",) and r.source_accounts == {"net_income": "ifrs"} and c.sector == "반도체"


def test_missing_adj_close_gives_no_factor_and_sector_fallback(db: Database) -> None:
    tid = seed_ticker(db, "000100", "유한리츠", sector_mid_name="부동산")
    seed_annual(db, tid, 2023)  # stlm_dt None → 12/31
    seed_candle(db, tid, date(2023, 12, 29), 100.0, None)

    c = provider(db).load(None, 2025, 10)[0]

    assert c.price_factors == {2023: None} and c.records[0].fy_close == 100.0
    assert c.is_reit and c.sector == "부동산"


def test_price_window_follows_each_companys_own_stlm_dt(db: Database) -> None:
    mar, dec = seed_ticker(db, "000200", "삼월결산"), seed_ticker(db, "000300", "십이월결산")
    seed_annual(db, mar, 2024, stlm_dt=date(2025, 3, 31))
    seed_annual(db, dec, 2024, stlm_dt=date(2024, 12, 31))
    seed_candle(db, mar, date(2025, 3, 31), 200.0, 100.0)
    seed_candle(db, mar, date(2024, 12, 30), 999.0, 999.0)  # 다른 회사 결산일 창: 쓰이면 안 됨
    seed_candle(db, dec, date(2024, 12, 30), 50.0, 50.0)

    by = {c.code: c for c in provider(db).load(None, 2025, 10)}

    assert (by["000200"].records[0].fy_close, by["000200"].price_factors) == (200.0, {2024: 0.5})
    assert (by["000300"].records[0].fy_close, by["000300"].price_factors) == (50.0, {2024: 1.0})


def test_financial_detection_uses_kis_sector_and_industry_names(db: Database) -> None:
    seed_ticker(db, "000010", "A금융지주", industry_name="기타 금융업", sector_mid_name="금융업")
    seed_ticker(db, "000020", "B지주", industry_name="기타 금융업", sector_mid_name="서비스업")
    seed_ticker(db, "000030", "C보험", industry_name="보험업")
    seed_ticker(db, "000040", "D캐피탈", industry_name="금융지원 서비스업", sector_mid_name="금융")
    seed_ticker(db, "000050", "E제조", industry_name="반도체", sector_mid_name="전기전자")

    assert {c.code: c.is_financial for c in provider(db).load(None, 2025, 10)} == {
        "000010": True, "000020": False, "000030": True, "000040": True, "000050": False,
    }


def test_snapshot_sums_preferred_market_cap() -> None:
    pykrx = MagicMock()
    pykrx.fetch_market_cap.return_value = [MarketCapRow("005930", 70_000.0, 309_831_714_345_000, 1), MarketCapRow("005935", 60_000.0, 40_000_000_000_000, 1)]

    snap = provider(None, pykrx).market_snapshot(["005930", "000000"])

    assert set(snap) == {"005930"}
    assert snap["005930"].market_cap == 309_831_714_345_000 + 40_000_000_000_000
    assert snap["005930"].close == 70_000.0 and snap["005930"].as_of == TODAY


def test_snapshot_skips_zero_rows() -> None:
    pykrx = MagicMock()
    pykrx.fetch_market_cap.return_value = [MarketCapRow("005930", 0.0, 0.0, 1), MarketCapRow("000660", 100.0, 5.0e12, 1), MarketCapRow("000665", 90.0, 0.0, 1)]

    snap = provider(None, pykrx).market_snapshot(["005930", "000660"])

    assert set(snap) == {"000660"} and snap["000660"].market_cap == 5.0e12


def test_snapshot_steps_back_over_empty_days() -> None:
    pykrx = MagicMock()
    pykrx.fetch_market_cap.side_effect = [EmptyPykrxResponseError("휴장"), EmptyPykrxResponseError("휴장"), [MarketCapRow("A00010", 1000.0, 5.0, 1)]]

    snap = provider(None, pykrx).market_snapshot(["A00010"])

    assert snap["A00010"].as_of == date(2026, 12, 10)


@pytest.mark.parametrize("error", [KrxAuthError("password expired"), RuntimeError("boom"), EmptyPykrxResponseError("empty")])
def test_snapshot_failure_returns_empty_with_warning(error: Exception, caplog: pytest.LogCaptureFixture) -> None:
    pykrx = MagicMock()
    pykrx.fetch_market_cap.side_effect = error

    with caplog.at_level(logging.WARNING):
        assert provider(None, pykrx).market_snapshot(["A00010"]) == {}
    assert caplog.records and caplog.records[-1].levelno == logging.WARNING
    assert pykrx.fetch_market_cap.call_count == (8 if isinstance(error, EmptyPykrxResponseError) else 1)
