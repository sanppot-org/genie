"""종목별 실패를 삼키는 sync가 '완료'로 끝나도 전부 실패·연속 실패 중단이면 Slack 알림을 보내는지 검증."""

from unittest.mock import MagicMock

from src.scheduled_tasks.tasks import sync_kr_stock_financial_ratios, sync_kr_stock_income_statements
from src.service.financial_ratio_sync_service import FinancialRatioSyncResult
from src.service.income_statement_sync_service import IncomeStatementSyncResult


def _result(attempted: int, failed: int, aborted: bool = False) -> FinancialRatioSyncResult:
    return FinancialRatioSyncResult(
        ticker_count=2771, skipped_current=0, api_calls_attempted=attempted, api_calls_failed=failed,
        rows_received=0, rows_upserted=0, chunks_committed=0, chunks_failed=0, aborted=aborted,
    )


def _run(task, result) -> MagicMock:  # noqa: ANN001
    service = MagicMock()
    service.sync.return_value = result
    slack = MagicMock()
    task.__wrapped__(service=service, slack_client=slack)
    return slack


def test_all_calls_failed_sends_alert() -> None:
    slack = _run(sync_kr_stock_financial_ratios, _result(attempted=639, failed=639))

    slack.send_status.assert_called_once()
    assert "재무비율" in slack.send_status.call_args[0][0]
    assert "639건 전부 실패" in slack.send_status.call_args[0][0]


def test_partial_failure_or_nothing_attempted_is_silent() -> None:
    assert not _run(sync_kr_stock_financial_ratios, _result(attempted=639, failed=20)).send_status.called
    assert not _run(sync_kr_stock_financial_ratios, _result(attempted=0, failed=0)).send_status.called


def test_aborted_after_partial_success_sends_alert() -> None:
    slack = _run(sync_kr_stock_financial_ratios, _result(attempted=120, failed=25, aborted=True))

    slack.send_status.assert_called_once()
    assert "연속 실패로 중단" in slack.send_status.call_args[0][0]


def test_income_statement_alerts_only_when_broken() -> None:
    ok = IncomeStatementSyncResult(2400, 3, 3000, 9000, 3000, 0, "budget", 7000, 0)
    assert not _run(sync_kr_stock_income_statements, ok).send_status.called  # 예산 소진은 정상
    broken = IncomeStatementSyncResult(2400, 3, 25, 0, 5, 20, "errors", 0, 0)
    assert "손익계산서" in _run(sync_kr_stock_income_statements, broken).send_status.call_args[0][0]
