"""주주환원 스크리너 KST 일 단위 메모리 캐시 — 같은 날 첫 요청만 계산하고 동시 요청은 Lock으로 대기시킨다."""

from collections.abc import Callable
from datetime import date, datetime
from threading import Lock
from zoneinfo import ZoneInfo

from src.service.dart_financial_collector import default_as_of_year
from src.service.shareholder_screener.models import ScreenResult
from src.service.shareholder_screener.service import ShareholderScreenerService

_KST = ZoneInfo("Asia/Seoul")


def _today_kst() -> date:
    return datetime.now(_KST).date()


class CachedShareholderScreener:
    def __init__(self, service_factory: Callable[[], ShareholderScreenerService], years: int, today: Callable[[], date] = _today_kst) -> None:
        self._service_factory = service_factory
        self._years = years
        self._today = today
        self._lock = Lock()
        self._cache: tuple[date, ScreenResult, datetime] | None = None

    def get(self) -> tuple[ScreenResult, datetime]:
        """(결과, 계산 시각). 계산 중 예외는 그대로 전파하고 캐시하지 않는다."""
        day = self._today()
        cached = self._cache
        if cached is not None and cached[0] == day:
            return cached[1], cached[2]
        with self._lock:
            cached = self._cache
            if cached is not None and cached[0] == day:
                return cached[1], cached[2]
            result = self._service_factory().screen(None, default_as_of_year(day), self._years)
            computed_at = datetime.now(_KST)
            self._cache = (day, result, computed_at)
            return result, computed_at
