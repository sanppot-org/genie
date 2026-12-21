from datetime import datetime
import logging

import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.common.slack.order_notification import OrderNotification
from src.config import SlackConfig
from src.constants import KST
from src.strategy.order.execution_result import ExecutionResult

logger = logging.getLogger(__name__)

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
        requests.post(url, json=message, headers={"Content-Type": "application/json"})

    def send_report(self, msg: str) -> None:
        self._send_message(self.config.report_url, msg)

    def send_log(self, msg: str) -> None:
        self._send_message(self.config.log_url, msg)

    def send_debug(self, msg: str) -> None:
        self._send_message(self.config.debug_url, msg)

    def send_status(self, msg: str) -> None:
        """#genie-status(실패·오류 알림) 전송. ORCA_ALERT_WEBHOOK_URL이 있으면 Orca로도 미러링한다.

        Slack 전송이 예외를 던져도 Orca 전송은 시도되도록 finally에서 보낸다.
        """
        try:
            self._send_message(self.config.status_url, msg)
        finally:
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
