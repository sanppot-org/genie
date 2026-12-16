import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, ClassVar, cast

import requests
from requests import Response

from src.config import HantuConfig
from src.hantu.exceptions import RATE_LIMIT_CODE, HantuConnectionError, KisRateLimitError
from src.hantu.model import access_token
from src.hantu.model.domestic.account_type import AccountType
from src.hantu.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)


class HantuBaseAPI:
    """한국투자증권 API 베이스 클라이언트

    국내/해외 API에서 공통으로 사용하는 기능을 제공합니다.

    Args:
        config: 한투 API 설정
        account_type: 계좌 타입 (REAL: 실제 계좌, VIRTUAL: 가상 계좌)
    """

    # 토큰 경로별 공유 캐시·락 — 국내/해외 인스턴스가 같은 경로면 토큰 하나를 공유한다.
    # 메모리 캐시는 요청마다의 파일 읽기를 없애고, 파일은 프로세스 간(수동 스크립트 등) 공유용으로 남긴다.
    _token_cache: ClassVar[dict[str, access_token.ResponseBody]] = {}
    _token_locks: ClassVar[dict[str, threading.Lock]] = {}
    # 프로세스 전체가 공유하는 HTTP 세션 — 요청마다의 TCP·TLS 연결 수립을 없앤다(urllib3 연결 풀은 스레드 안전,
    # KIS는 쿠키를 쓰지 않음). 자동 재시도 어댑터는 두지 않는다(주문 POST 중복 전송 방지).
    _session: ClassVar[requests.Session] = requests.Session()
    # 앱키별 공유 속도 제한기 — KIS 한도는 앱키 단위라 국내/해외 인스턴스(같은 앱키)가 한도를 나눠 쓴다.
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    # 제한기를 지켜도 KIS가 초당 거래건수 초과(EGW00201)를 줄 때 같은 GET 요청을 다시 보내는 횟수·간격(1초, 2초, 3초).
    # 연속조회(배당·잔고 등)가 한 페이지 실패로 처음부터 다시 받거나 job 전체가 실패하지 않게 한다.
    _RATE_LIMIT_RETRIES: ClassVar[int] = 3
    _RATE_LIMIT_BACKOFF_SEC: ClassVar[float] = 1.0

    def __init__(self, config: HantuConfig, account_type: AccountType = AccountType.REAL) -> None:
        self.config = config
        self.account_type = account_type

        # 계좌 타입에 따라 적절한 설정 선택
        if account_type == AccountType.REAL:
            self.cano = config.cano
            self.acnt_prdt_cd = config.acnt_prdt_cd
            self.app_key = config.app_key
            self.app_secret = config.app_secret
            self.url_base = config.url_base
            self.token_path = config.token_path
            rate_limit_per_sec = config.rate_limit_per_sec
        else:  # AccountType.VIRTUAL
            self.cano = config.v_cano
            self.acnt_prdt_cd = config.v_acnt_prdt_cd
            self.app_key = config.v_app_key
            self.app_secret = config.v_app_secret
            self.url_base = config.v_url_base
            self.token_path = config.v_token_path
            rate_limit_per_sec = config.v_rate_limit_per_sec
        self._rate_limiter = self._rate_limiters.setdefault(self.app_key, RateLimiter(rate_limit_per_sec))

    def _request(self, method: str, url: str, **kwargs: object) -> Response:
        """KIS API 공통 HTTP 요청 헬퍼.

        모든 KIS 호출(토큰 발급·주문 포함)이 앱키별 공유 속도 제한기를 거친다.
        GET은 초당 거래건수 초과(EGW00201) 응답이면 잠시 쉬고 같은 요청을 다시 보낸다(조회라 재전송 안전).
        POST(주문·토큰)는 재전송하지 않는다. 재시도를 소진하면 마지막 응답을 그대로 돌려줘
        `_validate_response`가 `KisRateLimitError`로 올린다.
        연결 레벨 실패(ConnectionError/Timeout)를 HantuConnectionError로 번역해 re-raise한다.
        번역만 할 뿐 삼키지 않으므로, 매매 주문 등 호출부는 여전히 실패로 표면화된다.
        기본 timeout을 강제해 점검 중 half-open 커넥션에서 소켓이 무한 대기하는 것을 막는다.
        """
        kwargs.setdefault("timeout", (5, 30))  # (connect 5s, read 30s)
        retries = self._RATE_LIMIT_RETRIES if method.lower() == "get" else 0
        attempt = 0
        while True:
            res = self._send(method, url, kwargs)
            if attempt >= retries or not self._is_rate_limited(res):
                return res
            attempt += 1
            wait = self._RATE_LIMIT_BACKOFF_SEC * attempt
            logger.warning("KIS 초당 거래건수 초과 — %.0f초 후 재시도 (%d/%d): %s", wait, attempt, retries, url)
            time.sleep(wait)

    def _send(self, method: str, url: str, kwargs: dict[str, object]) -> Response:
        """속도 제한기를 거쳐 1회 전송하고, 연결 레벨 실패를 HantuConnectionError로 번역한다."""
        self._rate_limiter.acquire()
        try:
            return cast(Response, getattr(self._session, method.lower())(url, **kwargs))
        except (requests.ConnectionError, requests.Timeout) as e:
            logger.warning("KIS API 연결 실패 [%s %s]: %s", method.upper(), url, e)
            raise HantuConnectionError(str(e)) from e

    @staticmethod
    def _is_rate_limited(res: Response) -> bool:
        """EGW00201 응답인지 판별. KIS는 이 오류를 HTTP 500으로 주므로, 200 응답은 본문을 파싱하지 않는다."""
        if res.status_code == 200:
            return False
        try:
            body = res.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("msg_cd") == RATE_LIMIT_CODE

    def _make_token(self) -> access_token.ResponseBody:
        """OAuth2 액세스 토큰 발급 후 토큰 파일에 저장."""
        request_body = access_token.RequestBody(appkey=self.app_key, appsecret=self.app_secret)

        res = self._request("post", f"{self.url_base}/oauth2/tokenP", data=request_body.model_dump_json())

        if res.status_code != 200:
            raise Exception(f"KIS 토큰 발급 실패: {res.status_code} {res.text}")

        token = access_token.ResponseBody.model_validate(res.json())
        self._write_token_file(token)
        logger.info("KIS 토큰 발급 완료 (만료: %s)", token.access_token_token_expired)
        return token

    def _get_token(self) -> str:
        """액세스 토큰 반환 — 메모리 캐시 → 토큰 파일 → 신규 발급 순.

        유효한 메모리 캐시가 있으면 디스크 I/O 없이 반환한다. 만료 시에는 경로별 락 안에서
        재확인 후 파일을 읽고(다른 프로세스가 이미 갱신했을 수 있음), 그래도 만료면 1회만 발급한다.
        동시 갱신이 KIS 토큰 발급 제한(1분 1회)에 걸려 실패하는 경합을 막는다.
        """
        cached = self._token_cache.get(self.token_path)
        if cached is not None and not cached.is_expired():
            return cached.access_token

        with self._token_locks.setdefault(self.token_path, threading.Lock()):
            cached = self._token_cache.get(self.token_path)
            if cached is None or cached.is_expired():
                cached = self._read_token_file()
            if cached is None or cached.is_expired():
                cached = self._make_token()
            self._token_cache[self.token_path] = cached
            return cached.access_token

    def _read_token_file(self) -> access_token.ResponseBody | None:
        """토큰 파일 로드. 없거나 깨졌으면 None."""
        try:
            return access_token.ResponseBody.model_validate_json(Path(self.token_path).read_text())
        except (OSError, ValueError):
            return None

    def _write_token_file(self, token: access_token.ResponseBody) -> None:
        """임시 파일에 쓴 뒤 교체 — 다른 프로세스가 쓰다 만 파일을 읽어 재발급하는 일을 막는다."""
        token_file = Path(self.token_path)
        token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = token_file.with_name(f"{token_file.name}.{os.getpid()}.tmp")
        tmp_file.write_text(token.model_dump_json())
        os.replace(tmp_file, token_file)

    @staticmethod
    def _validate_response(res: Response) -> dict[str, Any]:
        """HTTP 200 + rt_cd "0"이면 파싱한 본문을 반환, 아니면 예외.

        초당 거래건수 초과(msg_cd EGW00201)는 재시도 대상인 `KisRateLimitError`, 그 외는 `Exception`.
        """
        try:
            body = res.json()
        except ValueError:
            if res.status_code == 200:
                raise  # 200인데 JSON이 아니면 기존처럼 requests.JSONDecodeError(RequestException 계열 → provider 재시도)
            body = None
        if res.status_code == 200 and isinstance(body, dict) and body.get("rt_cd") == "0":
            return body
        if isinstance(body, dict) and body.get("msg_cd") == RATE_LIMIT_CODE:
            logger.warning("KIS 초당 거래건수 초과: %s", res.text)
            raise KisRateLimitError(f"Error: {res.text}")
        logger.error(f"Error Code : {res.status_code} | {res.text}")
        raise Exception(f"Error: {res.text}")
