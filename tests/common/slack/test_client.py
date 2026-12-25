"""SlackClient 클래스 테스트"""

from datetime import datetime
from unittest.mock import Mock, patch

import pytest

from src.common.slack.client import SlackClient
from src.config import SlackConfig
from src.strategy.order.execution_result import ExecutionResult
from src.upbit.model.order import OrderResult, OrderSide, OrderState, OrderType, Trade


@pytest.fixture
def slack_config():
    """SlackConfig 모킹"""
    return Mock(spec=SlackConfig)


@pytest.fixture
def slack_client(slack_config):
    """SlackClient 인스턴스 생성"""
    return SlackClient(slack_config)


class TestSendOrderNotification:
    """SlackClient.send_order_notification() 메서드 테스트"""

    def test_send_order_notification_should_send_buy_message(self, slack_client, slack_config):
        """매수 알림 메시지를 올바른 포맷으로 전송해야 한다"""
        # Given
        order_result = OrderResult(
            uuid="test-uuid",
            side=OrderSide.BID,
            ord_type=OrderType.MARKET,
            price=None,
            state=OrderState.DONE,
            market="KRW-BTC",
            created_at=datetime.now(),
            volume=0.0002,
            remaining_volume=0.0,
            executed_volume=0.0002,
            reserved_fee=0.0,
            remaining_fee=0.0,
            paid_fee=5.0,
            locked=0.0,
            trades_count=1,
            trades=[
                Trade(
                    market="KRW-BTC",
                    uuid="trade-uuid",
                    price=50000000.0,
                    volume=0.0002,
                    funds=10000.0,
                    trend="up",
                    created_at=datetime.now(),
                    side=OrderSide.BID,
                )
            ],
        )
        result = ExecutionResult.buy(strategy_name="test", order_result=order_result)

        with patch.object(slack_client, "send_log") as mock_send:
            # When
            slack_client.send_order_notification(result)

            # Then
            mock_send.assert_called_once()
            call_args = mock_send.call_args[0][0]
            assert "✅ test 전략" in call_args
            assert "매수 완료: KRW-BTC" in call_args
            assert "수량: 0.00020000" in call_args
            assert "가격: 50,000,000.0000원" in call_args
            assert "금액: 10,000.0000원" in call_args

    def test_send_order_notification_should_send_sell_message(self, slack_client, slack_config):
        """매도 알림 메시지를 올바른 포맷으로 전송해야 한다"""
        # Given
        order_result = OrderResult(
            uuid="test-uuid",
            side=OrderSide.ASK,
            ord_type=OrderType.MARKET,
            price=None,
            state=OrderState.DONE,
            market="KRW-ETH",
            created_at=datetime.now(),
            volume=0.05,
            remaining_volume=0.0,
            executed_volume=0.05,
            reserved_fee=0.0,
            remaining_fee=0.0,
            paid_fee=5.0,
            locked=0.0,
            trades_count=1,
            trades=[
                Trade(
                    market="KRW-ETH",
                    uuid="trade-uuid",
                    price=3000000.0,
                    volume=0.05,
                    funds=150000.0,
                    trend="down",
                    created_at=datetime.now(),
                    side=OrderSide.ASK,
                )
            ],
        )
        result = ExecutionResult.sell(strategy_name="test", order_result=order_result)

        with patch.object(slack_client, "send_log") as mock_send:
            # When
            slack_client.send_order_notification(result)

            # Then
            mock_send.assert_called_once()
            call_args = mock_send.call_args[0][0]
            assert "✅ test 전략" in call_args
            assert "매도 완료: KRW-ETH" in call_args
            assert "수량: 0.05000000" in call_args
            assert "가격: 3,000,000.0000원" in call_args
            assert "금액: 150,000.0000원" in call_args

    def test_send_order_notification_should_format_message_correctly(self, slack_client, slack_config):
        """알림 메시지가 올바른 형식으로 포맷팅되어야 한다"""
        # Given
        order_result = OrderResult(
            uuid="test-uuid",
            side=OrderSide.BID,
            ord_type=OrderType.MARKET,
            price=None,
            state=OrderState.DONE,
            market="KRW-XRP",
            created_at=datetime.now(),
            volume=100.5,
            remaining_volume=0.0,
            executed_volume=100.5,
            reserved_fee=0.0,
            remaining_fee=0.0,
            paid_fee=5.0,
            locked=0.0,
            trades_count=1,
            trades=[
                Trade(
                    market="KRW-XRP",
                    uuid="trade-uuid",
                    price=1500.0,
                    volume=100.5,
                    funds=150750.0,
                    trend="up",
                    created_at=datetime.now(),
                    side=OrderSide.BID,
                )
            ],
        )
        result = ExecutionResult.buy(strategy_name="test", order_result=order_result)

        with patch.object(slack_client, "send_log") as mock_send:
            # When
            slack_client.send_order_notification(result)

            # Then
            expected_message = "✅ test 전략\n매수 완료: KRW-XRP\n수량: 100.50000000\n가격: 1,500.0000원\n금액: 150,750.0000원"
            mock_send.assert_called_once_with(expected_message)


