"""KIS 호출 속도 제한기 — 앱키별로 프로세스 전체가 공유한다."""

from collections.abc import Callable
import threading
import time


class RateLimiter:
    """호출 사이 최소 간격(1/per_second)을 지키는 스레드 안전 제한기.

    버스트를 허용하지 않는다. KIS가 초 단위를 고정 창으로 세는지 슬라이딩 창으로 세는지 알 수 없어,
    균등 간격이면 어느 방식이든 한도를 넘지 않는다. 각 호출은 락 안에서 다음 빈 슬롯을 예약하고
    락 밖에서 기다리므로, 동시 호출은 도착 순서대로 간격을 두고 나간다.
    """

    def __init__(
        self,
        per_second: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = 1.0 / per_second
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_slot = 0.0

    def acquire(self) -> None:
        """다음 슬롯까지 대기."""
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._interval
        if slot > now:
            self._sleep(slot - now)
