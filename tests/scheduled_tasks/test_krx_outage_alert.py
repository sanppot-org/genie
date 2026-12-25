"""KRX 이상 응답을 휴장일(info만)과 영업일 장애(#genie-status 알림)로 구분하는지 검증. 펀더멘털·일봉 공통."""

from datetime import date
from unittest.mock import MagicMock

import pytest

from src.config import HantuConfig
from src.hantu.domestic_api import HantuDomesticAPI
from src.hantu.exceptions import HantuConnectionError
from src.providers.krx_calendar import KrxCalendar
from src.providers.pykrx_fundamental_client import KrxClosedDayError
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError
from src.scheduled_tasks.tasks import sync_kr_stock_daily_candles, sync_kr_stock_fundamentals

EMPTY = EmptyPykrxResponseError("possible KRX outage")
ALL_ZERO = KrxClosedDayError("휴장일 추정")
KIS_DOWN = HantuConnectionError("KIS 점검")


@pytest.mark.parametrize("task", [sync_kr_stock_fundamentals, sync_kr_stock_daily_candles])
@pytest.mark.parametrize(("error", "is_open", "expected"), [
    (EMPTY, True, "영업일"),
    (ALL_ZERO, True, "영업일"),
    (EMPTY, False, None),
    (ALL_ZERO, False, None),
    (EMPTY, KIS_DOWN, "영업일 여부 확인 불가"),
    (ALL_ZERO, KIS_DOWN, None),
])
def test_alerts_only_when_market_was_open(task, error: Exception, is_open: bool | Exception, expected: str | None) -> None:  # noqa: ANN001
    service, slack, calendar = MagicMock(), MagicMock(), MagicMock()
    service.sync.side_effect = error
    calendar.is_open.side_effect = [is_open]

    task.__wrapped__(service=service, slack_client=slack, calendar=calendar)

    if expected is None:
        slack.send_status.assert_not_called()
    else:
        slack.send_status.assert_called_once()
        message = slack.send_status.call_args.args[0]
        assert expected in message and str(error) in message


def _calendar(mocker, output: list[dict[str, str]]):  # noqa: ANN001, ANN202
    fields = {name: "x" for name, field in HantuConfig.model_fields.items() if field.is_required()}
    api = HantuDomesticAPI(HantuConfig.model_construct(**fields, rate_limit_per_sec=10.0, v_rate_limit_per_sec=1.0))
    mocker.patch.object(api, "_get_token", return_value="token")
    response = MagicMock(status_code=200)
    response.json.return_value = {"rt_cd": "0", "msg_cd": "", "msg1": "", "output": output}
    return KrxCalendar(api), mocker.patch("requests.Session.get", return_value=response), mocker.spy(api._rate_limiter, "acquire")


def test_calendar_reads_requested_date_once_per_day_through_rate_limiter(mocker) -> None:  # noqa: ANN001
    calendar, get, acquire = _calendar(mocker, [
        {"bass_dt": "20261225", "wday_dvsn_cd": "06", "bzdy_yn": "N", "tr_day_yn": "Y", "opnd_yn": "N", "sttl_day_yn": "N"},
        {"bass_dt": "20261228", "wday_dvsn_cd": "02", "bzdy_yn": "Y", "tr_day_yn": "Y", "opnd_yn": "Y", "sttl_day_yn": "Y"},
    ])
    assert calendar.is_open(date(2026, 12, 25)) is False
    assert calendar.is_open(date(2026, 12, 25)) is False
    assert get.call_count == acquire.call_count == 1  # KIS 권장: 1일 1회 호출
    assert get.call_args.kwargs["params"]["BASS_DT"] == "20261225"
    assert get.call_args.kwargs["headers"]["tr_id"] == "CTCA0903R"

    assert calendar.is_open(date(2026, 12, 28)) is True
    assert get.call_count == 2


def test_calendar_raises_when_date_is_missing(mocker) -> None:  # noqa: ANN001
    calendar, _, _ = _calendar(mocker, [])
    with pytest.raises(ValueError, match="20261225"):
        calendar.is_open(date(2026, 12, 25))
