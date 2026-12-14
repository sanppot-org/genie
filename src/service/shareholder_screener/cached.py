"""주주환원 스크리너 KST 일 단위 메모리 캐시 — 같은 날 첫 요청만 계산하고 동시 요청은 Lock으로 대기시킨다."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from threading import Lock
from zoneinfo import ZoneInfo

from src.service.dart_financial_collector import default_as_of_year
from src.service.shareholder_screener.models import ScreenResult
from src.service.shareholder_screener.service import ShareholderScreenerService

_KST = ZoneInfo("Asia/Seoul")
_DEGRADED_TTL = timedelta(minutes=10)  # 시세 스냅샷 실패(snapshot_date None) 결과는 짧게만 캐시


def _today_kst() -> date:
    return datetime.now(_KST).date()


def _now_kst() -> datetime:
    return datetime.now(_KST)


class CachedShareholderScreener:
    def __init__(self, service_factory: Callable[[], ShareholderScreenerService], years: int, today: Callable[[], date] = _today_kst,
                 now: Callable[[], datetime] = _now_kst) -> None:
        self._service_factory = service_factory
        self._years = years
        self._today = today
        self._now = now
        self._lock = Lock()
        self._cache: tuple[date, ScreenResult, datetime] | None = None

    def get(self) -> tuple[ScreenResult, datetime]:
        """(결과, 계산 시각). 계산 중 예외는 그대로 전파하고 캐시하지 않는다."""
        day = self._today()
        if (hit := self._fresh(day)) is not None:
            return hit
        with self._lock:
            if (hit := self._fresh(day)) is not None:
                return hit
            result = self._service_factory().screen(None, default_as_of_year(day), self._years)
            computed_at = self._now()
            self._cache = (day, result, computed_at)
            return result, computed_at

    def _fresh(self, day: date) -> tuple[ScreenResult, datetime] | None:
        cached = self._cache
        if cached is None or cached[0] != day:
            return None
        if cached[1].snapshot_date is None and self._now() - cached[2] >= _DEGRADED_TTL:
            return None
        return cached[1], cached[2]
