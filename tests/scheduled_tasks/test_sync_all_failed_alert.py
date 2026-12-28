"""종목별 실패를 삼키는 sync가 '완료'로 끝나도 전부 실패·연속 실패 중단이면 Slack 알림을 보내는지 검증."""

from unittest.mock import MagicMock

from src.scheduled_tasks.tasks import _alert_if_all_failed, sync_kr_stock_financial_ratios, sync_kr_stock_income_statements
from src.service.financial_ratio_sync_service import FinancialRatioSyncResult
from src.service.income_statement_sync_service import IncomeStatementSyncResult


def _run(task, result) -> MagicMock:  # noqa: ANN001
    service = MagicMock()
    service.sync.return_value = result
    slack = MagicMock()
    task.__wrapped__(service=service, slack_client=slack)
    return slack


def _ratio_result(problems: tuple[str, ...] = ()) -> FinancialRatioSyncResult:
    return FinancialRatioSyncResult(
        targets=2600, excluded=175, already_filled=5000, inserted=0, filled=0, failed=0, covered=2550, coverage_year=2025, problems=problems,
    )


def test_financial_ratio_alerts_only_on_problems() -> None:
    assert not _run(sync_kr_stock_financial_ratios, _ratio_result()).send_status.called  # 채울 것이 없어도 캐시가 정상이면 조용
    slack = _run(sync_kr_stock_financial_ratios, _ratio_result(("DART 사업보고서 캐시가 비어 있음",)))
    slack.send_status.assert_called_once()
    assert "재무비율" in slack.send_status.call_args[0][0] and "캐시가 비어 있음" in slack.send_status.call_args[0][0]


def test_all_failed_and_aborted_alert_helper() -> None:
    slack = MagicMock()
    _alert_if_all_failed(slack, "자사주", 639, 20)
    _alert_if_all_failed(slack, "자사주", 0, 0)
    slack.send_status.assert_not_called()
    _alert_if_all_failed(slack, "자사주", 639, 639)
    assert "639건 전부 실패" in slack.send_status.call_args[0][0]
    _alert_if_all_failed(slack, "자사주", 120, 25, aborted=True)
    assert "연속 실패로 중단" in slack.send_status.call_args[0][0]


def test_income_statement_alerts_only_when_broken() -> None:
    ok = IncomeStatementSyncResult(2400, 3, 3000, 9000, 3000, 0, "budget", 7000, 0)
    assert not _run(sync_kr_stock_income_statements, ok).send_status.called  # 예산 소진은 정상
    broken = IncomeStatementSyncResult(2400, 3, 25, 0, 5, 20, "errors", 0, 0)
    assert "손익계산서" in _run(sync_kr_stock_income_statements, broken).send_status.call_args[0][0]
