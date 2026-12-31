"""Tests for PykrxDailyCandleClient (수정주가 종목별 조회)."""

from collections.abc import Iterator
from datetime import date
from unittest.mock import Mock, patch

import pytest
from tenacity import wait_none

from src.providers.pykrx_daily_candle_client import (
    NaverBlockedError,
    NaverChartError,
    PykrxAdjustedCandle,
    PykrxDailyCandleClient,
)
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError

_REQUEST = "src.providers.pykrx_daily_candle_client.make_api_request"


def _response(*rows: str, status: int = 200, text: str | None = None) -> Mock:
    """네이버 siseJson 응답 형태: 작은따옴표 헤더 + 외국인소진율이 빈 오래된 행."""
    header = "['날짜', '시가', '고가', '저가', '종가', '거래량', '외국인소진율']"
    body = "\n\n [" + ",\n\t\n".join([header, *rows]) + "\n]\n" if text is None else text
    return Mock(status_code=status, text=body, content=body.encode())


@pytest.fixture
def client() -> Iterator[PykrxDailyCandleClient]:
    retrying = PykrxDailyCandleClient.fetch_adjusted_by_ticker.retry  # type: ignore[attr-defined]
    with patch.object(retrying, "wait", wait_none()):
        yield PykrxDailyCandleClient()


class TestFetchAdjustedByTicker:
    def test_전체_기간을_날짜로_요청하고_거래정지_row는_스킵(self, client: PykrxDailyCandleClient) -> None:
        response = _response(
            '["19900302", 420, 430, 410, 423, 26240, ]',
            '["20180430", 0, 0, 0, 53000, 0, 52.1]',  # 액면분할 준비 거래정지
            '["20180504", 53000, 53900, 51800, 51900, 39565391, 52.0]',
        )
        with patch(_REQUEST, return_value=response) as request:
            result = client.fetch_adjusted_by_ticker("005930", date(1990, 3, 2), date(2026, 12, 31))

        assert result == [
            PykrxAdjustedCandle(date=date(1990, 3, 2), open=420, high=430, low=410, close=423, volume=26240),
            PykrxAdjustedCandle(date=date(2018, 5, 4), open=53000, high=53900, low=51800, close=51900, volume=39565391),
        ]
        params = request.call_args.kwargs["params"]
        assert (params["symbol"], params["startTime"], params["endTime"]) == ("005930", "19900302", "20261231")
        assert "count" not in params  # 행 수 상한(3,000)이 있는 옛 방식으로 되돌아가지 않게

    def test_차단_응답은_빈_응답과_구분하고_재시도하지_않음(self, client: PykrxDailyCandleClient) -> None:
        with patch(_REQUEST, return_value=_response(status=403, text="")) as request, \
                pytest.raises(NaverBlockedError, match="HTTP 403.*005930"):
            client.fetch_adjusted_by_ticker("005930", date(2018, 1, 1), date(2018, 1, 2))
        assert request.call_count == 1

    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (_response(), EmptyPykrxResponseError),  # 헤더만 = 데이터 없음
            (_response(status=502, text="bad gateway"), NaverChartError),
            (_response(text="<html>점검 중</html>"), NaverChartError),
        ],
    )
    def test_빈_응답과_일시_오류는_재시도후_에러(
        self, client: PykrxDailyCandleClient, response: Mock, error: type[Exception]
    ) -> None:
        with patch(_REQUEST, return_value=response) as request, pytest.raises(error):
            client.fetch_adjusted_by_ticker("005930", date(2018, 1, 1), date(2018, 1, 2))
        assert request.call_count == 3


class TestFetchByDate:
    def test_pykrx_컬럼누락_key_error_재시도후_빈응답에러(self) -> None:
        """pykrx 내부의 예상 OHLCV 컬럼 누락도 빈 응답으로 정규화해 재시도한다."""
        original_wait = PykrxDailyCandleClient.fetch_by_date.retry.wait  # type: ignore[attr-defined]
        PykrxDailyCandleClient.fetch_by_date.retry.wait = wait_none()  # type: ignore[attr-defined]
        try:
            with patch(
                "src.providers.pykrx_daily_candle_client.stock.get_market_ohlcv",
                side_effect=KeyError("None of [Index(['시가', '고가'])] are in the [columns]"),
            ) as mocked:
                with pytest.raises(EmptyPykrxResponseError) as exc_info:
                    PykrxDailyCandleClient().fetch_by_date(date(2026, 8, 21))

            assert mocked.call_count == 3
            assert isinstance(exc_info.value.__cause__, KeyError)
        finally:
            PykrxDailyCandleClient.fetch_by_date.retry.wait = original_wait  # type: ignore[attr-defined]
