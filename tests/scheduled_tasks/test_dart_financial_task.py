"""collect_dart_financials_weekly 스케줄 task 분기 테스트."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from src.constants import AssetType
from src.database.models import Ticker
from src.providers.dart_financial_client import DartAuthError
from src.scheduled_tasks.tasks import collect_dart_financials_weekly
from src.service.dart_financial_collector import CollectResult
from src.service.dart_financial_normalizer import NormalizeResult


class _FakeDatabase:
    """session_scope 진입/종료 상태를 기록한다."""

    def __init__(self) -> None:
        self.open_scopes = 0
        self.scopes_used = 0

    @contextmanager
    def session_scope(self) -> Iterator[MagicMock]:
        self.open_scopes += 1
        self.scopes_used += 1
        try:
            yield MagicMock()
        finally:
            self.open_scopes -= 1


def _run(collector: MagicMock, normalizer: MagicMock, slack: MagicMock, database: _FakeDatabase | None = None) -> None:
    with patch("src.scheduled_tasks.tasks.TickerRepository", return_value=_ticker_repo(["005930", "000660"])):
        collect_dart_financials_weekly.__wrapped__(  # type: ignore[attr-defined]
            collector=collector, normalizer=normalizer, database=database or _FakeDatabase(), slack_client=slack,
        )


def _ticker_repo(codes: list[str]) -> MagicMock:
    repo = MagicMock()
    repo.find_by_asset_type.return_value = [Ticker(ticker=c, name="종목", asset_type=AssetType.KR_STOCK, active=True) for c in codes]
    return repo


def _result(stopped: str | None = None, failed: int = 0) -> CollectResult:
    return CollectResult(companies=2, skipped_unmapped=0, calls=6, cached_skips=0, saved=6, stopped_reason=stopped, failed=failed)


@pytest.mark.parametrize("stopped", [None, "budget"])
def test_정상_예산소진은_slack_없이_수집한_종목만_정규화한다(stopped: str | None) -> None:
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    collector.collect.return_value = _result(stopped)
    normalizer.normalize.return_value = NormalizeResult(companies=2, years_written=2, skipped_unmapped=0, skipped_no_ticker=0, failed=0)

    _run(collector, normalizer, slack)

    assert collector.collect.call_args.kwargs["daily_budget"] == 3000
    assert collector.collect.call_args.args[0] == ["000660", "005930"]
    normalizer.normalize.assert_called_once_with(["000660", "005930"])
    slack.send_status.assert_not_called()


@pytest.mark.parametrize("stopped", ["quota", "maintenance", "errors"])
def test_한도초과_점검_연속실패_중단은_slack_경고(stopped: str) -> None:
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    collector.collect.return_value = _result(stopped)
    normalizer.normalize.return_value = NormalizeResult(0, 0, 0, 0, 0)

    _run(collector, normalizer, slack)

    slack.send_status.assert_called_once()
    assert stopped in slack.send_status.call_args.args[0]


@pytest.mark.parametrize(("collect_failed", "normalize_failed"), [(2, 0), (0, 3)])
def test_수집_또는_정규화_실패가_있으면_건수와_함께_slack_경고(collect_failed: int, normalize_failed: int) -> None:
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    collector.collect.return_value = _result(failed=collect_failed)
    normalizer.normalize.return_value = NormalizeResult(companies=2, years_written=2, failed=normalize_failed)

    _run(collector, normalizer, slack)

    message = slack.send_status.call_args.args[0]
    assert message.startswith("DART 재무 수집 경고:") and f"수집 실패 {collect_failed}건" in message and f"정규화 실패 {normalize_failed}건" in message


def test_인증오류는_slack_알림하고_롤백표시() -> None:
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    collector.collect.side_effect = DartAuthError("011")

    with patch("src.scheduled_tasks.tasks.mark_rollback_only") as rollback:
        _run(collector, normalizer, slack)

    rollback.assert_called_once()
    assert "DART 재무 수집 실패" in slack.send_status.call_args.args[0]
    normalizer.normalize.assert_not_called()


def test_종목_조회_트랜잭션은_DART_호출_전에_닫힌다() -> None:
    database = _FakeDatabase()
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    open_during_calls: list[int] = []
    collector.collect.side_effect = lambda *a, **k: (open_during_calls.append(database.open_scopes), _result())[1]
    normalizer.normalize.side_effect = lambda *a, **k: (open_during_calls.append(database.open_scopes), NormalizeResult(0, 0))[1]

    _run(collector, normalizer, slack, database)

    assert database.scopes_used == 1
    assert open_during_calls == [0, 0]
