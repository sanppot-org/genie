"""백필 스크립트가 쓰기를 실제로 커밋하는지 — 스크립트 `main()`을 그대로 실행해 검증.

리포지토리는 커밋을 진입점 경계(`@db_scoped`/HTTP 미들웨어)에 맡긴다. 스크립트가 경계 밖에서
서비스를 만들면 레거시 세션으로 실행만 되고 종료 시 롤백되는데, 로그는 `OK upserted=N`으로
찍혀 무음 실패가 된다 (2026-12-11 prod 백필에서 실제 발생).
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import container
from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.database import Database, make_request_session
from src.database.models import Base, DartRawReport, StockAnnualFinancial, StockDailyCandle, StockFinancialRatio, StockFundamental, Ticker
from src.providers.dart_financial_client import ENDPOINT_DIVIDENDS, ENDPOINT_FINANCIALS, ENDPOINT_SHARES, DartResponse
from src.providers.pykrx_daily_candle_client import PykrxDailyCandleSnapshot
from src.providers.pykrx_fundamental_client import PykrxFundamentalSnapshot
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, MarketCapRow

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"


def _load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"backfill_script_{name}", _SCRIPTS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def file_db(tmp_path: Path) -> Iterator[Database]:
    """세션마다 별도 커넥션을 쓰는 파일 SQLite — 미커밋 쓰기가 다른 세션에 보이지 않아야 검증이 성립한다."""
    engine = create_engine(f"sqlite:///{tmp_path / 'backfill.db'}")
    db = Database.__new__(Database)
    db.engine = engine
    db.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db.RequestSession = make_request_session(db.SessionLocal)
    Base.metadata.create_all(bind=engine)
    with db.SessionLocal() as s:
        s.add(Ticker(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value))
        s.commit()

    container.database.override(db)
    yield db
    container.database.reset_override()
    engine.dispose()


@pytest.mark.parametrize(
    ("script", "client_provider", "snapshot", "model"),
    [
        (
            "backfill_daily_candles",
            "pykrx_daily_candle_client",
            PykrxDailyCandleSnapshot(ticker="005930", open=100, high=110, low=90, close=105, volume=1000, trade_value=105000),
            StockDailyCandle,
        ),
        (
            "backfill_fundamentals",
            "pykrx_fundamental_client",
            PykrxFundamentalSnapshot(ticker="005930", bps=50000, per=10.0, pbr=1.2, eps=6000, div=2.0, dps=1500),
            StockFundamental,
        ),
    ],
    ids=["daily_candles", "fundamentals"],
)
def test_백필_스크립트는_일자별로_커밋한다(
    file_db: Database, monkeypatch: pytest.MonkeyPatch, script: str, client_provider: str, snapshot: object, model: type,
) -> None:
    client = MagicMock()
    client.fetch_by_date.return_value = [snapshot]
    getattr(container, client_provider).override(client)
    module = _load_script(script)
    monkeypatch.setattr(module, "ApplicationContainer", lambda: container)
    monkeypatch.setattr(sys, "argv", [script, "--start", "20261120", "--end", "20261123"])  # 금·(주말 skip)·월
    try:
        module.main()
    finally:
        getattr(container, client_provider).reset_override()

    with file_db.SessionLocal() as verify:
        assert verify.query(model).count() == 2, "스크립트 쓰기가 커밋되지 않음"


_DART_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "dart"


def _samsung_fetch(endpoint: str, corp_code: str, year: int, fs_div: str | None = None, reprt_code: str = "11011") -> DartResponse:
    name = {ENDPOINT_FINANCIALS: "fnltt_cfs", ENDPOINT_DIVIDENDS: "alot", ENDPOINT_SHARES: "stock"}[endpoint]
    return DartResponse("000", "", json.loads((_DART_FIXTURES / f"005930_2024_{name}.json").read_text()))


def test_DART_재무_수집_스크립트는_원본과_정규화_결과를_커밋한다(
    file_db: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    dart = MagicMock()
    dart.corp_code_of.return_value = "00126380"
    dart.fetch.side_effect = _samsung_fetch
    container.dart_financial_client.override(dart)
    module = _load_script("collect_dart_financials")
    monkeypatch.setattr(module, "ApplicationContainer", lambda: container)
    monkeypatch.setattr(sys, "argv", ["collect_dart_financials", "--tickers", "005930", "--years", "10", "--as-of-year", "2025"])
    try:
        with pytest.raises(SystemExit) as exit_info:
            module.main()
    finally:
        container.dart_financial_client.reset_override()

    assert exit_info.value.code in (0, None)
    summary = [line for line in capsys.readouterr().out.splitlines() if line.startswith(("CollectResult", "NormalizeResult"))]
    assert len(summary) == 2 and "saved=33" in summary[0] and "years_written=11" in summary[1]
    with file_db.SessionLocal() as verify:
        assert verify.query(DartRawReport).count() == 33  # 2015..2025 11개 연도 x 3 엔드포인트
        assert verify.query(StockAnnualFinancial).count() == 11


def test_시가총액_순서_조회가_실패하면_종목코드순으로_폴백한다(file_db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_script("collect_dart_financials")
    ticker_client = MagicMock()
    ticker_client.fetch_market_cap.side_effect = EmptyPykrxResponseError("empty")
    assert module._order_by_market_cap(["005930", "000660"], ticker_client, date(2026, 12, 12)) == ["000660", "005930"]
    assert ticker_client.fetch_market_cap.call_count == 8  # 오늘 + 7일 전까지

    ticker_client = MagicMock()
    ticker_client.fetch_market_cap.side_effect = [
        EmptyPykrxResponseError("holiday"),
        [MarketCapRow("000660", 1.0, 100.0, 1), MarketCapRow("005930", 1.0, 300.0, 1)],
    ]
    assert module._order_by_market_cap(["000660", "005930", "999999"], ticker_client, date(2026, 12, 12)) == ["005930", "000660", "999999"]


def test_시가총액_조회에서_예상치_못한_예외가_나도_종목코드순으로_폴백한다(caplog: pytest.LogCaptureFixture) -> None:
    module = _load_script("collect_dart_financials")
    ticker_client = MagicMock()
    ticker_client.fetch_market_cap.side_effect = KeyError("종가")
    assert module._order_by_market_cap(["005930", "000660"], ticker_client, date(2026, 12, 12)) == ["000660", "005930"]
    assert "KeyError" in caplog.text


def test_재무비율_스크립트는_dry_run이면_쓰지_않고_적용하면_커밋한다(file_db: Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    payload = json.loads((_DART_FIXTURES / "005930_2024_fnltt_cfs.json").read_text())
    with file_db.SessionLocal() as s:
        ticker_id = s.query(Ticker).one().id
        for year in (2023, 2024):
            s.add(DartRawReport(
                corp_code="00126380", endpoint=ENDPOINT_FINANCIALS, bsns_year=year, reprt_code="11011", fs_div="CFS",
                stock_code="005930", status="000", payload=payload, fetched_at=datetime.now(UTC),
            ))
        s.add(StockFinancialRatio(ticker_id=ticker_id, stac_yymm="202312", roe=0, debt_ratio=0, eps=0, bps=0))
        s.commit()

    def run(script: str, *argv: str) -> dict[str, float | None]:
        module = _load_script(script)
        monkeypatch.setattr(module, "ApplicationContainer", lambda: container)
        monkeypatch.setattr(sys, "argv", [script, *argv])
        try:
            module.main()
        except SystemExit as e:
            assert e.code in (0, None)
        with file_db.SessionLocal() as verify:
            return {r.stac_yymm: r.roe for r in verify.query(StockFinancialRatio)}

    backup = tmp_path / "zero.jsonl"
    assert run("backfill_financial_ratios", "--tickers", "005930", "--dry-run") == {"202312": 0.0}
    assert run("backfill_financial_ratios", "--tickers", "005930") == {"202312": 0.0, "202412": 9.03}  # KIS 공표값과 같음
    assert run("replace_zero_financial_ratios")["202312"] == 0.0
    assert run("replace_zero_financial_ratios", "--apply", "--backup", str(backup))["202312"] == 9.03
    assert run("replace_zero_financial_ratios", "--restore", str(backup), "--apply")["202312"] == 0.0
