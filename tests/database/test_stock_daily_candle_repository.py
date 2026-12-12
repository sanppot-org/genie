"""Tests for StockDailyCandleRepository.find_by_tickers — 멀티 티커 IN 로드."""

from datetime import date

import pytest
from sqlalchemy.orm import Session

from src.database import stock_daily_candle_repository
from src.database.models import StockDailyCandle
from src.database.stock_daily_candle_repository import StockDailyCandleRepository


def _candle(ticker_id: int, d: date, close: float) -> StockDailyCandle:
    return StockDailyCandle(
        date=d, ticker_id=ticker_id,
        open=close, high=close, low=close, close=close, volume=1000, trade_value=None,
    )


class TestFindByTickers:
    def _seed(self, session: Session) -> StockDailyCandleRepository:
        repo = StockDailyCandleRepository(session)
        repo.bulk_upsert([
            _candle(1, date(2024, 1, 2), 100),
            _candle(1, date(2024, 1, 3), 110),
            _candle(1, date(2024, 1, 4), 120),
            _candle(2, date(2024, 1, 3), 200),
            _candle(2, date(2024, 1, 4), 210),
        ])
        session.flush()
        return repo

    def test_여러티커_grouped_정렬(self, session: Session) -> None:
        repo = self._seed(session)

        result = repo.find_by_tickers([1, 2])

        assert set(result.keys()) == {1, 2}
        assert [c.close for c in result[1]] == [100, 110, 120]  # date asc
        assert [c.close for c in result[2]] == [200, 210]

    def test_단일조회_2회와_동일(self, session: Session) -> None:
        repo = self._seed(session)

        multi = repo.find_by_tickers([1, 2])

        assert [c.date for c in multi[1]] == [c.date for c in repo.find_by_ticker(1)]
        assert [c.date for c in multi[2]] == [c.date for c in repo.find_by_ticker(2)]

    def test_날짜_범위_필터(self, session: Session) -> None:
        repo = self._seed(session)

        result = repo.find_by_tickers([1, 2], from_date=date(2024, 1, 3), to_date=date(2024, 1, 3))

        assert [c.close for c in result[1]] == [110]
        assert [c.close for c in result[2]] == [200]

    def test_데이터없는_티커는_키없음(self, session: Session) -> None:
        repo = self._seed(session)

        result = repo.find_by_tickers([1, 999])

        assert 1 in result
        assert 999 not in result

    def test_빈_입력은_빈_dict(self, session: Session) -> None:
        repo = self._seed(session)

        assert repo.find_by_tickers([]) == {}



def _seed_pairs(session: Session) -> StockDailyCandleRepository:
    repo = StockDailyCandleRepository(session)
    repo.bulk_upsert([
        _candle(1, date(2024, 12, 30), 100), _candle(1, date(2024, 12, 27), 90), _candle(1, date(2023, 12, 29), 70),
        _candle(2, date(2024, 6, 28), 5), _candle(2, date(2024, 12, 30), 999),  # 2의 12/30 행은 2가 요청한 창이 아님
    ])
    session.flush()
    return repo


def test_find_last_on_or_before_uses_each_tickers_own_windows(session: Session) -> None:
    repo = _seed_pairs(session)

    result = repo.find_last_on_or_before([(1, date(2024, 12, 31)), (1, date(2023, 12, 31)), (2, date(2024, 6, 30)), (3, date(2024, 12, 31))])

    assert result[(1, date(2024, 12, 31))] == (date(2024, 12, 30), 100, None)  # 12/31 휴장 → 12/30
    assert result[(1, date(2023, 12, 31))].close == 70
    assert result[(2, date(2024, 6, 30))].close == 5
    assert set(result) == {(1, date(2024, 12, 31)), (1, date(2023, 12, 31)), (2, date(2024, 6, 30))}  # (3, ·) 없음, 2는 12/31 창 미요청
    assert repo.find_last_on_or_before([]) == {}


def test_find_last_on_or_before_chunking_matches_unchunked(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _seed_pairs(session)
    pairs = [(1, date(2024, 12, 31)), (1, date(2023, 12, 31)), (2, date(2024, 6, 30)), (2, date(2024, 12, 31)), (3, date(2024, 12, 31))]
    expected = repo.find_last_on_or_before(pairs)

    monkeypatch.setattr(stock_daily_candle_repository, "_TICKER_CHUNK", 1)

    assert repo.find_last_on_or_before(pairs) == expected
    assert expected[(2, date(2024, 12, 31))].close == 999
