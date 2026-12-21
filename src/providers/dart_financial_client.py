"""DART OpenAPI 원본 응답 클라이언트 (재무제표·배당·주식총수).

수집기가 DB에 원본 캐시하기 위한 raw JSON 행을 그대로 돌려준다(정규화는 별도 단계).

설계 메모:
- status "000"(정상)·"013"(데이터 없음)만 정상 반환. 나머지 비정상 코드는 예외(spec §5.1, §7.3).
- 재시도는 네트워크 오류·HTTP 5xx·status "900"(일시 오류)만. 한도초과(020)·점검(800)·인증(01x/901)은
  재시도 없이 즉시 예외 — 호출측이 수집 중단을 판단한다.
- OpenDartReader는 생성 시 corpCode.xml을 다운로드하므로 `corp_code_of` 첫 호출 때 지연 생성.
- API 키는 로그/예외 메시지에 노출하지 않는다.
"""

from dataclasses import dataclass
import logging
import threading
import time

from opendartreader import OpenDartReader
import requests
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.config import OpenDartConfig

logger = logging.getLogger(__name__)

ENDPOINT_FINANCIALS = "fnlttSinglAcntAll"
ENDPOINT_DIVIDENDS = "alotMatter"
ENDPOINT_SHARES = "stockTotqySttus"
REPRT_ANNUAL = "11011"
REPRT_Q1 = "11013"
REPRT_HALF = "11012"
REPRT_Q3 = "11014"
DART_MIN_YEAR = 2015

_BASE_URL = "https://opendart.fss.or.kr/api"
_REQUEST_TIMEOUT_SEC = 30
_STATUS_OK = "000"
_STATUS_NO_DATA = "013"
_STATUS_TRANSIENT = "900"
_AUTH_STATUSES = frozenset({"010", "011", "012", "901"})


class DartApiError(Exception):
    """DART 비정상 응답 (그 외 코드, 900은 재시도 소진 후)."""


class DartQuotaExceededError(DartApiError):
    """020: 요청 한도 초과."""


class DartMaintenanceError(DartApiError):
    """800: 서비스 점검."""


class DartAuthError(DartApiError):
    """010/011/012/901: 인증키 문제."""


class _RetryableDartError(DartApiError):
    """재시도 대상 (HTTP 5xx, status 900). 소진 시 DartApiError로 전파."""


@dataclass(frozen=True)
class DartResponse:
    status: str  # "000" | "013"
    message: str
    rows: list[dict]


class DartFinancialClient:
    """OpenDART 재무제표·배당·주식총수 원본 조회."""

    def __init__(self, config: OpenDartConfig, min_interval_sec: float = 0.2) -> None:
        self._api_key = config.api_key
        self._min_interval_sec = min_interval_sec
        self._reader: OpenDartReader | None = None
        self._last_call_at: float | None = None
        self._lock = threading.Lock()

    def corp_code_of(self, stock_code: str) -> str | None:
        """종목코드 → DART corp_code. 매핑 실패는 None, corpCode.xml 다운로드(첫 호출)·조회 실패는 DartApiError.

        OpenDartReader는 `requests.get(..., params={'crtfc_key': ...})`로 corpCode.xml을 받으므로 requests 오류 메시지엔
        키가 든 URL이 있다. 원 메시지는 버리고 예외 타입명만 남기며, except 밖에서 던져 `__context__`에도 원 예외를 남기지 않는다.
        """
        failure: str | None = None
        try:
            if self._reader is None:
                self._reader = OpenDartReader(self._api_key)
            reader = self._reader
            try:
                code = reader.find_corp_code(stock_code)
            except ValueError:
                return None
        except Exception as e:  # requests.RequestException 포함 — 어떤 예외든 메시지를 남기지 않는다
            failure = type(e).__name__
        if failure is not None:
            raise DartApiError(f"corpCode.xml 다운로드 실패: {failure}") from None
        return str(code) if code else None

    def fetch(
            self, endpoint: str, corp_code: str, bsns_year: int, fs_div: str | None = None, reprt_code: str = REPRT_ANNUAL,
    ) -> DartResponse:
        """정기보고서 원본 조회(기본 사업보고서 11011, 분기·반기는 재무제표만 쓴다). 재무제표(`fs_div`)는 SCE(자본변동표) 행을 제거한다."""
        params: dict[str, str | int] = {
            "crtfc_key": self._api_key,
            "corp_code": corp_code,
            "bsns_year": bsns_year,
            "reprt_code": reprt_code,
        }
        if fs_div is not None:
            params["fs_div"] = fs_div
        try:
            res = self._get_with_retry(endpoint, params)
        except _RetryableDartError as e:
            raise DartApiError(str(e)) from e
        if endpoint == ENDPOINT_FINANCIALS:
            res = DartResponse(res.status, res.message, [r for r in res.rows if r.get("sj_div") != "SCE"])
        return res

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=10),
        retry=retry_if_exception_type(_RetryableDartError),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def _get_with_retry(self, endpoint: str, params: dict[str, str | int]) -> DartResponse:
        self._throttle()
        try:
            resp = requests.get(f"{_BASE_URL}/{endpoint}.json", params=params, timeout=_REQUEST_TIMEOUT_SEC)
        except requests.RequestException as e:
            # requests 예외 메시지에 쿼리스트링(crtfc_key)이 포함될 수 있어 타입명만 노출(로그·예외 모두)
            raise _RetryableDartError(f"DART 네트워크 오류 endpoint={endpoint}: {type(e).__name__}") from None
        if resp.status_code >= 500:
            raise _RetryableDartError(f"DART HTTP {resp.status_code} endpoint={endpoint}")
        try:
            body = resp.json()
        except ValueError:  # requests.JSONDecodeError 포함(RequestException 하위이기도 함). 재시도 안 함.
            raise DartApiError(f"DART 응답이 JSON이 아님 ({endpoint}) http={resp.status_code}") from None
        status = str(body.get("status", ""))
        message = str(body.get("message", ""))
        if status in (_STATUS_OK, _STATUS_NO_DATA):
            return DartResponse(status, message, list(body.get("list") or []))
        if status == _STATUS_TRANSIENT:
            raise _RetryableDartError(f"DART status=900 endpoint={endpoint}: {message}")
        text = f"DART status={status} endpoint={endpoint}: {message}"
        if status == "020":
            raise DartQuotaExceededError(text)
        if status == "800":
            raise DartMaintenanceError(text)
        if status in _AUTH_STATUSES:
            raise DartAuthError(text)
        raise DartApiError(text)

    def _throttle(self) -> None:
        """마지막 호출 시각 기준으로 최소 호출 간격 보장."""
        with self._lock:
            if self._last_call_at is not None:
                wait = self._min_interval_sec - (time.monotonic() - self._last_call_at)
                if wait > 0:
                    time.sleep(wait)
            self._last_call_at = time.monotonic()
