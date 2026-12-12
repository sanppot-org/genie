"""collect_dart_financials_weekly 스케줄 task 분기 테스트."""

from unittest.mock import MagicMock

import pytest

from src.constants import AssetType
from src.database.models import Ticker
from src.providers.dart_financial_client import DartAuthError
from src.scheduled_tasks.tasks import collect_dart_financials_weekly
from src.service.dart_financial_collector import CollectResult
from src.service.dart_financial_normalizer import NormalizeResult


def _run(collector: MagicMock, normalizer: MagicMock, slack: MagicMock, stock_codes: list[str] | None = None) -> None:
    collect_dart_financials_weekly.__wrapped__(  # type: ignore[attr-defined]
        collector=collector, normalizer=normalizer, slack_client=slack, ticker_repository=_ticker_repo(stock_codes or ["005930", "000660"]),
    )


def _ticker_repo(codes: list[str]) -> MagicMock:
    repo = MagicMock()
    repo.find_by_asset_type.return_value = [Ticker(ticker=c, name="종목", asset_type=AssetType.KR_STOCK, active=True) for c in codes]
    return repo


def _result(stopped: str | None = None) -> CollectResult:
    return CollectResult(companies=2, skipped_unmapped=0, calls=6, cached_skips=0, saved=6, stopped_reason=stopped)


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


@pytest.mark.parametrize("stopped", ["quota", "maintenance"])
def test_한도초과_점검은_slack_경고(stopped: str) -> None:
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    collector.collect.return_value = _result(stopped)
    normalizer.normalize.return_value = NormalizeResult(0, 0, 0, 0, 0)

    _run(collector, normalizer, slack)

    slack.send_status.assert_called_once()
    assert stopped in slack.send_status.call_args.args[0]


def test_인증오류는_slack_알림하고_롤백표시() -> None:
    collector, normalizer, slack = MagicMock(), MagicMock(), MagicMock()
    collector.collect.side_effect = DartAuthError("011")

    _run(collector, normalizer, slack)

    assert "DART 재무 수집 실패" in slack.send_status.call_args.args[0]
    normalizer.normalize.assert_not_called()
