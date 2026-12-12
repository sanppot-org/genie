import traceback
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.config import OpenDartConfig
from src.providers.dart_financial_client import (
    ENDPOINT_DIVIDENDS,
    ENDPOINT_FINANCIALS,
    ENDPOINT_SHARES,
    DartApiError,
    DartAuthError,
    DartFinancialClient,
    DartMaintenanceError,
    DartQuotaExceededError,
)


def _json(body: dict, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


@pytest.fixture
def fake_get():
    with patch("src.providers.dart_financial_client.requests.get") as get, \
            patch("src.providers.dart_financial_client.time.sleep"), \
            patch("tenacity.nap.time.sleep"):
        yield get


@pytest.fixture
def client() -> DartFinancialClient:
    return DartFinancialClient(OpenDartConfig(DART_API_KEY="dummy"))


def test_fetch_ok_drops_sce_rows(client, fake_get):
    fake_get.return_value = _json({"status": "000", "message": "정상", "list": [{"sj_div": "BS"}, {"sj_div": "SCE"}]})
    res = client.fetch(ENDPOINT_FINANCIALS, "00126380", 2024, "CFS")
    assert res.status == "000" and res.rows == [{"sj_div": "BS"}]
    assert fake_get.call_args.kwargs["params"]["fs_div"] == "CFS"
    assert fake_get.call_args.kwargs["params"]["reprt_code"] == "11011"
    assert fake_get.call_args.args[0].endswith("/fnlttSinglAcntAll.json")


def test_fetch_no_data_returns_013(client, fake_get):
    fake_get.return_value = _json({"status": "013", "message": "조회된 데이타가 없습니다."})
    res = client.fetch(ENDPOINT_DIVIDENDS, "00126380", 2015)
    assert res.status == "013" and res.rows == []
    assert "fs_div" not in fake_get.call_args.kwargs["params"]


@pytest.mark.parametrize("status,exc", [("020", DartQuotaExceededError), ("800", DartMaintenanceError),
                                        ("010", DartAuthError), ("011", DartAuthError), ("012", DartAuthError),
                                        ("901", DartAuthError), ("100", DartApiError)])
def test_fetch_error_statuses_raise_without_retry(client, fake_get, status, exc):
    fake_get.return_value = _json({"status": status, "message": "x"})
    with pytest.raises(exc):
        client.fetch(ENDPOINT_SHARES, "00126380", 2024)
    assert fake_get.call_count == 1


def test_fetch_retries_network_error_then_succeeds(client, fake_get):
    fake_get.side_effect = [requests.ConnectionError("boom"), _json({"status": "000", "message": "정상", "list": []})]
    assert client.fetch(ENDPOINT_SHARES, "00126380", 2024).status == "000"
    assert fake_get.call_count == 2


def test_fetch_retries_5xx_and_900_then_gives_up(client, fake_get):
    fake_get.side_effect = [_json({}, 503), _json({"status": "900", "message": "x"}), _json({"status": "900", "message": "x"})]
    with pytest.raises(DartApiError):
        client.fetch(ENDPOINT_SHARES, "00126380", 2024)
    assert fake_get.call_count == 3


def test_corp_code_of_is_lazy_and_maps_failure_to_none():
    with patch("src.providers.dart_financial_client.OpenDartReader") as reader_cls:
        c = DartFinancialClient(OpenDartConfig(DART_API_KEY="dummy"))
        reader_cls.assert_not_called()
        reader_cls.return_value.find_corp_code.side_effect = [ValueError("no"), "00126380"]
        assert c.corp_code_of("999999") is None
        assert c.corp_code_of("005930") == "00126380"
        reader_cls.assert_called_once_with("dummy")


def test_api_key_never_leaks_into_logs_or_exception(fake_get, caplog):
    c = DartFinancialClient(OpenDartConfig(DART_API_KEY="TESTKEY123"))
    err = requests.ConnectionError("HTTPSConnectionPool: url: /api/alotMatter.json?crtfc_key=TESTKEY123&corp_code=1")
    fake_get.side_effect = [err, err, err]
    with caplog.at_level("DEBUG"), pytest.raises(DartApiError) as exc_info:
        c.fetch(ENDPOINT_DIVIDENDS, "00126380", 2024)
    assert fake_get.call_count == 3
    assert "TESTKEY123" not in str(exc_info.value) and "TESTKEY123" not in repr(exc_info.value.__cause__)
    assert caplog.records and all("TESTKEY123" not in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("cause", [
    requests.ConnectionError("HTTPSConnectionPool: url: /api/corpCode.xml?crtfc_key=TESTKEY123"),
    ValueError("crtfc_key=TESTKEY123"),  # 생성 단계 ValueError는 매핑 실패(None)가 아니라 다운로드 실패
])
def test_corp_code_download_error_never_leaks_api_key(caplog, cause):
    c = DartFinancialClient(OpenDartConfig(DART_API_KEY="TESTKEY123"))
    with patch("src.providers.dart_financial_client.OpenDartReader", side_effect=cause), caplog.at_level("DEBUG"), \
            pytest.raises(DartApiError) as exc_info:
        c.corp_code_of("005930")
    exc = exc_info.value
    assert str(exc) == f"corpCode.xml 다운로드 실패: {type(cause).__name__}"
    assert exc.__cause__ is None and exc.__context__ is None
    assert "TESTKEY123" not in "".join(traceback.format_exception(exc))
    assert all("TESTKEY123" not in r.getMessage() for r in caplog.records)


def test_non_json_body_raises_plain_dart_api_error_without_retry(client, fake_get):
    bad = _json({})
    bad.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value: crtfc_key=TESTKEY123", "<html>", 0)
    fake_get.return_value = bad
    with pytest.raises(DartApiError) as exc_info:
        client.fetch(ENDPOINT_SHARES, "00126380", 2024)
    assert type(exc_info.value) is DartApiError
    assert "TESTKEY123" not in str(exc_info.value) and exc_info.value.__cause__ is None
    assert fake_get.call_count == 1