class TestSendMessage:
    """SlackClient.send_message() 메서드 테스트"""

    def test_send_message_should_succeed_on_first_try(self, slack_client, slack_config):
        """네트워크 에러 없이 첫 번째 시도에서 성공해야 한다"""
        # Given
        slack_config.url = "https://hooks.slack.com/test"
        message = "테스트 메시지"

        with patch("src.common.slack.client.requests.post") as mock_post:
            mock_post.return_value = Mock(status_code=200)

            # When
            slack_client._send_message(slack_config.url, message)

            # Then
            assert mock_post.call_count == 1

    def test_send_message_should_retry_on_network_error(self, slack_client, slack_config):
        """네트워크 에러 발생 시 재시도해야 한다"""
        # Given
        import requests

        slack_config.url = "https://hooks.slack.com/test"
        message = "테스트 메시지"

        with patch("src.common.slack.client.requests.post") as mock_post:
            # 처음 2번은 ConnectionError, 3번째는 성공
            mock_post.side_effect = [
                requests.exceptions.ConnectionError("Connection failed"),
                requests.exceptions.ConnectionError("Connection failed"),
                Mock(status_code=200),
            ]

            # When
            slack_client._send_message(slack_config.url, message)

            # Then
            assert mock_post.call_count == 3

    def test_send_message_should_raise_exception_after_max_retries(self, slack_client, slack_config):
        """최대 재시도 횟수를 초과하면 예외를 발생시켜야 한다"""
        # Given
        import requests
        from tenacity import RetryError

        slack_config.url = "https://hooks.slack.com/test"
        message = "테스트 메시지"

        with patch("src.common.slack.client.requests.post") as mock_post:
            # 계속 실패
            mock_post.side_effect = requests.exceptions.ConnectionError("Connection failed")

            # When & Then
            with pytest.raises(RetryError):
                slack_client._send_message(slack_config.url, message)

            # 최대 3회 재시도
            assert mock_post.call_count == 3

    def test_send_message_should_retry_on_timeout(self, slack_client, slack_config):
        """타임아웃 발생 시 재시도해야 한다"""
        # Given
        import requests

        slack_config.url = "https://hooks.slack.com/test"
        message = "테스트 메시지"

        with patch("src.common.slack.client.requests.post") as mock_post:
            # 처음에는 Timeout, 두 번째는 성공
            mock_post.side_effect = [
                requests.exceptions.Timeout("Request timeout"),
                Mock(status_code=200),
            ]

            # When
            slack_client._send_message(slack_config.url, message)

            # Then
            assert mock_post.call_count == 2


def _fail_only(failing_url):
    """지정한 url로의 POST만 ConnectionError를 던지는 requests.post side_effect"""
    import requests

    def post(url, **_: object):
        if url == failing_url:
            raise requests.exceptions.ConnectionError("down")
        return Mock()

    return post


