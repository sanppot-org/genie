from datetime import datetime
import logging

import requests
from tenacity import RetryError, retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.common.slack.order_notification import OrderNotification
from src.config import SlackConfig
from src.constants import KST
from src.strategy.order.execution_result import ExecutionResult

logger = logging.getLogger(__name__)

SLACK_TIMEOUT_SECONDS = 10
ORCA_ALERT_TIMEOUT_SECONDS = 5


class SlackClient:
    def __init__(self, config: SlackConfig) -> None:
        self.config = config

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type(requests.exceptions.RequestException),
    )
    def _send_message(self, url: str, msg: str) -> None:
        now = datetime.now(KST)
        message = {"text": f"""[{now.strftime("%Y-%m-%d %H:%M:%S")}]\n{str(msg)}"""}
        response = requests.post(url, json=message, headers={"Content-Type": "application/json"}, timeout=SLACK_TIMEOUT_SECONDS)
        response.raise_for_status()  # 폐기된 웹훅의 4xx를 성공으로 넘기지 않는다

    def _notify(self, channel: str, url: str, msg: str) -> None:
        """전송 실패를 로그로만 남긴다. 알림 실패가 주문·동기화 등 호출자의 작업을 깨뜨리면 안 된다."""
        try:
            self._send_message(url, msg)
        except Exception as e:
            cause = (e.last_attempt.exception() if isinstance(e, RetryError) else None) or e
            status = cause.response.status_code if isinstance(cause, requests.HTTPError) and cause.response is not None else None
            # requests 예외 메시지에는 웹훅 URL(비밀값)이 들어 있어 종류와 상태 코드만 남긴다
            logger.error("Slack 전송 실패 channel=%s error=%s status=%s", channel, type(cause).__name__, status)

    def send_report(self, msg: str) -> None:
        self._notify("report", self.config.report_url, msg)

    def send_log(self, msg: str) -> None:
        self._notify("log", self.config.log_url, msg)

    def send_debug(self, msg: str) -> None:
        self._notify("debug", self.config.debug_url, msg)

    def send_status(self, msg: str) -> None:
        """#genie-status(실패·오류 알림) 전송. ORCA_ALERT_WEBHOOK_URL이 있으면 Orca로도 미러링한다.

        Slack 전송이 실패해도 Orca 전송은 시도된다.
        """
        self._notify("status", self.config.status_url, msg)
        self._send_orca_alert(msg)

    def _send_orca_alert(self, msg: str) -> None:
        url = self.config.orca_alert_url
        if not url:
            return
        payload = {"source": "genie", "text": str(msg), "at": datetime.now(KST).isoformat()}
        try:
            response = requests.post(url, json=payload, timeout=ORCA_ALERT_TIMEOUT_SECONDS)
            response.raise_for_status()
        except Exception as e:  # 알림 미러링 실패가 호출자를 깨뜨리면 안 된다
            logger.warning("Orca 알림 전송 실패: %s", type(e).__name__)

    def send_order_notification(self, result: ExecutionResult) -> None:
        """
        주문 완료 시 Slack 알림 발송

        Args:
            result: 주문 결과
        """
        notification = OrderNotification.from_result(result)
        self.send_log(notification.to_message())
