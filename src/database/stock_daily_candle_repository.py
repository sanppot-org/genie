"""StockDailyCandle Repository."""

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
import logging
from typing import NamedTuple

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from src.database.base_repository import BaseRepository
from src.database.models import StockDailyCandle

logger = logging.getLogger(__name__)

# 분할/병합 감지: 직전 거래일 대비 raw 종가 비율 밴드. KR 일일 가격제한 ±30%라
# 0.6배 미만 급락(분할·권리락·감자)·1.7배 초과 급등(병합)은 코퍼레이트 액션 신호.
_SPLIT_RATIO_LOW = 0.6
_SPLIT_RATIO_HIGH = 1.7

_TICKER_CHUNK = 500


class ClosePoint(NamedTuple):
    date: date
    close: float | None
    adj_close: float | None


class StockDailyCandleRepository(BaseRepository[StockDailyCandle, int]):
    """KR 주식 일자별 OHLCV 리포지토리.

    대량 적재는 `bulk_upsert()` 사용 — Postgres ON CONFLICT 한 쿼리.
    `save()`는 BaseRepository 기본 구현 그대로 사용.
    """

    def _get_model_class(self) -> type[StockDailyCandle]:
        return StockDailyCandle

    def _get_unique_constraint_fields(self) -> tuple[str, ...]:
        return ("date", "ticker_id")

    def find_by_ticker(
            self,
            ticker_id: int,
            from_date: date | None = None,
            to_date: date | None = None,
    ) -> list[StockDailyCandle]:
        """종목 ID로 일자 범위 조회 (date 오름차순)."""
        query = self.session.query(StockDailyCandle).filter(StockDailyCandle.ticker_id == ticker_id)
        if from_date is not None:
            query = query.filter(StockDailyCandle.date >= from_date)
        if to_date is not None:
            query = query.filter(StockDailyCandle.date <= to_date)
        return query.order_by(StockDailyCandle.date.asc()).all()

    def find_by_tickers(
            self,
            ticker_ids: list[int],
            from_date: date | None = None,
            to_date: date | None = None,
    ) -> dict[int, list[StockDailyCandle]]:
        """여러 종목 ID를 한 번의 IN 쿼리로 조회 → {ticker_id: [row...]} (각 date 오름차순).

        N+1 회피용(상관분석 등 멀티 티커 로드). data_summary_all의 IN 패턴과 동일.
        데이터가 없는 ticker_id는 결과 dict에 키로 등장하지 않는다(호출부에서 dropped 처리).
        """
        if not ticker_ids:
            return {}
        query = self.session.query(StockDailyCandle).filter(StockDailyCandle.ticker_id.in_(ticker_ids))
        if from_date is not None:
            query = query.filter(StockDailyCandle.date >= from_date)
        if to_date is not None:
            query = query.filter(StockDailyCandle.date <= to_date)
        rows = query.order_by(StockDailyCandle.ticker_id.asc(), StockDailyCandle.date.asc()).all()

        result: dict[int, list[StockDailyCandle]] = {}
        for row in rows:
            result.setdefault(row.ticker_id, []).append(row)
        return result

    def find_last_on_or_before(self, pairs: Iterable[tuple[int, date]], lookback_days: int = 10) -> dict[tuple[int, date], ClosePoint]:
        """(ticker_id, target_date)별 target_date 이전(당일 포함) 마지막 거래일의 (date, close, adj_close).

        ORM 엔티티 없이 컬럼만 SELECT. 티커를 `_TICKER_CHUNK`개씩 묶어 청크당 1쿼리, 청크 안에서는 target_date별로
        `(ticker_id IN (그 날짜가 필요한 티커) AND date BETWEEN d-lookback AND d)`를 OR로 묶어 티커가 자기 창만 스캔한다.
        lookback 안에 행이 없는 쌍은 결과에서 빠진다(호출부에서 결측 처리).
        """
        dates_by_ticker: dict[int, set[date]] = {}
        for tid, d in pairs:
            dates_by_ticker.setdefault(tid, set()).add(d)
        ids = sorted(dates_by_ticker)

        result: dict[tuple[int, date], ClosePoint] = {}
        for start in range(0, len(ids), _TICKER_CHUNK):
            chunk = ids[start:start + _TICKER_CHUNK]
            tickers_by_date: dict[date, list[int]] = {}
            for tid in chunk:
                for d in dates_by_ticker[tid]:
                    tickers_by_date.setdefault(d, []).append(tid)
            window = or_(*(
                and_(StockDailyCandle.ticker_id.in_(tids), StockDailyCandle.date >= d - timedelta(days=lookback_days), StockDailyCandle.date <= d)
                for d, tids in tickers_by_date.items()
            ))
            rows = self.session.execute(
                select(StockDailyCandle.ticker_id, StockDailyCandle.date, StockDailyCandle.close, StockDailyCandle.adj_close)
                .where(window)
                .order_by(StockDailyCandle.ticker_id.asc(), StockDailyCandle.date.asc())
            ).all()
            by_ticker: dict[int, list[ClosePoint]] = {}
            for tid, row_date, close, adj_close in rows:
                by_ticker.setdefault(tid, []).append(ClosePoint(row_date, close, adj_close))
            for tid, points in by_ticker.items():
                row_dates = [p.date for p in points]
                for d in dates_by_ticker[tid]:
                    idx = bisect_right(row_dates, d) - 1
                    if idx >= 0 and row_dates[idx] >= d - timedelta(days=lookback_days):
                        result[(tid, d)] = points[idx]
        return result

    def find_by_date(self, target_date: date) -> list[StockDailyCandle]:
        """특정 일자 전 종목 스냅샷."""
        return (
            self.session.query(StockDailyCandle)
            .filter(StockDailyCandle.date == target_date)
            .all()
        )

    def bulk_upsert(self, entities: list[StockDailyCandle]) -> None:
        """Postgres ON CONFLICT로 (date, ticker_id) 키 일괄 UPSERT.

        동일 (date, ticker_id) 중복 entity는 마지막 값으로 dedup된 뒤 적용된다.
        """
        if not entities:
            return

        unique_map: dict[tuple[date, int], dict] = {}
        for e in entities:
            unique_map[(e.date, e.ticker_id)] = {
                "date": e.date,
                "ticker_id": e.ticker_id,
                "open": e.open,
                "high": e.high,
                "low": e.low,
                "close": e.close,
                "volume": e.volume,
                "trade_value": e.trade_value,
            }

        stmt = insert(StockDailyCandle).values(list(unique_map.values()))
        stmt = stmt.on_conflict_do_update(
            index_elements=["date", "ticker_id"],
            set_={
                "open": stmt.excluded.open,
                "high": stmt.excluded.high,
                "low": stmt.excluded.low,
                "close": stmt.excluded.close,
                "volume": stmt.excluded.volume,
                "trade_value": stmt.excluded.trade_value,
            },
        )

        self.session.execute(stmt)

    def update_adjusted_from_rows(
        self,
        rows: list[StockDailyCandle],
        adjusted_by_date: Mapping[date, tuple[float, float, float, float, int | None]],
    ) -> int:
        """이미 로드된 row 리스트에 수정주가 매핑을 메모리에서 적용.

        세션에 attach된 ORM row의 adj_*만 세팅(원주가 불변). 매핑에 없는 날짜는 건너뜀.
        대량 백필 시 `date.in_(수천)` 재조회를 피하려 호출자가 로드한 row를 그대로 받는다.
        반환: 매칭되어 갱신된 row 수.
        """
        if not adjusted_by_date:
            return 0
        updated = 0
        for row in rows:
            value = adjusted_by_date.get(row.date)
            if value is None:
                continue
            o, h, low_, c, v = value
            row.adj_open = o
            row.adj_high = h
            row.adj_low = low_
            row.adj_close = c
            row.adj_volume = v
            updated += 1
        return updated

    def update_adjusted(
        self, ticker_id: int, adjusted_by_date: Mapping[date, tuple[float, float, float, float, int | None]]
    ) -> int:
        """종목의 기존 row를 로드해 adj_* 컬럼만 UPDATE (편의 메서드).

        원주가(open~close)는 KRX 원본으로 불변 보존. DB에 없는 날짜는 무시(fabricate 안 함).
        반환: 실제 갱신된 row 수.
        """
        if not adjusted_by_date:
            return 0
        rows = self.find_by_ticker(ticker_id)
        return self.update_adjusted_from_rows(rows, adjusted_by_date)

    def ticker_ids_with_adjusted(self) -> set[int]:
        """adj_close가 1건이라도 채워진 ticker_id 집합 (백필 재개용 skip 판정, 1쿼리)."""
        rows = (
            self.session.query(StockDailyCandle.ticker_id)
            .filter(StockDailyCandle.adj_close.isnot(None))
            .distinct()
            .all()
        )
        return {r[0] for r in rows}

    def data_summary_all(self, ticker_ids: list[int] | None = None) -> dict[int, tuple[int, date, date]]:
        """{ticker_id: (count, min_date, max_date)} — 단일 GROUP BY 쿼리 (N+1 금지).

        ticker_ids가 주어지면 해당 ticker_id만 필터링 후 GROUP BY (US 전용 조회 등).
        None이면 전체 테이블 집계 (하위호환).
        count는 ticker_id 기준 — id는 nullable 컬럼이라 NULL 행 시 과소집계 위험이 있음.
        """
        if ticker_ids is not None and len(ticker_ids) == 0:
            return {}
        query = self.session.query(
            StockDailyCandle.ticker_id,
            func.count(StockDailyCandle.ticker_id),
            func.min(StockDailyCandle.date),
            func.max(StockDailyCandle.date),
        )
        if ticker_ids is not None:
            query = query.filter(StockDailyCandle.ticker_id.in_(ticker_ids))
        rows = query.group_by(StockDailyCandle.ticker_id).all()
        return {r[0]: (r[1], r[2], r[3]) for r in rows}

    def find_split_candidate_ticker_ids(
        self,
        since: date,
        low: float = _SPLIT_RATIO_LOW,
        high: float = _SPLIT_RATIO_HIGH,
    ) -> set[int]:
        """since 이후 raw 종가가 직전 거래일 대비 밴드 밖으로 급변한 ticker_id 집합.

        분할·병합·권리락·감자 등 코퍼레이트 액션 후보(네이버 수정주가 소급 변경 대상).
        비교는 division 없이 곱셈으로. raw close 기준(adj는 back-adjust돼 절벽이 이미
        제거됨 → 감지 불가).

        직전 종가는 **거리 무관 상관 서브쿼리**로 구한다(윈도우 LAG 아님). 거래정지가
        수 주~수 개월 이어지면 정지 이전 행이 스캔 윈도우 밖으로 나가 LAG가 NULL이 되고,
        재개 시점의 감자·분할이 조용히 누락됐다. `ix_stock_daily_candles_ticker_id_date`
        인덱스로 행당 1회 역방향 조회라 since 이후 행 수에만 비례한다.
        """
        cur = aliased(StockDailyCandle, name="cur")
        prv = aliased(StockDailyCandle, name="prv")
        prev_close = (
            select(prv.close)
            .where(prv.ticker_id == cur.ticker_id, prv.date < cur.date)
            .order_by(prv.date.desc())
            .limit(1)
            .correlate(cur)
            .scalar_subquery()
        )
        scanned = (
            self.session.query(
                cur.ticker_id.label("ticker_id"),
                cur.close.label("close"),
                prev_close.label("prev_close"),
            )
            .filter(cur.date >= since, cur.close > 0)
            .subquery()
        )
        rows = (
            self.session.query(scanned.c.ticker_id)
            .filter(
                # prev_close > 0 이 NULL(첫 거래일 = 비교 대상 없음)도 함께 걸러낸다.
                # 별도 IS NOT NULL을 두지 않는 건 참조 1회가 곧 상관 서브쿼리 1회 재평가라서.
                scanned.c.prev_close > 0,
                or_(
                    scanned.c.close < low * scanned.c.prev_close,
                    scanned.c.close > high * scanned.c.prev_close,
                ),
            )
            .distinct()
            .all()
        )
        return {r[0] for r in rows}
