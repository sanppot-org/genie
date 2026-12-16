"""KIS 공용 속도 제한기 테스트 — 가짜 시계로 간격과 공유 범위를 검증."""
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from src.config import HantuConfig
from src.hantu.domestic_api import HantuDomesticAPI
from src.hantu.model.domestic.account_type import AccountType
from src.hantu.overseas_api import HantuOverseasAPI
from src.hantu.rate_limiter import RateLimiter


def test_concurrent_calls_are_spaced_by_interval() -> None:
    """같은 시각에 8개 스레드가 몰려도 0.1초(10건/초) 간격 슬롯으로 순서대로 나가고, 한가해지면 바로 통과한다."""
    now = [100.0]
    waits: list[float] = []
    lock = threading.Lock()

    def record(seconds: float) -> None:
        with lock:
            waits.append(seconds)

    limiter = RateLimiter(10, clock=lambda: now[0], sleep=record)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: limiter.acquire(), range(8)))

    assert sorted(waits) == pytest.approx([0.1 * i for i in range(1, 8)])  # 첫 호출은 대기 없음

    now[0] = 200.0  # 예약된 슬롯이 모두 지난 뒤
    limiter.acquire()
    assert len(waits) == 7


def test_limiter_shared_per_app_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """국내/해외 인스턴스는 같은 앱키라 제한기 하나를 공유하고, 앱키가 다른 모의계좌는 따로 쓴다."""
    monkeypatch.setattr("src.hantu.base_api.RateLimiter", RateLimiter)  # conftest의 no-op 대체를 되돌림
    monkeypatch.setenv("APP_KEY", "real-key")  # 실행 환경과 무관하게 실전/모의 앱키를 다르게 고정
    monkeypatch.setenv("V_APP_KEY", "virtual-key")
    config = HantuConfig()

    domestic, overseas = HantuDomesticAPI(config), HantuOverseasAPI(config)
    virtual = HantuDomesticAPI(config, AccountType.VIRTUAL)

    assert isinstance(domestic._rate_limiter, RateLimiter)
    assert domestic._rate_limiter is overseas._rate_limiter
    assert virtual._rate_limiter is not domestic._rate_limiter