class TestSendStatusOrcaMirror:
    """send_status()의 Orca 웹훅 미러링 테스트"""

    STATUS_URL = "https://hooks.slack.com/status"
    ORCA_URL = "https://orca.example/alert"

    def _client(self, orca_url):
        config = SlackConfig.model_construct(status_url=self.STATUS_URL, orca_alert_url=orca_url)
        return SlackClient(config)

    def test_mirrors_failure_to_orca_and_survives_orca_errors(self):
        """Slack과 같은 본문을 Orca로도 보내고, Orca가 실패해도 예외 없이 WARNING만 남긴다"""
        client = self._client(self.ORCA_URL)
        with patch("src.common.slack.client.requests.post") as mock_post:
            client.send_status("배당 동기화 실패: boom")

            assert mock_post.call_count == 2
            orca_call = next(c for c in mock_post.call_args_list if c.args[0] == self.ORCA_URL)
            payload = orca_call.kwargs["json"]
            assert payload["source"] == "genie"
            assert payload["text"] == "배당 동기화 실패: boom"
            assert datetime.fromisoformat(payload["at"]).utcoffset().total_seconds() == 9 * 3600
            assert orca_call.kwargs["timeout"] == 5

            mock_post.reset_mock()
            mock_post.side_effect = _fail_only(self.ORCA_URL)
            with patch("src.common.slack.client.logger") as mock_logger:
                client.send_status("실패")
            mock_logger.warning.assert_called_once()

    def test_orca_is_sent_even_when_slack_fails(self):
        """Slack 전송이 재시도 끝에 실패해도 Orca 전송은 시도되고, 호출자(동기화·주문)로 예외가 새지 않는다"""
        client = self._client(self.ORCA_URL)
        with patch("src.common.slack.client.requests.post") as mock_post, patch("src.common.slack.client.SlackClient._send_message.retry.sleep"):
            mock_post.side_effect = _fail_only(self.STATUS_URL)
            client.send_status("실패")
            assert [c.args[0] for c in mock_post.call_args_list] == [self.STATUS_URL] * 3 + [self.ORCA_URL]

    def test_no_orca_call_when_unset(self):
        """ORCA_ALERT_WEBHOOK_URL 미설정 시 Slack만 보낸다"""
        client = self._client(None)
        with patch("src.common.slack.client.requests.post") as mock_post:
            client.send_status("실패")
            mock_post.assert_called_once()
            assert mock_post.call_args.args[0] == self.STATUS_URL


class TestSlackHttpFailure:
    """폐기된 웹훅(4xx)·무응답 처리"""

    URL = "https://hooks.slack.com/services/T0/B0/secret"

    def _revoked(self):
        import requests

        response = requests.Response()
        response.status_code, response.url, response.reason = 404, self.URL, "Not Found"
        return response

    def test_error_status_is_a_failure_and_every_request_has_timeout(self):
        from tenacity import RetryError

        client = SlackClient(SlackConfig.model_construct(status_url=self.URL, orca_alert_url=None))
        with patch("src.common.slack.client.requests.post", return_value=self._revoked()) as mock_post, \
                patch("src.common.slack.client.SlackClient._send_message.retry.sleep"), pytest.raises(RetryError):
            client._send_message(self.URL, "실패")
        assert mock_post.call_count == 3
        assert all(c.kwargs["timeout"] == 10 for c in mock_post.call_args_list)

    @pytest.mark.parametrize("method", ["send_log", "send_debug", "send_report", "send_status"])
    def test_failure_is_logged_without_webhook_secret_and_not_raised(self, method, caplog):
        """주문 체결 직후의 send_log가 예외를 던지면 포지션 캐시가 저장되지 않는다 — 알림 실패는 로그로만 남긴다"""
        client = SlackClient(SlackConfig.model_construct(
            log_url=self.URL, debug_url=self.URL, report_url=self.URL, status_url=self.URL, orca_alert_url=None))
        with patch("src.common.slack.client.requests.post", return_value=self._revoked()), \
                patch("src.common.slack.client.SlackClient._send_message.retry.sleep"):
            getattr(client, method)("본문")
        assert "HTTPError" in caplog.text and "404" in caplog.text
        assert "secret" not in caplog.text
