"""재무비율 동기화 서비스 — DART 사업보고서 캐시 → `stock_financial_ratios`.

2026-11 중순부터 KIS `finance/financial-ratio`가 404로 전면 거부돼 KIS에서 DART로 전환했다(SOT/decisions.md 2026-12-28).
- **DART를 호출하지 않는다.** 캐시는 토 06:00 DART 재무 수집(재무제표·주식총수)과 월 19:00 손익계산서 동기화(재무제표)가 채우고,
  이 작업은 그 뒤 월 19:45에 읽기만 한다. 월요일에 재무제표만 먼저 들어온 회사는 주식수가 필요한 칸을 비워 두고 다음 실행에서 채운다.
- 이미 있는 값(KIS 값)은 바꾸지 않는다. 없는 행을 넣고 NULL인 칸만 채운다.
- 캐시가 비었거나 멈췄거나 최근 사업연도 보유율이 낮으면 `problems`로 알린다. 우선주·스팩은 원래 대상이 아니라 보유율에 넣지 않는다.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import logging

from src.constants import KST, AssetType
from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.database import Database
from src.database.models import StockFinancialRatio
from src.database.stock_financial_ratio_repository import StockFinancialRatioRepository
from src.database.ticker_repository import TickerRepository
from src.service.dart_financial_collector import screening_universe
from src.service.dart_ratio_source import DartRatioSource, RatioCandidate, compute

logger = logging.getLogger(__name__)

_MAX_CACHE_AGE = timedelta(days=14)  # 토 06:00 수집이 미제출 회사를 매주 재확인하므로 정상이면 9일을 넘지 않는다. 한 번 거른 것까지는 봐준다
_MIN_COVERAGE = 0.9                  # 2026-12 기준 활성 보통주의 약 97%에 사업보고서가 있다
_COVERAGE_FROM_MONTH = 6             # 사업보고서(3월 말 제출)를 주간 예산으로 다 받는 데 약 두 달 — 6월부터 직전 연도로 판정


@dataclass(frozen=True)
class FinancialRatioSyncResult:
    targets: int              # 대상 종목 수(활성 보통주, 스팩 제외)
    excluded: int             # 원래 대상이 아닌 활성 종목 수(우선주·스팩)
    already_filled: int       # 빈 칸 없이 이미 있던 (종목, 사업연도) 수
    inserted: int             # 새로 넣은 행 수
    filled: int               # 빈 칸을 채운 기존 행 수
    failed: int               # 계산·저장 중 예외로 건너뛴 (종목, 사업연도) 수
    covered: int              # 판정 연도의 행이 있는 대상 종목 수
    coverage_year: int        # 보유율 판정 사업연도
    blank_reasons: dict[str, int] = field(default_factory=dict)  # "컬럼: 이유" → 건수
    problems: tuple[str, ...] = ()  # 알려야 할 문제

    @property
    def broken(self) -> bool:
        return bool(self.problems)


def coverage_year(today: date) -> int:
    """보유율을 판정할 사업연도 — 6월부터 직전 연도, 그 전에는 전전 연도."""
    return today.year - 1 if today.month >= _COVERAGE_FROM_MONTH else today.year - 2


class FinancialRatioSyncService:
    """DART 사업보고서 캐시로 `stock_financial_ratios`의 빈 곳을 채운다."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def sync(
            self, now: datetime | None = None, years: list[int] | None = None, stock_codes: list[str] | None = None, dry_run: bool = False,
    ) -> FinancialRatioSyncResult:
        """
        Args:
            now: 기준 시각(테스트용). 미지정 시 현재.
            years: 대상 사업연도(백필). 미지정 시 올해·작년·재작년.
            stock_codes: 대상 종목 제한. 지정하면 전체 보유율은 판정하지 않는다.
            dry_run: True면 계산만 하고 저장하지 않는다.
        """
        now = now or datetime.now(KST)
        today = now.astimezone(KST).date()
        target_years = years if years is not None else [today.year, today.year - 1, today.year - 2]
        checked_year = coverage_year(today)

        with self._database.session_scope() as session:
            active = [t for t in TickerRepository(session).find_by_asset_type(AssetType.KR_STOCK) if t.active and t.id is not None]
            universe = set(screening_universe(active))
            excluded = len(active) - len(universe)
            if stock_codes is not None:
                universe &= set(stock_codes)
            tickers = {t.ticker: t.id for t in active if t.ticker in universe and t.id is not None}
            source = DartRatioSource(session, tickers, target_years)
            blanks = StockFinancialRatioRepository(session).find_blank_columns()
            last_fetch = DartRawReportRepository(session).last_annual_statement_fetch()

        reasons: Counter[str] = Counter()
        already = inserted = filled = failed = 0
        for candidate in source.candidates():
            key = (candidate.ticker_id, candidate.stac_yymm)
            if key in blanks and not blanks[key]:
                already += 1
                continue
            try:
                written = self._fill(candidate, blanks.get(key), reasons, dry_run)
            except Exception:
                logger.exception("재무비율 계산 실패 건너뜀 stock=%s year=%d", candidate.stock_code, candidate.fiscal_year)
                failed += 1
                continue
            if not written:
                continue
            if key in blanks:
                filled += 1
            else:
                inserted += 1
                blanks[key] = frozenset()

        covered = sum((ticker_id, source.stac_yymm(ticker_id, checked_year)) in blanks for ticker_id in tickers.values())
        problems = [f"계산·저장 실패 {failed}건"] if failed else []
        if stock_codes is None:
            problems += _cache_problems(now, last_fetch, covered, len(tickers), checked_year)
        result = FinancialRatioSyncResult(
            targets=len(tickers), excluded=excluded, already_filled=already, inserted=inserted, filled=filled, failed=failed,
            covered=covered, coverage_year=checked_year, blank_reasons=dict(reasons.most_common()), problems=tuple(problems),
        )
        logger.log(logging.ERROR if result.broken else logging.INFO, "재무비율 동기화(DART 캐시)%s %s", " [dry-run]" if dry_run else "", result)
        return result

    def _fill(self, candidate: RatioCandidate, blank: frozenset[str] | None, reasons: Counter[str], dry_run: bool) -> bool:
        """한 행 계산·저장. blank는 기존 행의 NULL 컬럼(행이 없으면 None). 쓸 값이 있었는지 반환."""
        with self._database.session_scope() as session:
            ratios = compute(session, candidate)
            reasons.update(f"{column}: {reason}" for column, reason in ratios.blanks.items() if blank is None or column in blank)
            if ratios.is_empty or (blank is not None and all(ratios.values[c] is None for c in blank)):
                return False
            if not dry_run:
                StockFinancialRatioRepository(session).fill_missing([
                    StockFinancialRatio(ticker_id=candidate.ticker_id, stac_yymm=candidate.stac_yymm, **ratios.values),
                ])
            return True


def _cache_problems(now: datetime, last_fetch: datetime | None, covered: int, targets: int, year: int) -> list[str]:
    """'채울 것이 없음'이 정상인지, 캐시를 채우는 수집이 멈춘 것인지 구분한다."""
    if last_fetch is None:
        return ["DART 사업보고서 캐시가 비어 있음 — 토 06:00 DART 재무 수집 확인"]
    problems = []
    if last_fetch.tzinfo is None:
        last_fetch = last_fetch.replace(tzinfo=UTC)
    if now - last_fetch > _MAX_CACHE_AGE:
        problems.append(f"DART 사업보고서 캐시가 {(now - last_fetch).days}일째 갱신되지 않음 — 토 06:00 DART 재무 수집 확인")
    if targets == 0 or covered / targets < _MIN_COVERAGE:
        problems.append(f"{year}년 재무비율이 있는 종목이 {covered}/{targets}개뿐임(기준 {_MIN_COVERAGE:.0%})")
    return problems
