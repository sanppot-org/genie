"""DART 재무·배당·주식총수 증분 수집 서비스 (spec §7.2·7.3).

- 회사 단위로 3 엔드포인트 × 연도를 처리하고 응답마다 `dart_raw_reports`에 캐시(UPSERT 1건/짧은 session_scope).
- 재무제표는 연도마다 CFS를 먼저, CFS가 013일 때만 OFS를 호출한다(spec §8 "연도별로 CFS가 있으면 CFS").
- API 호출은 트랜잭션 밖. 캐시된 키는 호출하지 않는다(예외: refresh, 최신연도 013의 6일 경과 재확인).
- 일일 예산 소진·한도초과·점검·연속 실패 20회는 즉시 중단(저장분 유지). 인증 오류는 전파.
  그 외 API 오류는 건너뛰고 다음 실행에서 재시도. 예산은 실패 호출도 1콜로 센다.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import logging

from src.constants import KST, AssetType
from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.database import Database
from src.database.models import DartRawReport, Ticker
from src.providers.dart_financial_client import (
    DART_MIN_YEAR,
    ENDPOINT_DIVIDENDS,
    ENDPOINT_FINANCIALS,
    ENDPOINT_SHARES,
    REPRT_ANNUAL,
    DartApiError,
    DartAuthError,
    DartFinancialClient,
    DartMaintenanceError,
    DartQuotaExceededError,
)
from src.service.preferred_stock import is_preferred

logger = logging.getLogger(__name__)

_SPAC_KEYWORD = "스팩"
_BUSINESS_REPORT_DEADLINE_MONTH = 4  # 사업보고서는 3월 말까지 제출 → 4월 1일부터 직전 연도 보고서가 최신

_STATUS_NO_DATA = "013"
_FS_DIVS = ("CFS", "OFS")
_NON_FS = ""
_RECHECK_AFTER = timedelta(days=6)  # 주 1회 job의 실행 시각 지터로 7일에 못 미쳐도 매주 재확인되도록 6일
_MAX_CONSECUTIVE_FAILURES = 20  # 연속 실패(성공 시 초기화)가 이만큼이면 "errors"로 중단 — 장애 중 스케줄러 워커를 오래 붙잡지 않는다

_CacheKeys = dict[tuple[str, int, str], tuple[str, datetime]]


@dataclass(frozen=True)
class CollectResult:
    companies: int            # 처리한 회사 수(매핑된 회사)
    skipped_unmapped: int     # corp_code 매핑 실패 회사 수
    calls: int                # 실제 API 호출 수
    cached_skips: int         # 캐시로 건너뛴 키 수
    saved: int                # 저장(UPSERT)한 응답 수
    stopped_reason: str | None  # None | "budget" | "quota" | "maintenance" | "errors"
    failed: int = 0           # DartApiError로 건너뛴 호출 수(미캐시 → 다음 실행 재시도)


def default_as_of_year(today: date) -> int:
    """수집 기준 최신 사업연도: 4월 1일 이후면 `year-1`, 이전이면 `year-2`."""
    return today.year - 1 if today.month >= _BUSINESS_REPORT_DEADLINE_MONTH else today.year - 2


def screening_universe(tickers: Iterable[Ticker]) -> list[str]:
    """활성 KR_STOCK 보통주(우선주·스팩 제외) 종목코드를 코드순으로 반환."""
    return sorted(
        t.ticker for t in tickers
        if t.active and t.asset_type == AssetType.KR_STOCK and not is_preferred(t.ticker, AssetType.KR_STOCK) and _SPAC_KEYWORD not in t.name
    )


class _StopError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _now_kst() -> datetime:
    return datetime.now(KST)


class DartFinancialCollector:
    def __init__(self, database: Database, client: DartFinancialClient, clock: Callable[[], datetime] = _now_kst) -> None:
        self._database = database
        self._client = client
        self._clock = clock  # 응답별 fetched_at(호출 시각) — 일일 예산이 실제 호출한 날로 집계된다

    def collect(
            self, stock_codes: list[str], years: list[int], daily_budget: int, refresh: bool = False, now: datetime | None = None,
    ) -> CollectResult:
        now = now or self._clock()  # 실행 기준 시각: 오늘 예산의 하루 경계·013 재확인 경과 계산에만 쓴다
        years = [y for y in years if y >= DART_MIN_YEAR]
        day_start = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
        with self._database.session_scope() as session:
            used_today = DartRawReportRepository(session).count_fetched_since(day_start)

        self._now, self._refresh, self._latest = now, refresh, max(years, default=None)
        self._budget_left = daily_budget - used_today
        self._calls = self._skips = self._saved = self._failed = self._consecutive_failures = 0
        companies = unmapped = 0
        stopped: str | None = None
        try:
            for stock_code in stock_codes:
                corp_code = self._client.corp_code_of(stock_code)
                if corp_code is None:
                    unmapped += 1
                    continue
                companies += 1
                self._collect_company(stock_code, corp_code, years)
        except _StopError as stop:
            stopped = stop.reason
        return CollectResult(companies, unmapped, self._calls, self._skips, self._saved, stopped, self._failed)

    def _collect_company(self, stock_code: str, corp_code: str, years: list[int]) -> None:
        with self._database.session_scope() as session:
            cached = DartRawReportRepository(session).find_keys(corp_code)
        for year in years:
            for fs_div in _FS_DIVS:  # 연도마다 CFS 먼저. 캐시된 CFS 013은 호출 없이 건너뛰므로 과거 연도 재호출은 없다
                status = self._collect_one(cached, stock_code, corp_code, ENDPOINT_FINANCIALS, year, fs_div)
                if status != _STATUS_NO_DATA:  # 성공 또는 호출 오류(다음 실행 재시도)면 OFS로 넘어가지 않는다
                    break
            for endpoint in (ENDPOINT_DIVIDENDS, ENDPOINT_SHARES):
                self._collect_one(cached, stock_code, corp_code, endpoint, year, _NON_FS)

    def _collect_one(self, cached: _CacheKeys, stock_code: str, corp_code: str, endpoint: str, year: int, fs_div: str) -> str | None:
        """캐시 skip 또는 호출·저장 후 해당 키의 status 반환(호출 오류 시 None)."""
        key = (endpoint, year, fs_div)
        if key in cached and not self._needs_refetch(cached[key], year):
            self._skips += 1
            return cached[key][0]
        if self._budget_left - self._calls <= 0:
            raise _StopError("budget")
        self._calls += 1  # 실패 호출도 예산을 쓴다 — 한 실행은 daily_budget 콜을 넘지 않는다
        try:
            res = self._client.fetch(endpoint, corp_code, year, fs_div or None)
        except DartQuotaExceededError as e:
            raise _StopError("quota") from e
        except DartMaintenanceError as e:
            raise _StopError("maintenance") from e
        except DartAuthError:
            raise
        except DartApiError as e:
            self._failed += 1
            self._consecutive_failures += 1
            logger.warning("DART 호출 실패 건너뜀 corp=%s endpoint=%s year=%s: %s", corp_code, endpoint, year, e)
            if self._consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                raise _StopError("errors") from e
            return None
        self._consecutive_failures = 0
        report = DartRawReport(
            corp_code=corp_code, endpoint=endpoint, bsns_year=year, reprt_code=REPRT_ANNUAL, fs_div=fs_div,
            stock_code=stock_code, status=res.status, payload=res.rows, fetched_at=self._clock(),
        )
        with self._database.session_scope() as session:
            DartRawReportRepository(session).upsert(report)
        self._saved += 1
        return res.status

    def _needs_refetch(self, entry: tuple[str, datetime], year: int) -> bool:
        if self._refresh:
            return True
        status, fetched_at = entry
        if status != _STATUS_NO_DATA or year != self._latest:
            return False
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=UTC)
        return self._now - fetched_at >= _RECHECK_AFTER
