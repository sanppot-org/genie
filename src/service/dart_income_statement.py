"""DART 정기보고서 재무제표 원본 → `stock_income_statements` 행 변환 (순수 함수).

KIS 손익계산서와 같은 형식으로 맞춘다:
- 금액 단위 억원(DART 원 ÷ 1억, 소수 2자리), 적자는 음수, 미제공은 None.
- ANNUAL = 사업보고서 당기값. QUARTER = 회계연도 **누적값** — 1분기는 당기(3개월), 반기·3분기는 누적(`thstrm_add_amount`),
  4분기는 사업보고서 값(KIS처럼 연간과 같은 결산월에 QUARTER 행도 둔다).
- 결산년월(stac_yymm) = 보고서 기간 말월. 결산월·연도 차이는 사업보고서 결산기준일(`stock_annual_financials.stlm_dt`)로
  계산하고, 없으면 12월 결산으로 본다. 분기보고서는 결산월에서 9·6·3개월 앞.
- **경상이익(op_prfi) 자리에는 법인세비용차감전순이익을 넣는다.** 경상이익은 K-IFRS에 없는 항목이라 DART에 없다.
- 당기순이익(thtr_ntin)은 지배+비지배 합계(ifrs-full_ProfitLoss) — KIS 당기순이익과 같은 총액.
- 재무제표는 연결(CFS) 우선, 없으면 별도(OFS). 원화 외 통화 보고서는 건너뛴다.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import logging

from src.constants import PERIOD_ANNUAL, PERIOD_QUARTER
from src.database.models import DartRawReport
from src.providers.dart_financial_client import REPRT_ANNUAL, REPRT_HALF, REPRT_Q1, REPRT_Q3
from src.service.dart_financial_normalizer import _IS, _Account, _by_statement, _find, parse_amount

logger = logging.getLogger(__name__)

_STATUS_OK = "000"
_FS_DIVS = ("CFS", "OFS")
_KRW = "KRW"
_EOK = Decimal(100_000_000)
_CENT = Decimal("0.01")

# 보고서 → 결산월 대비 기간 말월 차이(개월)
REPORT_MONTH_OFFSET = {REPRT_Q1: -9, REPRT_HALF: -6, REPRT_Q3: -3, REPRT_ANNUAL: 0}
_CUMULATIVE_REPORTS = (REPRT_HALF, REPRT_Q3)  # 당기(3개월)와 누적이 따로 오는 보고서

# stock_income_statements 금액 컬럼 → DART 계정 (ID 우선, 없으면 공백 제거 계정명 정규식)
_ACCOUNTS: dict[str, _Account] = {
    "sale_account": _Account(_IS, ("ifrs-full_Revenue",), (r"^(매출액|매출|영업수익|수익\(매출액\))$",)),
    "sale_cost": _Account(_IS, ("ifrs-full_CostOfSales",), (r"^매출원가$",)),
    "sale_totl_prfi": _Account(_IS, ("ifrs-full_GrossProfit",), (r"^매출총(이익|손익)",)),
    "bsop_prti": _Account(_IS, ("dart_OperatingIncomeLoss",), (r"^영업(이익|손익)",)),
    # 경상이익 대체: K-IFRS에 경상이익이 없어 법인세비용차감전순이익을 같은 자리에 둔다.
    "op_prfi": _Account(_IS, ("ifrs-full_ProfitLossBeforeTax",), (r"법인세(비용)?차감전",)),
    "thtr_ntin": _Account(_IS, ("ifrs-full_ProfitLoss",), (r"^(당기|분기|반기)순(이익|손익)(\(손실\))?$",)),
}


@dataclass(frozen=True)
class FiscalCalendar:
    """결산월과 사업연도→결산연도 차이 (결산기준일 연도 − 사업연도)."""

    end_month: int = 12
    year_offset: int = 0

    @classmethod
    def from_settlement(cls, fiscal_year: int, stlm_dt: date | None) -> "FiscalCalendar":
        return cls() if stlm_dt is None else cls(stlm_dt.month, stlm_dt.year - fiscal_year)

    def stac_yymm(self, bsns_year: int, reprt_code: str) -> str:
        months = (bsns_year + self.year_offset) * 12 + (self.end_month - 1) + REPORT_MONTH_OFFSET[reprt_code]
        return f"{months // 12:04d}{months % 12 + 1:02d}"


@dataclass(frozen=True)
class IncomeStatementValues:
    """한 보고서의 손익계산서 값 (억원)."""

    period_types: tuple[str, ...]
    stac_yymm: str
    sale_account: Decimal | None
    sale_cost: Decimal | None
    sale_totl_prfi: Decimal | None
    bsop_prti: Decimal | None
    op_prfi: Decimal | None
    thtr_ntin: Decimal | None


def _to_eok(won: int | None) -> Decimal | None:
    return None if won is None else (Decimal(won) / _EOK).quantize(_CENT)


def statement_values(rows: list[dict], bsns_year: int, reprt_code: str, calendar: FiscalCalendar) -> IncomeStatementValues | None:
    """재무제표 원본 행 → 손익계산서 값. 원화가 아니면 None."""
    statements = _by_statement(rows)
    amount_key = "thstrm_add_amount" if reprt_code in _CUMULATIVE_REPORTS else "thstrm_amount"
    values: dict[str, Decimal | None] = {}
    for column, account in _ACCOUNTS.items():
        match = _find(statements, account)
        if match is None:
            values[column] = None
            continue
        row = match[0]
        if (row.get("currency") or _KRW) != _KRW:
            return None
        values[column] = _to_eok(parse_amount(row.get(amount_key)))
    periods = (PERIOD_ANNUAL, PERIOD_QUARTER) if reprt_code == REPRT_ANNUAL else (PERIOD_QUARTER,)
    return IncomeStatementValues(periods, calendar.stac_yymm(bsns_year, reprt_code), **values)


def reports_to_values(reports: list[DartRawReport], calendar: FiscalCalendar) -> list[IncomeStatementValues]:
    """회사의 재무제표 원본들 → (사업연도, 보고서)별 값. 연결(000) 우선, 없으면 별도(000). 둘 다 없으면 건너뜀."""
    by_period: dict[tuple[int, str], dict[str, DartRawReport]] = {}
    for report in reports:
        if report.reprt_code in REPORT_MONTH_OFFSET:
            by_period.setdefault((report.bsns_year, report.reprt_code), {})[report.fs_div] = report
    result: list[IncomeStatementValues] = []
    for (year, reprt_code), by_fs in sorted(by_period.items()):
        chosen = next((by_fs[fs] for fs in _FS_DIVS if fs in by_fs and by_fs[fs].status == _STATUS_OK and by_fs[fs].payload), None)
        if chosen is None:
            continue
        values = statement_values(chosen.payload, year, reprt_code, calendar)
        if values is None:
            logger.info("손익계산서: 원화 외 통화 보고서 건너뜀 corp=%s year=%d reprt=%s", chosen.corp_code, year, reprt_code)
            continue
        result.append(values)
    return result
