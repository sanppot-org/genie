"""Pytest fixtures shared across all test modules."""

from collections.abc import Generator
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.candle_repositories import CandleDailyRepository, CandleMinute1Repository
from src.database.database import Database, make_request_session
from src.database.models import Base, Ticker
from src.database.ticker_repository import TickerRepository
from src.hantu.base_api import HantuBaseAPI


class _NoopRateLimiter:
    def __init__(self, per_second: float) -> None:
        pass

    def acquire(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _no_kis_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """KIS 공용 속도 제한기를 테스트에서 끈다(모의계좌 1건/초 대기로 느려짐). 제한기 자체는 test_rate_limiter.py가 검증."""
    monkeypatch.setattr(HantuBaseAPI, "_rate_limiters", {})
    monkeypatch.setattr("src.hantu.base_api.RateLimiter", _NoopRateLimiter)


@pytest.fixture
def db() -> Generator[Database, Any, None]:
    """테스트용 데이터베이스 (SQLite 인메모리)"""
    engine = create_engine("sqlite:///:memory:", echo=False)

    database = Database.__new__(Database)
    database.engine = engine
    database.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    database.RequestSession = make_request_session(database.SessionLocal)

    Base.metadata.create_all(bind=engine)

    yield database

    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def session(db: Database) -> Generator[Session, Any, None]:
    """테스트용 세션"""
    session = db.get_session()
    yield session
    session.close()


@pytest.fixture
def minute1_repo(session: Session) -> CandleMinute1Repository:
    """1분봉 캔들 Repository fixture"""
    return CandleMinute1Repository(session)


@pytest.fixture
def daily_repo(session: Session) -> CandleDailyRepository:
    """일봉 캔들 Repository fixture"""
    return CandleDailyRepository(session)


@pytest.fixture
def ticker_repo(session: Session) -> TickerRepository:
    """Ticker Repository fixture"""
    return TickerRepository(session)


@pytest.fixture
def sample_ticker(ticker_repo: TickerRepository) -> Ticker:
    """테스트용 Ticker 엔티티 생성 fixture"""
    ticker = Ticker(ticker="KRW-BTC", asset_type=AssetType.CRYPTO, data_source=DataSource.UPBIT.value)
    ticker_repo.save(ticker)
    return ticker
