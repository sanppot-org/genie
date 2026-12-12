import requests


class HantuConnectionError(requests.exceptions.RequestException):
    """KIS API 서버 연결 불가(점검/네트워크 장애 등 전송 계층 실패).

    requests.exceptions.RequestException 하위로 정의하여, 기존 KIS provider들의
    tenacity `retry_if_exception_type(requests.RequestException)` 및
    `except requests.RequestException` 블록과 완전 호환된다.
    """


RATE_LIMIT_CODE = "EGW00201"


class KisRateLimitError(Exception):
    """KIS 초당 거래건수 초과(EGW00201). 일시적이므로 재시도 대상.

    `_validate_response`가 응답 `msg_cd`로 판별해 던진다. 주문 경로의 `except requests.RequestException`
    동작을 바꾸지 않도록 RequestException 하위가 아닌 일반 Exception 하위로 둔다.
    """
