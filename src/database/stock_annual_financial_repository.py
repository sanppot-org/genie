"""StockAnnualFinancial Repository (복합 PK·id 없음 → BaseRepository 미사용)."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from src.database.models import StockAnnualFinancial

_KEY_COLUMNS = ("ticker_id", "fiscal_year")
_VALUE_COLUMNS = tuple(
    c.name for c in StockAnnualFinancial.__table__.columns if c.name not in (*_KEY_COLUMNS, "created_at", "updated_at")
)


class StockAnnualFinancialRepository:
    """연간 재무 정규화 리포지토리."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def bulk_upsert(self, entities: list[StockAnnualFinancial]) -> None:
        """(ticker_id, fiscal_year) 기준 일괄 UPSERT. 중복 키는 마지막 값으로 dedup, 충돌 시 PK 외 전 컬럼 갱신."""
        if not entities:
            return

        unique_map: dict[tuple[int, int], dict] = {
            (e.ticker_id, e.fiscal_year): {col: getattr(e, col) for col in (*_KEY_COLUMNS, *_VALUE_COLUMNS)} for e in entities
        }

        stmt = insert(StockAnnualFinancial).values(list(unique_map.values()))
        stmt = stmt.on_conflict_do_update(
            index_elements=list(_KEY_COLUMNS),
            set_={col: getattr(stmt.excluded, col) for col in _VALUE_COLUMNS},
        )
        self.session.execute(stmt)

    def find_by_tickers(self, ticker_ids: list[int]) -> dict[int, list[StockAnnualFinancial]]:
        """ticker_id → fiscal_year 오름차순 리스트. 쿼리 1회."""
        if not ticker_ids:
            return {}
        rows = self.session.scalars(
            select(StockAnnualFinancial)
            .where(StockAnnualFinancial.ticker_id.in_(ticker_ids))
            .order_by(StockAnnualFinancial.ticker_id, StockAnnualFinancial.fiscal_year)
        )
        result: dict[int, list[StockAnnualFinancial]] = {}
        for r in rows:
            result.setdefault(r.ticker_id, []).append(r)
        return result
