"""손익계산서 동기화 서비스 — DART 정기보고서 재무제표 → `stock_income_statements`.

2026-11 중순부터 KIS `finance/*`가 OPSQ0001/404로 전면 거부돼 KIS에서 DART로 전환했다(logs.md 2026-12-21).
- 수집: `DartFinancialCollector.collect_statements`가 분기·반기·사업보고서 재무제표 원본을 `dart_raw_reports`에 캐시
  (DART 재무 증분 수집과 같은 캐시·예산). 최신 보고서부터 (보고서 → 회사) 순이라 예산이 모자라도 최근 결산기가 먼저 찬다.
- 정규화: 원본만 읽어 KIS와 같은 형식(억원, 분기=누적)으로 UPSERT — 겹치는 결산기는 DART 값으로 덮어쓴다.
  회사마다 독립 session_scope. 변환 규칙은 `dart_income_statement` 참고(경상이익 자리 = 법인세비용차감전순이익).
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import logging

from src.constants import KST, AssetType
from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.database import Database
from src.database.models import StockIncomeStatement
from src.database.stock_annual_financial_repository import StockAnnualFinancialRepository
from src.database.stock_income_statement_repository import StockIncomeStatementRepository
from src.database.ticker_repository import TickerRepository
from src.providers.dart_financial_client import REPRT_ANNUAL, REPRT_HALF, REPRT_Q1, REPRT_Q3, DartFinancialClient
from src.service.dart_financial_collector import DartFinancialCollector, screening_universe
from src.service.dart_income_statement import FiscalCalendar, reports_to_values

logger = logging.getLogger(__name__)

DEFAULT_DAILY_BUDGET = 3_000
_REPORT_ORDER = (REPRT_Q1, REPRT_HALF, REPRT_Q3, REPRT_ANNUAL)  # 회계연도 내 시간순
_PERIOD_END = {REPRT_Q1: (3, 31), REPRT_HALF: (6, 30), REPRT_Q3: (9, 30), REPRT_ANNUAL: (12, 31)}  # 12월 결산 기준
_RECHECK_WINDOW = timedelta(days=150)  # 기간 말 후 이만큼은 미제출(013)을 매주 재확인 (분기 45일·사업 90일 기한 + 지연 제출 여유)


@dataclass(frozen=True)
class IncomeStatementSyncResult:
    companies: int              # corp_code 매핑된 종목 수
    skipped_unmapped: int       # corp_code 매핑 실패
    calls: int                  # DART 호출 수
    cached_skips: int           # 캐시로 건너뛴 키 수
    saved: int                  # 저장한 원본 응답 수
    collect_failed: int         # 실패해 다음 실행으로 미룬 호출 수
    stopped_reason: str | None  # None | "budget" | "quota" | "maintenance" | "errors"
    rows_upserted: int          # UPSERT한 손익계산서 행 수
    normalize_failed: int       # 정규화 중 예외로 건너뛴 종목 수

    @property
    def broken(self) -> bool:
        """알림 대상 — 한도초과·점검·연속 실패 중단 또는 실패 건이 있음 (예산 소진은 정상)."""
        return self.stopped_reason in ("quota", "maintenance", "errors") or self.collect_failed > 0 or self.normalize_failed > 0


def due_reports(today: date, years: list[int] | None = None) -> list[tuple[int, str]]:
    """수집할 (사업연도, 보고서) 최신순. 기본은 작년·올해 중 기간이 끝난 보고서(12월 결산 기준)."""
    if years is not None:
        return [(y, r) for y in sorted(years, reverse=True) for r in reversed(_REPORT_ORDER)]
    return [
        (y, r) for y in (today.year, today.year - 1) for r in reversed(_REPORT_ORDER)
        if date(y, *_PERIOD_END[r]) < today
    ]


def _recent(reports: list[tuple[int, str]], today: date) -> set[tuple[int, str]]:
    return {(y, r) for y, r in reports if today - date(y, *_PERIOD_END[r]) <= _RECHECK_WINDOW}


class IncomeStatementSyncService:
    """DART 재무제표로 `stock_income_statements` 동기화."""

    def __init__(
            self,
            database: Database,
            collector: DartFinancialCollector,
            client: DartFinancialClient,
            daily_budget: int = DEFAULT_DAILY_BUDGET,
    ) -> None:
        self._database = database
        self._collector = collector
        self._client = client
        self._daily_budget = daily_budget

    def sync(self, now: date | None = None, years: list[int] | None = None, stock_codes: list[str] | None = None) -> IncomeStatementSyncResult:
        """수집 후 정규화.

        Args:
            now: 기준일(테스트용). 미지정 시 오늘(KST).
            years: 지정하면 해당 사업연도 전 보고서(백필). 미지정 시 작년·올해 기간이 끝난 보고서.
            stock_codes: 대상 종목. 미지정 시 활성 KR_STOCK 보통주(우선주·스팩 제외).
        """
        today = now or datetime.now(KST).date()
        reports = due_reports(today, years)
        tickers = self._load_universe()
        codes = stock_codes if stock_codes is not None else sorted(tickers)
        collected = self._collector.collect_statements(codes, reports, self._daily_budget, recheck=_recent(reports, today))

        upserted = failed = 0
        report_years = sorted({y for y, _ in reports})
        for code in codes:
            if code not in tickers:
                continue
            try:
                upserted += self._normalize(code, tickers[code], report_years)
            except Exception:
                logger.exception("손익계산서 정규화 실패 건너뜀 stock=%s", code)
                failed += 1

        result = IncomeStatementSyncResult(
            companies=collected.companies, skipped_unmapped=collected.skipped_unmapped, calls=collected.calls,
            cached_skips=collected.cached_skips, saved=collected.saved, collect_failed=collected.failed,
            stopped_reason=collected.stopped_reason, rows_upserted=upserted, normalize_failed=failed,
        )
        logger.log(logging.ERROR if result.broken else logging.INFO, "손익계산서 동기화(DART) %s", result)
        return result

    def _load_universe(self) -> dict[str, int]:
        """활성 KR_STOCK 보통주(우선주·스팩 제외) 종목코드 → ticker_id."""
        with self._database.session_scope() as session:
            tickers = TickerRepository(session).find_by_asset_type(AssetType.KR_STOCK)
            codes = set(screening_universe(tickers))
            return {t.ticker: t.id for t in tickers if t.ticker in codes and t.id is not None}

    def _normalize(self, stock_code: str, ticker_id: int, years: list[int]) -> int:
        """한 종목의 원본 → 손익계산서 UPSERT 후 행 수. corp_code 매핑 실패면 0."""
        corp_code = self._client.corp_code_of(stock_code)
        if corp_code is None:
            return 0
        with self._database.session_scope() as session:
            annuals = StockAnnualFinancialRepository(session).find_by_tickers([ticker_id]).get(ticker_id, [])
            settled = [a for a in annuals if a.stlm_dt is not None]
            calendar = FiscalCalendar.from_settlement(settled[-1].fiscal_year, settled[-1].stlm_dt) if settled else FiscalCalendar()
            reports = DartRawReportRepository(session).find_financials(corp_code, years)
            entities = [
                StockIncomeStatement(
                    ticker_id=ticker_id, period_type=period, stac_yymm=v.stac_yymm,
                    sale_account=v.sale_account, sale_cost=v.sale_cost, sale_totl_prfi=v.sale_totl_prfi,
                    bsop_prti=v.bsop_prti, op_prfi=v.op_prfi, thtr_ntin=v.thtr_ntin,
                )
                for v in reports_to_values(reports, calendar)
                for period in v.period_types
            ]
            StockIncomeStatementRepository(session).bulk_upsert(entities)
            return len(entities)
