"""HantuBaseAPI._request 공통 요청 헬퍼 테스트.

연결 레벨 실패를 HantuConnectionError로 번역하고, 기본 timeout을 강제하는지 검증.
"""
import pytest
import requests

from src.config import HantuConfig
from src.hantu.domestic_api import HantuDomesticAPI
from src.hantu.exceptions import HantuConnectionError, KisRateLimitError
from src.hantu.model.domestic.account_type import AccountType


class TestRequestHelper:
    def _api(self) -> HantuDomesticAPI:
        return HantuDomesticAPI(HantuConfig(), AccountType.VIRTUAL)

    def test_connection_error_translated(self, mocker):
        api = self._api()
        mocker.patch("requests.Session.get", side_effect=requests.ConnectionError("연결 거부"))
        with pytest.raises(HantuConnectionError):
            api._request("get", "http://example.test")

    def test_timeout_translated(self, mocker):
        api = self._api()
        mocker.patch("requests.Session.post", side_effect=requests.Timeout("타임아웃"))
        with pytest.raises(HantuConnectionError):
            api._request("post", "http://example.test")

    def test_default_timeout_injected(self, mocker):
        api = self._api()
        mock_get = mocker.patch("requests.Session.get", return_value=mocker.Mock())
        api._request("get", "http://example.test")
        assert mock_get.call_args.kwargs["timeout"] == (5, 30)

    def test_explicit_timeout_preserved(self, mocker):
        api = self._api()
        mock_get = mocker.patch("requests.Session.get", return_value=mocker.Mock())
        api._request("get", "http://example.test", timeout=1)
        assert mock_get.call_args.kwargs["timeout"] == 1

    def test_non_connection_exception_passthrough(self, mocker):
        api = self._api()
        mocker.patch("requests.Session.get", side_effect=ValueError("기타 오류"))
        with pytest.raises(ValueError):
            api._request("get", "http://example.test")


class TestValidateResponse:
    def test_rate_limit_raises_typed_error(self, mocker):
        """초당 거래건수 초과(EGW00201) 응답은 재시도 대상인 KisRateLimitError로 구분한다."""
        res = mocker.Mock(status_code=500, text='{"rt_cd":"1","msg_cd":"EGW00201","msg1":"초당 거래건수를 초과하였습니다."}')
        res.json.return_value = {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."}
        with pytest.raises(KisRateLimitError):
            HantuDomesticAPI._validate_response(res)

    def test_other_error_raises_generic_and_success_returns_body(self, mocker):
        error = mocker.Mock(status_code=200, text="err")
        error.json.return_value = {"rt_cd": "1", "msg_cd": "OPSQ0001"}
        with pytest.raises(Exception) as exc_info:
            HantuDomesticAPI._validate_response(error)
        assert not isinstance(exc_info.value, KisRateLimitError)

        ok = mocker.Mock(status_code=200)
        ok.json.return_value = {"rt_cd": "0", "output": []}
        assert HantuDomesticAPI._validate_response(ok) == {"rt_cd": "0", "output": []}
