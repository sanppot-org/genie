"""pykrx 종목 동기화 서비스."""

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.models import Ticker
from src.database.ticker_repository import TickerRepository
from src.providers.kis_company_client import KisCompanyClient
from src.providers.pykrx_ticker_client import PykrxTickerClient

logger = logging.getLogger(__name__)

# 자산 유형별로 한 번에 비활성화할 수 있는 한도: max(20건, 활성 종목의 10%). 평소 상폐는 하루 몇 건이다.
_MAX_DEACTIVATE_COUNT = 20
_MAX_DEACTIVATE_RATIO = 0.1

_NEVER_CHECKED = datetime.min.replace(tzinfo=UTC)  # 미조회 row를 백필 우선순위 맨 앞으로


class MassDeactivationError(RuntimeError):
    """사라진 종목이 한도를 넘을 때 발생. 실제 상폐가 아니라 잘린 목록 응답으로 보고 동기화 전체를 중단한다."""


@dataclass(frozen=True)
class SyncResult:
    """sync_pykrx 결과 통계.

    한 row가 여러 분기에 해당할 수 있다 (예: 이름 변경 + 재상장 동시 발생 시
    renamed와 reactivated 모두 +1).
    """

    inserted: int
    deactivated: int
    renamed: int
    reactivated: int
    unchanged: int


