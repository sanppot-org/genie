"""미국 주식 일봉 백필·EOD 동기화 서비스 (FDR 주 소스).

`UsStockDailyClient`로 종목별 일봉(원주가 OHLCV + Adj Close)을 받아
`stock_daily_candles`에 적재한다. 수정주가는 `factor = adj_close / close` 비례
역조정으로 adj_* 컬럼에 복원한다(원주가 불변 보존).

패턴(AdjustedCandleSyncService와 동형):
- `Database` 주입 + **종목당 독립 `session_scope` 커밋**, 외부 조회는 트랜잭션 밖.
- 종목 단위라 중단 후 재개 안전, 멱등 UPSERT.
- 한 종목 실패가 배치 전체를 막지 않음(failed 집계).

대상: tickers 중 `data_source=FDR & asset_type in (US_STOCK, US_ETF) & active=True`.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging
import time

from src.common.data_adapter import DataSource
from src.constants import KST, AssetType
from src.database.database import Database
from src.database.models import StockDailyCandle
from src.database.stock_daily_candle_repository import StockDailyCandleRepository
from src.database.ticker_repository import TickerRepository
from src.providers.us_stock_daily_client import UsDailyBar, UsStockDailyClient

logger = logging.getLogger(__name__)

# FDR/Stooq가 주는 가장 과거부터 요청 (실제 시작은 소스가 가진 데이터에 종속).
_BACKFILL_START = date(1990, 1, 1)

# 조회가 빈 종목의 마지막 일봉이 이만큼 지났으면 상장폐지·심볼 변경을 의심한다(연휴·일시 실패는 제외).
_STALE_AFTER = timedelta(days=7)


@dataclass
class UsDailyCandleSyncResult:
    """미국 일봉 동기화 결과 통계."""

    ticker_count: int = 0
    attempted: int = 0
    failed: int = 0
    tickers_upserted: int = 0
    rows_upserted: int = 0
    failed_tickers: list[str] = field(default_factory=list)
    empty_tickers: list[str] = field(default_factory=list)  # 예외 없이 데이터가 없던 종목 (client가 조회 오류를 삼킨 경우 포함)
    stale_tickers: dict[str, date | None] = field(default_factory=dict)  # empty 중 오래 끊긴 종목 → 마지막 일봉 날짜 (sync_recent만)


class UsStockDailyCandleService:
    """미국 주식 일봉을 종목별로 upsert (원주가 + 수정주가)."""

    def __init__(
        self,
        database: Database,
        client: UsStockDailyClient,
        throttle_sec: float = 0.5,
    ) -> None:
        self._database = database
        self._client = client
        self._throttle_sec = throttle_sec

    def backfill(
        self,
        symbols: list[str] | None = None,
        start: date = _BACKFILL_START,
        now: date | None = None,
    ) -> UsDailyCandleSyncResult:
        """전(또는 지정) 미국 종목 일봉을 start~오늘로 백필."""
        return self._run(symbols, start, now)

    def sync_recent(self, lookback_days: int = 5, now: date | None = None) -> UsDailyCandleSyncResult:
        """최근 lookback_days 구간만 증분 동기화 (EOD 스케줄용)."""
        today = now or datetime.now(KST).date()
        start = today - timedelta(days=lookback_days)
        result = self._run(None, start, today)
        result.stale_tickers = self._find_stale(result.empty_tickers, today)
        return result

    def _find_stale(self, symbols: list[str], today: date) -> dict[str, date | None]:
        """마지막 일봉이 `_STALE_AFTER` 이상 지났거나 일봉이 없는 종목 → 마지막 일봉 날짜."""
        if not symbols:
            return {}
        targets = self._load_targets(symbols)
        with self._database.session_scope() as session:
            summary = StockDailyCandleRepository(session).data_summary_all([ticker_id for ticker_id, _ in targets])
        last_dates = {symbol: summary[ticker_id][2] if ticker_id in summary else None for ticker_id, symbol in targets}
        return {symbol: last for symbol, last in last_dates.items() if last is None or today - last >= _STALE_AFTER}

    def _run(self, symbols: list[str] | None, start: date, now: date | None) -> UsDailyCandleSyncResult:
        to_date = now or datetime.now(KST).date()
        targets = self._load_targets(symbols)
        result = UsDailyCandleSyncResult(ticker_count=len(targets))
        for ticker_id, symbol in targets:
            result.attempted += 1
            try:
                upserted = self._process_ticker(ticker_id, symbol, start, to_date)
            except Exception:
                logger.exception("미국 일봉 백필 실패 symbol=%s", symbol)
                result.failed += 1
                result.failed_tickers.append(symbol)
                continue
            if upserted > 0:
                result.tickers_upserted += 1
                result.rows_upserted += upserted
            else:
                result.empty_tickers.append(symbol)
            if self._throttle_sec > 0:
                time.sleep(self._throttle_sec)
        logger.info(
            "미국 일봉 동기화 완료 targets=%d attempted=%d failed=%d empty=%d tickers_upserted=%d rows_upserted=%d",
            result.ticker_count, result.attempted, result.failed, len(result.empty_tickers),
            result.tickers_upserted, result.rows_upserted,
        )
        return result

    def _process_ticker(self, ticker_id: int, symbol: str, start: date, to_date: date) -> int:
        """외부 조회(트랜잭션 밖) → 원주가 bulk_upsert + 수정주가 복원 → 커밋. 반환: upsert row 수."""
        bars = self._client.fetch(symbol, start, to_date)
        if not bars:
            return 0
        # 중복 날짜 dedup (last-wins, bulk_upsert 동작과 일치)
        bars_by_date = {b.date: b for b in bars}
        entities = [
            StockDailyCandle(
                ticker_id=ticker_id, date=b.date,
                open=b.open, high=b.high, low=b.low, close=b.close,
                volume=b.volume, trade_value=None,
            )
            for b in bars_by_date.values()
        ]
        adjusted_by_date = {d: self._adjusted(b) for d, b in bars_by_date.items()}
        # 조회 구간만 로드: adj_* 갱신 대상은 adjusted_by_date(=이번에 받은 봉) 뿐이라
        # 종목 전체 이력을 ORM으로 적재하면 순수 낭비다. EOD 동기화(5거래일)에서
        # 종목당 수천~1만 행을 매일 읽던 부하를 제거한다.
        with self._database.session_scope() as session:
            repo = StockDailyCandleRepository(session)
            repo.bulk_upsert(entities)
            rows = repo.find_by_ticker(ticker_id, from_date=min(bars_by_date), to_date=max(bars_by_date))
            repo.update_adjusted_from_rows(rows, adjusted_by_date)
        return len(bars_by_date)

    @staticmethod
    def _adjusted(bar: UsDailyBar) -> tuple[float, float, float, float, int | None]:
        """factor = adj_close/close 비례 역조정으로 (adj_open, adj_high, adj_low, adj_close, adj_volume).

        adj_volume은 배당/분할 팩터로 거래량을 보정하는 것이 부정확하므로 NULL(None) 반환.
        """
        factor = bar.adj_close / bar.close if bar.close else 1.0
        return (bar.open * factor, bar.high * factor, bar.low * factor, bar.adj_close, None)

    def _load_targets(self, symbols: list[str] | None) -> list[tuple[int, str]]:
        """대상 (ticker_id, symbol) 목록 (US_STOCK/US_ETF, FDR, active=True)."""
        wanted = {s.upper() for s in symbols} if symbols is not None else None
        with self._database.session_scope() as session:
            tickers = TickerRepository(session).find_by_data_source(DataSource.FDR)
            return [
                (t.id, t.ticker)
                for t in tickers
                if t.asset_type in (AssetType.US_STOCK, AssetType.US_ETF) and t.active and t.id is not None
                and (wanted is None or t.ticker.upper() in wanted)
            ]
