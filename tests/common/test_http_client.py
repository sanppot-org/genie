"""make_api_request — 주문 중복 방지(POST 1회 전송)와 기본 timeout 검증. GET 재시도는 test_bithumb_api.py가 검증."""

from unittest.mock import MagicMock, Mock, patch

import pytest
import requests

from src.common.http_client import HTTPMethod, make_api_request
from src.config import UpbitConfig
from src.scheduled_tasks.tasks import run_strategies
from src.upbit.upbit_api import UpbitAPI

URL = "https://api.example.com/v1/orders"


@pytest.mark.parametrize("error", [requests.ConnectionError("reset"), requests.ReadTimeout("read"), requests.ConnectTimeout("connect")])
def test_upbit_order_is_sent_only_once_on_network_error(error: Exception) -> None:
    """응답을 못 받아도 주문은 이미 접수됐을 수 있다 — 재전송하지 않고 예외를 그대로 올린다."""
    api = UpbitAPI(UpbitConfig.model_construct(upbit_access_key="k", upbit_secret_key="s", base_url="https://api.example.com"))
    with patch("requests.request", side_effect=error) as request, pytest.raises(type(error)):
        api.buy_best_fok_order("KRW-BTC", 10_000)
    assert request.call_count == 1


@pytest.mark.parametrize("method", [m for m in HTTPMethod if m is not HTTPMethod.GET])
def test_non_get_is_never_retried(method: HTTPMethod) -> None:
    with patch("requests.request", side_effect=requests.ConnectionError("reset")) as request, pytest.raises(requests.ConnectionError):
        make_api_request(URL, method)
    assert request.call_count == 1


@pytest.mark.parametrize("method", [HTTPMethod.GET, HTTPMethod.POST])
def test_default_timeout_is_applied_and_overridable(method: HTTPMethod) -> None:
    with patch("requests.request", return_value=Mock()) as request:
        make_api_request(URL, method)
        assert request.call_args.kwargs["timeout"] == (5, 30)
        make_api_request(URL, method, timeout=1)
        assert request.call_args.kwargs["timeout"] == 1


def test_order_network_failure_reaches_status_alert() -> None:
    """주문 응답을 못 받으면 run_strategies가 #genie-status로 알린다."""
    context = MagicMock(tickers=["KRW-BTC"], total_balance=10_000_000)
    context.allocation_manager.get_allocated_amount.return_value = 10_000_000
    context.create_volatility_strategy.return_value.execute.side_effect = requests.ReadTimeout("Read timed out")
    with patch("src.scheduled_tasks.tasks.sleep"):
        run_strategies.__wrapped__(context=context)  # type: ignore[attr-defined]
    context.slack_client.send_status.assert_called_once()
    assert "Read timed out" in context.slack_client.send_status.call_args.args[0]