class TickerSyncService:
    """pykrx에서 받은 종목 목록과 DB를 동기화한다.

    set 기반 diff로 4가지 분기를 한 번에 처리:
    - 신규 (pykrx O, DB X) → INSERT
    - 사라짐 (pykrx X, DB O, active=True) → UPDATE active=False
    - 이름 변경 (둘 다 O, name 다름) → UPDATE name (pykrx 이름이 비어 있으면 기존 이름 유지)
    - 재상장 (둘 다 O, DB.active=False) → UPDATE active=True

    KIS `search_stock_info`에서 KSIC + 지수업종 3단(대/중/소) 8개 필드를 보강한다
    (best-effort, KR_STOCK만):
    - 신규 INSERT 종목
    - 기존 row 중 `sector_large_code`가 NULL이고 `kis_checked_at`이 없거나 재확인 주기가 지난 종목
      (KIS가 sector를 비워 주는 종목을 매일 재호출하지 않기 위함)

    한 번 실행에 KIS 호출은 `max_kis_calls`건까지(신규 → 미조회 → 오래된 순). 남은 대상은 다음 실행에서
    이어서 처리한다(트랜잭션 장기 점유 방지). 호출 간격은 HantuBaseAPI 공용 속도 제한기가 맞춘다.
    """

    def __init__(
        self,
        client: PykrxTickerClient,
        repository: TickerRepository,
        kis_client: KisCompanyClient,
        *,
        max_kis_calls: int = 200,
        kis_recheck_interval: timedelta = timedelta(days=30),
    ) -> None:
        self._client = client
        self._repo = repository
        self._kis_client = kis_client
        self._max_kis_calls = max_kis_calls
        self._kis_recheck_interval = kis_recheck_interval

    def sync_pykrx(self, now: datetime | None = None) -> SyncResult:
        """pykrx 종목 정보로 DB를 동기화. 모든 변경을 한 트랜잭션에서 commit.

        pykrx 응답이 비어있으면 client가 재시도 후 `EmptyPykrxResponseError`를 raise하므로
        여기서는 별도 가드를 두지 않는다 (호출자가 예외를 처리). 비어 있지 않지만 비정상적으로 짧은 목록은
        DB를 바꾸기 전에 `MassDeactivationError`로 중단한다.

        Args:
            now: KIS 재확인 주기 기준 시각(테스트용). 미지정 시 호출 시점(UTC).
        """
        now = now or datetime.now(UTC)
        pykrx_map = {info.ticker: info for info in self._client.fetch_all()}
        db_map = {t.ticker: t for t in self._repo.find_by_data_source(DataSource.PYKRX)}
        self._ensure_no_mass_deactivation(pykrx_map.keys(), db_map.values())
        if nameless := sorted(code for code, info in pykrx_map.items() if not info.name):
            logger.warning("종목명을 얻지 못함 %d건 (기존 이름 유지, 신규는 종목코드로 저장): %s", len(nameless), ", ".join(nameless))

        inserted = deactivated = renamed = reactivated = unchanged = 0
        new_entities: list[Ticker] = []
        backfill_candidates: list[Ticker] = []

        for code in set(pykrx_map) | set(db_map):
            info = pykrx_map.get(code)
            existing = db_map.get(code)

            if info is not None and existing is None:
                entity = info.to_entity()
                self._repo.session.add(entity)
                new_entities.append(entity)
                inserted += 1
                continue

            if info is None and existing is not None:
                if existing.active:
                    existing.active = False
                    deactivated += 1
                else:
                    unchanged += 1
                continue

            # 둘 다 존재
            assert info is not None and existing is not None
            changed = False
            if info.name and existing.name != info.name:
                existing.name = info.name
                renamed += 1
                changed = True
            if not existing.active:
                existing.active = True
                reactivated += 1
                changed = True
            if self._needs_kis_backfill(existing, now):
                backfill_candidates.append(existing)
            if not changed:
                unchanged += 1

        self._enrich_within_budget(new_entities, backfill_candidates, now)
        self._repo.session.flush()
        return SyncResult(
            inserted=inserted,
            deactivated=deactivated,
            renamed=renamed,
            reactivated=reactivated,
            unchanged=unchanged,
        )

    @staticmethod
    def _ensure_no_mass_deactivation(listed: Collection[str], existing: Collection[Ticker]) -> None:
        active = Counter(t.asset_type for t in existing if t.active)
        missing = Counter(t.asset_type for t in existing if t.active and t.ticker not in listed)
        for asset_type, count in missing.items():
            if count > max(_MAX_DEACTIVATE_COUNT, active[asset_type] * _MAX_DEACTIVATE_RATIO):
                raise MassDeactivationError(f"{asset_type} 활성 {active[asset_type]}건 중 {count}건이 pykrx 목록에 없음 — 목록 응답이 잘린 것으로 보고 동기화 중단")

    def _needs_kis_backfill(self, ticker: Ticker, now: datetime) -> bool:
        """기존 row의 KIS 백필 대상 여부 — sector NULL(구 DART industry_code만 있는 row 포함)이고 미조회이거나 주기 경과."""
        if ticker.asset_type != AssetType.KR_STOCK or ticker.sector_large_code is not None:
            return False
        return ticker.kis_checked_at is None or _as_utc(ticker.kis_checked_at) <= now - self._kis_recheck_interval

    def _enrich_within_budget(self, new_entities: list[Ticker], backfill_candidates: list[Ticker], now: datetime) -> None:
        """신규 → 미조회 → 오래 전 조회 순으로 `max_kis_calls`건까지만 KIS 보강. ETF는 호출 대상 아님."""
        backfill = sorted(backfill_candidates, key=lambda t: _as_utc(t.kis_checked_at) if t.kis_checked_at else _NEVER_CHECKED)
        targets = [t for t in new_entities if t.asset_type == AssetType.KR_STOCK] + backfill
        selected = targets[: self._max_kis_calls]
        for entity in selected:
            self._enrich_with_kis(entity, now)
        if targets:
            logger.info("KIS 업종 보강: 대상 %d건 중 %d건 조회 (나머지는 다음 실행)", len(targets), len(selected))

    def _enrich_with_kis(self, entity: Ticker, now: datetime) -> None:
        """ticker에 KIS 업종/섹터 8개 필드를 채운다.

        best-effort — 예외는 warning만 남기고 sync 진행을 막지 않는다.
        응답을 받으면(None 포함) `kis_checked_at`을 기록해 재확인 주기 동안 재호출하지 않고,
        예외(재시도 소진)면 기록하지 않아 다음 실행에서 다시 시도한다.
        """
        try:
            info = self._kis_client.fetch_industry_info(entity.ticker)
        except Exception as e:
            logger.warning("KIS 메타데이터 조회 실패 (ticker=%s): %s", entity.ticker, e)
            return
        entity.kis_checked_at = now
        if info is None:
            return
        entity.industry_code = info.industry_code
        entity.industry_name = info.industry_name
        entity.sector_large_code = info.sector_large_code
        entity.sector_large_name = info.sector_large_name
        entity.sector_mid_code = info.sector_mid_code
        entity.sector_mid_name = info.sector_mid_name
        entity.sector_small_code = info.sector_small_code
        entity.sector_small_name = info.sector_small_name


def _as_utc(dt: datetime) -> datetime:
    """naive datetime(SQLite 등 tz 미보존 드라이버)을 UTC로 간주해 aware로 맞춘다."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
