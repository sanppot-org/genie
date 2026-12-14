from datetime import date, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from src.service.dart_financial_collector import default_as_of_year
from src.service.shareholder_screener.cached import CachedShareholderScreener
from src.service.shareholder_screener.models import ScreenResult


def _make(today: list[date]) -> tuple[CachedShareholderScreener, MagicMock]:
    service = MagicMock()
    service.screen.side_effect = lambda u, y, n: ScreenResult(rows=(), as_of_year=y, years=n)
    return CachedShareholderScreener(lambda: service, 10, lambda: today[0]), service


def test_same_day_computes_once() -> None:
    cached, service = _make([date(2026, 12, 14)])
    first = cached.get()
    assert cached.get() == first
    assert service.screen.call_count == 1


def test_new_day_recomputes() -> None:
    today = [date(2026, 12, 14)]
    cached, service = _make(today)
    cached.get()
    today[0] = date(2027, 1, 5)
    result, _ = cached.get()
    assert service.screen.call_count == 2
    assert result.as_of_year == default_as_of_year(date(2027, 1, 5))


def test_exception_not_cached() -> None:
    cached, service = _make([date(2026, 12, 14)])
    service.screen.side_effect = [RuntimeError("krx"), ScreenResult(rows=(), as_of_year=2025, years=10)]
    with pytest.raises(RuntimeError):
        cached.get()
    assert cached.get()[0].as_of_year == 2025


def test_degraded_result_expires_after_ttl() -> None:
    now = [datetime(2026, 12, 14, 9, 0)]
    service = MagicMock()
    service.screen.side_effect = lambda u, y, n: ScreenResult(rows=(), as_of_year=y, years=n, snapshot_date=None)
    cached = CachedShareholderScreener(lambda: service, 10, lambda: date(2026, 12, 14), lambda: now[0])
    cached.get()
    now[0] += timedelta(minutes=9)
    cached.get()
    assert service.screen.call_count == 1
    now[0] += timedelta(minutes=2)
    cached.get()
    assert service.screen.call_count == 2
