"""sync_us_stock_daily_candles — 데이터가 끊긴 종목과 전 종목 빈 응답 알림 검증."""

from collections.abc import Callable
from datetime import date
from unittest.mock import MagicMock

import pytest

from src.scheduled_tasks import tasks
from src.service.us_stock_daily_candle_service import UsDailyCandleSyncResult

LAST = date(2026, 12, 9)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[str]]:
    monkeypatch.setattr(tasks, "_alerted_stale_us_tickers", set())

    def _run(empty: list[str], stale: dict[str, date | None], attempted: int = 10) -> list[str]:
        service, slack = MagicMock(), MagicMock()
        service.sync_recent.return_value = UsDailyCandleSyncResult(
            ticker_count=attempted, attempted=attempted, tickers_upserted=attempted - len(empty), empty_tickers=empty, stale_tickers=stale)
        tasks.sync_us_stock_daily_candles.__wrapped__(service=service, slack_client=slack)  # type: ignore[attr-defined]
        return [c.args[0] for c in slack.send_status.call_args_list]

    return _run


def test_stale_ticker_is_alerted_once_and_again_after_recovery(run: Callable[..., list[str]]) -> None:
    assert run(["EA"], {}) == []  # 하루 빈 응답은 조용히
    [message] = run(["EA"], {"EA": LAST})
    assert "EA(마지막 2026-12-09)" in message and "상장폐지 여부를 확인하고 비활성화" in message
    assert run(["EA"], {"EA": LAST}) == []

    [message] = run(["EA", "WBD"], {"EA": LAST, "WBD": None})  # 새로 끊긴 종목만
    assert "WBD(일봉 없음)" in message and "EA(" not in message

    assert run([], {}) == []
    assert len(run(["EA"], {"EA": LAST})) == 1


def test_all_empty_is_reported_as_outage_immediately(run: Callable[..., list[str]]) -> None:
    [message] = run(["AAPL", "EA"], {"EA": LAST}, attempted=2)
    assert "2종목 전부" in message and "외부 API 장애 의심" in message
