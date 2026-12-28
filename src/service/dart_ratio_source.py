"""재무비율 계산 입력 로더 — `dart_raw_reports`(재무제표)와 `stock_annual_financials`(결산일·주식수)만 읽는다. DART 호출 없음."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.models import StockAnnualFinancial
from src.database.stock_annual_financial_repository import StockAnnualFinancialRepository
from src.providers.dart_financial_client import REPRT_ANNUAL
from src.service.dart_financial_ratio import RatioValues, ShareCounts, ratio_values
from src.service.dart_income_statement import FiscalCalendar


@dataclass(frozen=True)
class RatioCandidate:
    """캐시에 사업보고서가 있어 계산해 볼 수 있는 (종목, 사업연도)."""

    ticker_id: int
    stock_code: str
    fiscal_year: int
    stac_yymm: str
    corp_code: str
    fs_div: str
    shares: ShareCounts
    prior_shares: ShareCounts


class DartRatioSource:
    """종목들의 결산일·주식수·원본 키를 한 번에 읽어 두고, 재무제표 원본은 계산할 때만 읽는다."""

    def __init__(self, session: Session, tickers: dict[str, int], years: list[int]) -> None:
        self._tickers = tickers
        self._annuals: dict[int, dict[int, tuple[ShareCounts, str | None]]] = {}
        self._calendars: dict[int, FiscalCalendar] = {}
        for ticker_id, rows in StockAnnualFinancialRepository(session).find_by_tickers(list(tickers.values())).items():
            self._annuals[ticker_id] = {r.fiscal_year: (ShareCounts(r.issued_shares, r.treasury_shares), _yymm(r)) for r in rows}
            settled = [r for r in rows if r.stlm_dt is not None]
            if settled:
                self._calendars[ticker_id] = FiscalCalendar.from_settlement(settled[-1].fiscal_year, settled[-1].stlm_dt)
        self._keys = DartRawReportRepository(session).find_annual_statement_keys(years)

    def stac_yymm(self, ticker_id: int, fiscal_year: int) -> str:
        """사업연도의 결산년월 — 그 해 보고서의 결산기준일, 없으면 최근 보고서의 결산월로 추산(그것도 없으면 12월)."""
        known = self._annuals.get(ticker_id, {}).get(fiscal_year, (None, None))[1]
        return known or self._calendars.get(ticker_id, FiscalCalendar()).stac_yymm(fiscal_year, REPRT_ANNUAL)

    def candidates(self) -> list[RatioCandidate]:
        result = []
        for (code, year), (corp_code, fs_div) in sorted(self._keys.items()):
            ticker_id = self._tickers.get(code)
            if ticker_id is None:
                continue
            annuals = self._annuals.get(ticker_id, {})
            unknown = (ShareCounts(), None)
            result.append(RatioCandidate(
                ticker_id, code, year, self.stac_yymm(ticker_id, year), corp_code, fs_div,
                shares=annuals.get(year, unknown)[0], prior_shares=annuals.get(year - 1, unknown)[0],
            ))
        return result


def compute(session: Session, candidate: RatioCandidate) -> RatioValues:
    rows = DartRawReportRepository(session).find_annual_statement(candidate.corp_code, candidate.fiscal_year, candidate.fs_div)
    return ratio_values(rows, candidate.fs_div, candidate.shares, candidate.prior_shares)


def _yymm(row: StockAnnualFinancial) -> str | None:
    return None if row.stlm_dt is None else f"{row.stlm_dt:%Y%m}"
