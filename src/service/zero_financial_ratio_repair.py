"""KIS가 자료 없음을 0으로 준 재무비율 행을 DART 값으로 교체·복원. 스크립트 전용 — 정기 작업은 기존 값을 바꾸지 않는다.

- 대상: ROE·부채비율·EPS·BPS가 모두 0인 행. 이 중 하나라도 DART로 0이 아닌 값이 계산되는 행만 바꾸고, 아니면 그대로 둔다.
- 바꾸는 행에서 0이던 칸은 DART 값으로(계산 불가면 NULL), 0이 아니던 칸은 KIS 값을 그대로 둔다.
- 저장 전에 바꾸기 전·후 값을 JSON Lines 파일로 남기고, 그 파일로 되돌린다.
"""

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path

from src.constants import AssetType
from src.database.database import Database
from src.database.models import StockFinancialRatio
from src.database.stock_financial_ratio_repository import ZERO_KEY_COLUMNS, StockFinancialRatioRepository
from src.database.ticker_repository import TickerRepository
from src.service.dart_financial_ratio import RATIO_COLUMNS
from src.service.dart_ratio_source import DartRatioSource, compute

_Values = dict[str, float | None]


@dataclass(frozen=True)
class RatioChange:
    ticker: str
    ticker_id: int
    stac_yymm: str
    before: _Values
    after: _Values


@dataclass(frozen=True)
class RepairPlan:
    zero_rows: int              # 모두 0인 행 전체
    changes: list[RatioChange]  # 그중 DART로 계산돼 바꿀 행


class ZeroFinancialRatioRepair:
    def __init__(self, database: Database) -> None:
        self._database = database

    def plan(self, years: list[int]) -> RepairPlan:
        """바꿀 행을 계산한다. DB는 읽기만 한다."""
        with self._database.session_scope() as session:
            zero = {(r.ticker_id, r.stac_yymm): _values(r) for r in StockFinancialRatioRepository(session).find_all_zero()}
            tickers = {t.ticker: t.id for t in TickerRepository(session).find_by_asset_type(AssetType.KR_STOCK) if t.id is not None}
            changes = []
            for c in DartRatioSource(session, tickers, years).candidates():
                before = zero.get((c.ticker_id, c.stac_yymm))
                if before is None:
                    continue
                computed = compute(session, c).values
                session.expunge_all()  # 원본 payload를 회사마다 놓아 준다
                if any(computed[k] for k in ZERO_KEY_COLUMNS):
                    changes.append(RatioChange(c.stock_code, c.ticker_id, c.stac_yymm, before, {k: before[k] or computed[k] for k in RATIO_COLUMNS}))
            return RepairPlan(len(zero), changes)

    def apply(self, changes: list[RatioChange], backup: Path) -> int:
        """백업 파일을 먼저 쓰고(이미 있으면 중단) 한 트랜잭션으로 교체한다. 바꾼 행 수를 반환."""
        with backup.open("x", encoding="utf-8") as f:
            f.writelines(json.dumps(asdict(c), ensure_ascii=False) + "\n" for c in changes)
            f.flush()
            os.fsync(f.fileno())
        return self._write([(c, c.before, c.after) for c in changes], dry_run=False)

    def restore(self, backup: Path, dry_run: bool) -> tuple[int, int]:
        """백업 파일의 값으로 되돌린다. (되돌릴/되돌린 행 수, 백업 행 수). 교체 뒤 값이 또 바뀐 행은 건드리지 않는다."""
        changes = [RatioChange(**json.loads(line)) for line in backup.read_text(encoding="utf-8").splitlines() if line]
        return self._write([(c, c.after, c.before) for c in changes], dry_run), len(changes)

    def _write(self, moves: list[tuple[RatioChange, _Values, _Values]], dry_run: bool) -> int:
        """현재 값이 expected와 같은 행만 target으로 바꾼다. expected가 NULL인 칸은 그 뒤 정기 작업이 채웠을 수 있어 비교하지 않는다."""
        written = 0
        with self._database.session_scope() as session:
            repo = StockFinancialRatioRepository(session)
            for change, expected, target in moves:
                row = session.get(StockFinancialRatio, (change.ticker_id, change.stac_yymm))
                if row is None or any(v is not None and getattr(row, c) != v for c, v in expected.items()):
                    continue
                written += 1
                if not dry_run:
                    repo.overwrite(change.ticker_id, change.stac_yymm, target)
        return written


def _values(row: StockFinancialRatio) -> _Values:
    return {c: getattr(row, c) for c in RATIO_COLUMNS}
