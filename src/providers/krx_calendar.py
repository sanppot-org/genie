"""KRX 개장일 판정 — KIS 국내휴장일조회 사용.

KRX(pykrx) 응답이 비정상일 때 휴장일인지 장애인지 가리는 용도라 KRX와 다른 출처를 쓴다.
"""

from datetime import date

from src.hantu.domestic_api import HantuDomesticAPI


class KrxCalendar:
    """개장일 여부를 KST 날짜별로 캐시한다(KIS 권장: 1일 1회 호출). 조회 실패는 캐시하지 않고 예외로 올린다."""

    def __init__(self, hantu_api: HantuDomesticAPI) -> None:
        self._hantu_api = hantu_api
        self._cached: tuple[date, bool] | None = None

    def is_open(self, kst_date: date) -> bool:
        if self._cached is None or self._cached[0] != kst_date:
            self._cached = (kst_date, self._hantu_api.is_market_open(kst_date))
        return self._cached[1]
