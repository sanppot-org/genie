"""sync_kr_stock_fundamentals 스케줄 task 분기 테스트."""

from unittest.mock import MagicMock

from src.scheduled_tasks.tasks import sync_kr_stock_fundamentals
from src.service.fundamental_sync_service import FundamentalSyncResult


class TestSyncKrStockFundamentalsTask:
    """task 분기 로직만 검증 (client/service 자체는 별도 테스트로 커버)."""

    def test_정상_실행시_slack_알림_없이_종료한다(self) -> None:
        service = MagicMock()
        service.sync.return_value = FundamentalSyncResult(received=3000, upserted=2800, skipped_unmapped=200)
        slack = MagicMock()

        sync_kr_stock_fundamentals.__wrapped__(service=service, slack_client=slack)  # type: ignore[attr-defined]

        service.sync.assert_called_once()
        slack.send_status.assert_not_called()

    def test_기타_예외는_slack_알림을_발송한다(self) -> None:
        service = MagicMock()
        service.sync.side_effect = RuntimeError("DB 연결 실패")
        slack = MagicMock()

        sync_kr_stock_fundamentals.__wrapped__(service=service, slack_client=slack)  # type: ignore[attr-defined]

        slack.send_status.assert_called_once()
        message = slack.send_status.call_args[0][0]
        assert "펀더멘털 동기화 실패" in message
        assert "DB 연결 실패" in message
