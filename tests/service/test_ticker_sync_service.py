"""TickerSyncService 통합 테스트 — 인메모리 SQLite + pykrx/KIS mock."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.models import Base, Ticker
from src.database.ticker_repository import TickerRepository
from src.providers.kis_company_client import KisCompanyClient, KisIndustryInfo
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, PykrxTickerClient, PykrxTickerInfo
from src.service.ticker_sync_service import MassDeactivationError, SyncResult, TickerSyncService


@pytest.fixture
def test_session() -> Generator[Session, None, None]:
    """인메모리 SQLite 세션."""
    engine = create_engine(
        "sqlite:///:memory:",
        echo=False,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    testing_session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = testing_session_local()

    yield session

    session.close()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def noop_kis_client() -> MagicMock:
    """기본 KIS mock — 모든 종목에 대해 None 반환 (메타데이터 미보강)."""
    client = MagicMock(spec=KisCompanyClient)
    client.fetch_industry_info.return_value = None
    return client


def _make_kis_info(
    industry_code: str = "C26",
    industry_name: str = "제조업",
    sector_large_code: str = "001",
    sector_large_name: str = "전기·전자",
    sector_mid_code: str = "010",
    sector_mid_name: str = "반도체",
    sector_small_code: str = "100",
    sector_small_name: str = "반도체",
) -> KisIndustryInfo:
    """완전한 KisIndustryInfo 헬퍼."""
    return KisIndustryInfo(
        industry_code=industry_code,
        industry_name=industry_name,
        sector_large_code=sector_large_code,
        sector_large_name=sector_large_name,
        sector_mid_code=sector_mid_code,
        sector_mid_name=sector_mid_name,
        sector_small_code=sector_small_code,
        sector_small_name=sector_small_name,
    )


def _seed_pykrx_ticker(
    session: Session,
    ticker: str,
    name: str,
    *,
    active: bool,
    asset_type: AssetType = AssetType.KR_STOCK,
) -> None:
    """PYKRX 데이터소스 Ticker를 시드한다."""
    session.add(
        Ticker(
            ticker=ticker,
            name=name,
            asset_type=asset_type,
            data_source=DataSource.PYKRX.value,
            active=active,
        )
    )


def test_sync_handles_all_four_branches(test_session: Session, noop_kis_client: MagicMock) -> None:
    """신규/사라짐/이름변경/재상장 + 변동없음을 한 트랜잭션에서 처리한다."""
    _seed_pykrx_ticker(test_session, "AAA", "에이", active=True)         # 변동 없음
    _seed_pykrx_ticker(test_session, "BBB", "비", active=True)           # 사라짐 → active=False
    _seed_pykrx_ticker(test_session, "CCC", "씨_옛이름", active=True)    # 이름 변경
    _seed_pykrx_ticker(test_session, "DDD", "디", active=False)          # 재상장 → active=True
    _seed_pykrx_ticker(test_session, "FFF", "에프", active=False)        # 이미 비활성 + 여전히 사라짐
    test_session.commit()

    pykrx_results = [
        PykrxTickerInfo(ticker="AAA", name="에이", asset_type=AssetType.KR_STOCK),
        PykrxTickerInfo(ticker="CCC", name="씨_새이름", asset_type=AssetType.KR_STOCK),
        PykrxTickerInfo(ticker="DDD", name="디", asset_type=AssetType.KR_STOCK),
        PykrxTickerInfo(ticker="EEE", name="이", asset_type=AssetType.KR_ETF),  # 신규
    ]

    repo = TickerRepository(test_session)
    service = TickerSyncService(PykrxTickerClient(), repo, noop_kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        result = service.sync_pykrx()

    assert result == SyncResult(inserted=1, deactivated=1, renamed=1, reactivated=1, unchanged=2)

    by_ticker = {t.ticker: t for t in test_session.query(Ticker).all()}
    assert by_ticker["AAA"].active is True
    assert by_ticker["AAA"].name == "에이"
    assert by_ticker["BBB"].active is False
    assert by_ticker["CCC"].name == "씨_새이름"
    assert by_ticker["CCC"].active is True
    assert by_ticker["DDD"].active is True
    assert "EEE" in by_ticker
    assert by_ticker["EEE"].name == "이"
    assert by_ticker["EEE"].asset_type == AssetType.KR_ETF
    assert by_ticker["EEE"].data_source == DataSource.PYKRX.value
    assert by_ticker["FFF"].active is False


def test_sync_이름을_못_얻으면_기존_이름을_지키고_신규는_종목코드로_저장한다(
    test_session: Session, noop_kis_client: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    _seed_pykrx_ticker(test_session, "AAA", "에이", active=True)
    _seed_pykrx_ticker(test_session, "BBB", "Empty DataFrame\nColumns: []\nIndex: []", active=True)
    test_session.commit()
    pykrx_results = [
        PykrxTickerInfo(ticker="AAA", name="", asset_type=AssetType.KR_STOCK),
        PykrxTickerInfo(ticker="BBB", name="비", asset_type=AssetType.KR_STOCK),  # 잘못 저장된 이름은 정상 이름으로 교정
        PykrxTickerInfo(ticker="CCC", name="", asset_type=AssetType.KR_STOCK),
    ]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), noop_kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        result = service.sync_pykrx()

    assert result == SyncResult(inserted=1, deactivated=0, renamed=1, reactivated=0, unchanged=1)
    assert {t.ticker: t.name for t in test_session.query(Ticker).all()} == {"AAA": "에이", "BBB": "비", "CCC": "CCC"}
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1 and "AAA, CCC" in warned[0]


def test_sync_목록이_비정상적으로_짧으면_아무것도_바꾸지_않고_실패한다(test_session: Session, noop_kis_client: MagicMock) -> None:
    """ETF 응답만 잘려 와도(주식은 정상) 기존 ETF를 대량 비활성화하지 않는다. 소량 상폐는 그대로 반영한다."""
    stocks = [f"S{i:03}" for i in range(300)]
    etfs = [f"E{i:03}" for i in range(100)]
    for code in stocks:
        _seed_pykrx_ticker(test_session, code, code, active=True)
    for code in etfs:
        _seed_pykrx_ticker(test_session, code, code, active=True, asset_type=AssetType.KR_ETF)
    test_session.commit()
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), noop_kis_client)

    def listing(etf_count: int) -> list[PykrxTickerInfo]:
        return [PykrxTickerInfo(c, c, AssetType.KR_STOCK) for c in [*stocks, "NEW"]] + [PykrxTickerInfo(c, c, AssetType.KR_ETF) for c in etfs[:etf_count]]

    with patch.object(PykrxTickerClient, "fetch_all", return_value=listing(79)), pytest.raises(MassDeactivationError, match="KR_ETF"):
        service.sync_pykrx()
    assert test_session.query(Ticker).filter(Ticker.active.is_(True)).count() == 400
    assert not test_session.new and not test_session.dirty

    with patch.object(PykrxTickerClient, "fetch_all", return_value=listing(80)):
        assert service.sync_pykrx().deactivated == 20


def test_sync_inserts_all_when_db_empty(test_session: Session, noop_kis_client: MagicMock) -> None:
    """DB가 비어 있으면 pykrx 결과를 모두 신규 INSERT한다."""
    pykrx_results = [
        PykrxTickerInfo(ticker="AAA", name="에이", asset_type=AssetType.KR_STOCK),
        PykrxTickerInfo(ticker="BBB", name="비", asset_type=AssetType.KR_ETF),
    ]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), noop_kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        result = service.sync_pykrx()

    assert result == SyncResult(inserted=2, deactivated=0, renamed=0, reactivated=0, unchanged=0)
    assert test_session.query(Ticker).count() == 2


def test_sync_propagates_empty_pykrx_error_without_mutating_db(
    test_session: Session, noop_kis_client: MagicMock
) -> None:
    """pykrx 빈 응답 시 client가 raise하는 EmptyPykrxResponseError는 service가 그대로 전파.
    DB의 기존 ticker는 deactivate되지 않는다 (mass deactivate 방지)."""
    _seed_pykrx_ticker(test_session, "AAA", "에이", active=True)
    _seed_pykrx_ticker(test_session, "BBB", "비", active=True)
    test_session.commit()

    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), noop_kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", side_effect=EmptyPykrxResponseError("boom")):
        with pytest.raises(EmptyPykrxResponseError):
            service.sync_pykrx()

    by_ticker = {t.ticker: t for t in test_session.query(Ticker).all()}
    assert by_ticker["AAA"].active is True
    assert by_ticker["BBB"].active is True


def test_sync_handles_rename_and_reactivate_on_same_row(
    test_session: Session, noop_kis_client: MagicMock
) -> None:
    """이름 변경과 재상장이 같은 row에서 동시 발생 — renamed/reactivated 모두 +1."""
    _seed_pykrx_ticker(test_session, "AAA", "옛이름", active=False)
    test_session.commit()

    pykrx_results = [
        PykrxTickerInfo(ticker="AAA", name="새이름", asset_type=AssetType.KR_STOCK),
    ]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), noop_kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        result = service.sync_pykrx()

    assert result == SyncResult(inserted=0, deactivated=0, renamed=1, reactivated=1, unchanged=0)
    row = test_session.query(Ticker).filter_by(ticker="AAA").one()
    assert row.name == "새이름"
    assert row.active is True


def test_sync_enriches_inserted_tickers_with_kis_sector(test_session: Session) -> None:
    """신규 INSERT 시 KIS에서 8개 필드를 모두 채운다."""
    kis_client = MagicMock(spec=KisCompanyClient)
    kis_client.fetch_industry_info.return_value = _make_kis_info()

    pykrx_results = [PykrxTickerInfo(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK)]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        service.sync_pykrx()

    row = test_session.query(Ticker).filter_by(ticker="005930").one()
    assert row.industry_code == "C26"
    assert row.industry_name == "제조업"
    assert row.sector_large_code == "001"
    assert row.sector_large_name == "전기·전자"
    assert row.sector_mid_code == "010"
    assert row.sector_mid_name == "반도체"
    assert row.sector_small_code == "100"
    assert row.sector_small_name == "반도체"


def test_sync_backfills_sector_for_existing_rows_with_null(test_session: Session) -> None:
    """sector_large_code가 NULL인 기존 row는 다음 sync에서 자동 백필된다.

    industry_code만 채워진 (DART 시절) row도 sector 컬럼은 NULL → 재호출 대상.
    """
    test_session.add(
        Ticker(
            ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK,
            data_source=DataSource.PYKRX.value, active=True, industry_code="26410",  # 옛 KSIC
        )
    )
    _seed_pykrx_ticker(test_session, "000660", "SK하이닉스", active=True)
    test_session.commit()

    kis_client = MagicMock(spec=KisCompanyClient)
    kis_client.fetch_industry_info.side_effect = lambda code: _make_kis_info(
        industry_code={"005930": "C26", "000660": "C26"}[code],
        sector_small_name={"005930": "반도체", "000660": "반도체"}[code],
    )

    pykrx_results = [
        PykrxTickerInfo(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK),
        PykrxTickerInfo(ticker="000660", name="SK하이닉스", asset_type=AssetType.KR_STOCK),
    ]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        result = service.sync_pykrx()

    assert result.unchanged == 2
    by_ticker = {t.ticker: t for t in test_session.query(Ticker).all()}
    assert by_ticker["005930"].sector_large_code == "001"
    assert by_ticker["005930"].industry_code == "C26"  # 옛 26410 → 새 C26으로 덮어쓰기
    assert by_ticker["000660"].sector_large_code == "001"
    assert kis_client.fetch_industry_info.call_count == 2


def test_sync_does_not_recall_kis_for_rows_with_sector_already_set(test_session: Session) -> None:
    """sector_large_code가 이미 있는 row는 KIS 재호출 없음 (idempotent)."""
    test_session.add(
        Ticker(
            ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK,
            data_source=DataSource.PYKRX.value, active=True,
            industry_code="C26", sector_large_code="001",
        )
    )
    test_session.commit()

    kis_client = MagicMock(spec=KisCompanyClient)
    pykrx_results = [PykrxTickerInfo(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK)]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        service.sync_pykrx()

    kis_client.fetch_industry_info.assert_not_called()


def test_sync_does_not_call_kis_for_etf_tickers(test_session: Session) -> None:
    """ETF는 KIS 업종/섹터가 비어 와 의미가 없으므로 INSERT/백필 어느 분기에서도 호출되지 않는다."""
    _seed_pykrx_ticker(test_session, "069500", "KODEX 200", active=True, asset_type=AssetType.KR_ETF)
    test_session.commit()

    kis_client = MagicMock(spec=KisCompanyClient)

    pykrx_results = [
        PykrxTickerInfo(ticker="069500", name="KODEX 200", asset_type=AssetType.KR_ETF),
        PykrxTickerInfo(ticker="232080", name="TIGER 코스닥150", asset_type=AssetType.KR_ETF),  # 신규
    ]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        service.sync_pykrx()

    kis_client.fetch_industry_info.assert_not_called()
    by_ticker = {t.ticker: t for t in test_session.query(Ticker).all()}
    assert by_ticker["069500"].sector_large_code is None
    assert by_ticker["232080"].sector_large_code is None


def test_sync_inserts_with_null_fields_when_kis_fails(test_session: Session) -> None:
    """KIS 호출이 예외를 던지거나 None을 반환해도 sync는 진행되며 sector 컬럼은 None."""
    kis_client = MagicMock(spec=KisCompanyClient)
    kis_client.fetch_industry_info.side_effect = RuntimeError("KIS 장애")

    pykrx_results = [PykrxTickerInfo(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK)]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        result = service.sync_pykrx()

    assert result.inserted == 1
    row = test_session.query(Ticker).filter_by(ticker="005930").one()
    assert row.industry_code is None
    assert row.sector_large_code is None


def test_sync_records_kis_check_and_skips_recall_until_recheck_interval(test_session: Session) -> None:
    """KIS가 sector를 비워 줘도 조회 시각을 기록해, 재확인 주기 전에는 재호출하지 않는다."""
    _seed_pykrx_ticker(test_session, "413630", "빈섹터", active=True)
    test_session.commit()

    kis_client = MagicMock(spec=KisCompanyClient)
    kis_client.fetch_industry_info.return_value = None  # 응답은 왔으나 섹터 없음
    pykrx_results = [PykrxTickerInfo(ticker="413630", name="빈섹터", asset_type=AssetType.KR_STOCK)]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client)
    day1 = datetime(2026, 12, 11, 7, 42, tzinfo=UTC)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        service.sync_pykrx(now=day1)
        test_session.commit()  # 커밋 후 DB에서 다시 읽은 값으로 판단
        service.sync_pykrx(now=day1 + timedelta(days=1))
        assert kis_client.fetch_industry_info.call_count == 1

        service.sync_pykrx(now=day1 + timedelta(days=30))
        assert kis_client.fetch_industry_info.call_count == 2


def test_sync_limits_kis_calls_per_run_prioritizing_new_then_unchecked_then_oldest(test_session: Session) -> None:
    """실행당 KIS 호출 상한 — 신규 → 미조회 → 오래 전 조회 순. 실패(예외)는 조회 시각을 남기지 않는다."""
    now = datetime(2026, 12, 12, 7, 42, tzinfo=UTC)
    for code, checked_days_ago in (("OLD", 60), ("OLDER", 90), ("NEVER", None)):
        test_session.add(Ticker(
            ticker=code, name=code, asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value, active=True,
            kis_checked_at=None if checked_days_ago is None else now - timedelta(days=checked_days_ago),
        ))
    test_session.commit()

    def fetch(code: str) -> None:
        if code == "NEVER":
            raise RuntimeError("EGW00201")  # 재시도 소진

    kis_client = MagicMock(spec=KisCompanyClient)
    kis_client.fetch_industry_info.side_effect = fetch
    pykrx_results = [PykrxTickerInfo(ticker=code, name=code, asset_type=AssetType.KR_STOCK) for code in ("OLD", "OLDER", "NEVER", "NEW")]
    service = TickerSyncService(PykrxTickerClient(), TickerRepository(test_session), kis_client, max_kis_calls=3)

    with patch.object(PykrxTickerClient, "fetch_all", return_value=pykrx_results):
        service.sync_pykrx(now=now)

    assert [c.args[0] for c in kis_client.fetch_industry_info.call_args_list] == ["NEW", "NEVER", "OLDER"]  # OLD는 상한 초과
    by_ticker = {t.ticker: t for t in test_session.query(Ticker).all()}
    assert by_ticker["NEVER"].kis_checked_at is None  # 예외 → 다음 실행에서 재시도
    assert by_ticker["NEW"].kis_checked_at == now
