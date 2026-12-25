"""공통 HTTP 클라이언트 모듈

API 요청을 위한 재시도 로직이 포함된 HTTP 클라이언트 함수를 제공합니다.
"""

from enum import Enum

import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential


class HTTPMethod(str, Enum):
    """HTTP 메서드"""

    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"
    PATCH = "PATCH"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"


# (connect, read) 초 — KIS(`HantuBaseAPI._request`)와 같은 값. 응답 없는 소켓에서 무한 대기하는 것을 막는다.
DEFAULT_TIMEOUT = (5, 30)


def make_api_request(url: str, method: HTTPMethod = HTTPMethod.GET, **kwargs: object) -> requests.Response:  # type: ignore[no-any-unimported]
    """API 요청을 수행합니다. (GET만 재시도)

    GET은 네트워크 에러나 타임아웃 발생 시 최대 3회까지 시도합니다.
    재시도 간격은 지수 백오프 방식으로 1초부터 시작하여 최대 4초까지 증가합니다.
    그 외 메서드(주문 POST 등)는 한 번만 보냅니다 — 응답을 못 받았어도 서버에는 접수됐을 수 있어
    재전송하면 주문이 중복될 수 있습니다.

    Args:
        method: HTTP 메서드 (HTTPMethod enum)
        url: 완전한 URL (예: "https://api.example.com/v1/endpoint")
        **kwargs: requests.request에 전달할 추가 인자 (headers, json, params 등). timeout 기본값은 DEFAULT_TIMEOUT

    Returns:
        API 응답

    Raises:
        requests.ConnectionError: 네트워크 연결 실패 (GET은 3회 시도 후)
        requests.Timeout: 요청 타임아웃 (GET은 3회 시도 후)
    """
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    send = _request_with_retry if method is HTTPMethod.GET else _request
    return send(url, method, **kwargs)


def _request(url: str, method: HTTPMethod, **kwargs: object) -> requests.Response:  # type: ignore[no-any-unimported]
    return requests.request(method.value, url, **kwargs)  # type: ignore[arg-type]


_request_with_retry = retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=4),
    retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
    reraise=True,
)(_request)
