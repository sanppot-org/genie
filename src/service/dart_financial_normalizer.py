"""DART 원본(`dart_raw_reports`) → 연간 재무 정규화(`stock_annual_financials`) (spec §5.1 계정 매핑, §8 정규화 규칙).

- 연도별 자기 사업보고서의 당기값만 쓴다(재무제표 `thstrm_amount`, 배당 `thstrm`, 주식수 `istc_totqy`/`tesstk_co`, spec §7.2).
- 계정 매칭: `account_id` 목록 단계 → 없으면 `account_nm`(공백 제거) 정규식 단계. 한 단계에서 여러 행이 맞으면
  재무제표 우선순위(손익 IS→CIS, 재무상태 BS, 현금흐름 CF) → `ord` 오름차순 첫 행. 매칭 출처는 필드별로 기록.
- 결측은 None + 플래그. 0은 spec이 정한 경우만(배당 보고서 값 `-`, 자사주 행 없음, 차입금 계정 없음).
- 유출 항목(CAPEX·자사주 매입/처분·배당금 지급)은 회사마다 부호가 달라 절댓값.
- 재무 데이터는 원본만 읽는다(DART 재무 API 미호출) → 언제든 재실행 가능. 회사마다 독립 session_scope.
  단 stock_codes를 지정하면 corp_code 매핑에 `client.corp_code_of`를 쓰며, 첫 호출 때 DART corpCode.xml을 내려받을 수 있다.
"""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
import logging
import re
import sys
from typing import Any

from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.database import Database
from src.database.models import DartRawReport, StockAnnualFinancial
from src.database.stock_annual_financial_repository import StockAnnualFinancialRepository
from src.database.ticker_repository import TickerRepository
from src.providers.dart_financial_client import (
    ENDPOINT_DIVIDENDS,
    ENDPOINT_FINANCIALS,
    ENDPOINT_SHARES,
    REPRT_ANNUAL,
    DartFinancialClient,
    DartResponse,
)

logger = logging.getLogger(__name__)

_Row = dict[str, Any]
_Statements = dict[str, list[_Row]]
_Match = tuple[_Row, str]  # (행, 출처: 매칭된 account_id 또는 공백 제거 계정명)

_STATUS_OK = "000"
_FS_DIVS = ("CFS", "OFS")  # 연결 우선
_DIVIDEND_UNIT = 1_000_000  # 현금배당금총액(백만원) → 원
_DASH = "-"


@dataclass(frozen=True)
class _Account:
    statements: tuple[str, ...]  # 우선순위 순 sj_div
    ids: tuple[str, ...] = ()
    names: tuple[str, ...] = ()  # account_nm(공백 제거)에 re.search
    exclude_ids: tuple[str, ...] = ()  # 이름 단계에서 제외할 account_id (다른 개념으로 태깅된 행)


_IS = ("IS", "CIS")
_BS = ("BS",)
_CF = ("CF",)

# spec §5.1 계정 매핑 표
_NET_INCOME = _Account(
    _IS, ("ifrs-full_ProfitLossAttributableToOwnersOfParent",), (r"지배기업.*소유",),
    exclude_ids=("ifrs-full_ComprehensiveIncomeAttributableToOwnersOfParent",),  # CIS '지배기업 소유주지분'(총포괄손익 귀속)
)
_EQUITY = _Account(_BS, ("ifrs-full_EquityAttributableToOwnersOfParent",), (r"지배기업.*소유주지분",))
_OFS_NET_INCOME = _Account(_IS, ("ifrs-full_ProfitLoss",), (r"^당기순이익(\(손실\))?$",))
_NONCONTROLLING = _Account(_BS, ("ifrs-full_NoncontrollingInterests",), (r"^비지배지분$",))
_OFS_EQUITY = _Account(_BS, ("ifrs-full_Equity",), (r"^자본총계$",))
_EPS = _Account(_IS, ("ifrs-full_BasicEarningsLossPerShare",), (r"기본(및희석)?주당(순)?이익",))
_OPERATING_CF = _Account(_CF, ("ifrs-full_CashFlowsFromUsedInOperatingActivities",), (r"영업활동.*현금흐름",))
_CAPEX = _Account(_CF, ("ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",), (r"유형자산의취득",))
_BUYBACK = _Account(_CF, ("ifrs-full_PurchaseOfTreasuryShares", "dart_AcquisitionOfTreasuryShares"), (r"자기주식의?취득",))
_DISPOSAL = _Account(_CF, ("dart_DispositionOfTreasuryShares",), (r"자기주식의?처분",))
_DIVIDENDS_PAID = _Account(_CF, ("ifrs-full_DividendsPaidClassifiedAsFinancingActivities",), (r"^배당금의지급$",))

# 순차입금 구성(spec §8, 리스부채 제외). 한 행은 한 구성요소에만 쓴다(합산 이중 계상 방지).
_BORROWINGS = (
    _Account(_BS, (), (r"단기차입금",)),
    _Account(_BS, ("ifrs-full_CurrentPortionOfLongtermBorrowings",), (r"유동성장기(차입금|부채)",)),
    _Account(_BS, (), (r"유동성사채",)),
    _Account(_BS, ("ifrs-full_NoncurrentPortionOfNoncurrentLoansReceived",), (r"^장기차입금$",)),
    _Account(_BS, ("ifrs-full_NoncurrentPortionOfNoncurrentBondsIssued",), (r"^사채$",)),
)
_CASH = (
    _Account(_BS, ("ifrs-full_CashAndCashEquivalents",), (r"현금및현금성자산",)),
    _Account(_BS, ("ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents",), (r"단기금융상품",)),
)

_AMOUNT_FIELDS = (
    "controlling_net_income", "controlling_equity", "total_cash_dividends", "operating_cf", "capex", "buyback_amount",
    "treasury_disposal_amount", "total_borrowings", "cash_and_short_term", "net_debt", "stock_comp_expense",
)
_MONETARY_FIELDS = (*_AMOUNT_FIELDS, "eps", "dps")


@dataclass(frozen=True)
class NormalizedYear:
    """한 사업연도 정규화 결과 — `StockAnnualFinancial` 값 컬럼과 같은 이름·타입. 금액 원, 결측 None."""

    fiscal_year: int
    stlm_dt: date | None
    fs_div: str | None
    controlling_net_income: Decimal | None
    controlling_equity: Decimal | None
    total_cash_dividends: Decimal | None
    operating_cf: Decimal | None
    capex: Decimal | None
    buyback_amount: Decimal | None
    treasury_disposal_amount: Decimal | None
    total_borrowings: Decimal | None
    cash_and_short_term: Decimal | None
    net_debt: Decimal | None
    stock_comp_expense: Decimal | None  # 미국용, KR은 항상 None
    eps: float | None
    dps: float | None
    issued_shares: int | None
    treasury_shares: int | None
    reported_payout_ratio: float | None
    source_accounts: dict[str, str]
    flags: list[str]


@dataclass(frozen=True)
class NormalizeResult:
    companies: int              # 정규화한 회사 수
    years_written: int          # UPSERT한 (회사, 사업연도) 행 수
    skipped_unmapped: int = 0   # 종목코드 → corp_code 매핑 실패
    skipped_no_ticker: int = 0  # tickers 미등록 종목
    failed: int = 0             # 처리 중 예외로 건너뛴 회사 수


def parse_amount(value: object) -> int | None:
    """DART 금액 문자열 → 정수. 공백·콤마 제거, ''/'-'/None/숫자 아님 → None, 부호 유지."""
    if value is None:
        return None
    text = re.sub(r"[\s,]", "", str(value))
    if text in ("", _DASH):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_float(value: object) -> float | None:
    text = re.sub(r"[\s,]", "", str(value)) if value is not None else ""
    try:
        return float(text) if text not in ("", _DASH) else None
    except ValueError:
        return None


def _parse_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value).strip()) if value else None
    except ValueError:
        return None


def _compact(value: object) -> str:
    return re.sub(r"\s", "", str(value)) if value is not None else ""


class _Draft:
    """정규화 중간 상태: 필드 값(정수/실수, 결측 None)·매칭 출처·플래그(중복 없이 발생 순)."""

    def __init__(self) -> None:
        self.values: dict[str, int | float | None] = {}
        self.sources: dict[str, str] = {}
        self.flags: list[str] = []

    def flag(self, text: str) -> None:
        if text not in self.flags:
            self.flags.append(text)

    def unmatched(self, *fields: str) -> None:
        for name in fields:
            self.values[name] = None
            self.flag(f"계정 미매칭: {name}")

    def put(self, name: str, value: int | float | None, source: str) -> None:
        """매칭된 행의 값. 행은 있는데 값이 비어 있으면 None + 플래그."""
        self.values[name] = value
        self.sources[name] = source
        if value is None:
            self.flag(f"값 없음: {name}")

    def amount(self, name: str) -> Decimal | None:
        value = self.values.get(name)
        return None if value is None else Decimal(int(value))

    def number(self, name: str) -> float | None:
        value = self.values.get(name)
        return None if value is None else float(value)

    def count(self, name: str) -> int | None:
        value = self.values.get(name)
        return None if value is None else int(value)


# ── 계정 매칭 ──────────────────────────────────────────────────────────


def _row_order(row: _Row) -> int:
    try:
        return int(row.get("ord", ""))
    except (TypeError, ValueError):
        return sys.maxsize


def _by_statement(rows: list[_Row]) -> _Statements:
    grouped: _Statements = defaultdict(list)
    for row in rows:
        grouped[str(row.get("sj_div") or "")].append(row)
    for group in grouped.values():
        group.sort(key=_row_order)
    return grouped


def _canonical_id(account_id: str) -> str:
    """2018년 이전 보고서의 `ifrs_` 접두를 `ifrs-full_`로 간주(ID 단계 매칭용)."""
    return "ifrs-full_" + account_id[len("ifrs_"):] if account_id.startswith("ifrs_") else account_id


def _find_tier(statements: _Statements, account: _Account, by_id: bool, used: set[int]) -> _Match | None:
    """한 단계(ID 또는 이름)에서 재무제표 우선순위 → ord 순 첫 매칭 행."""
    for sj_div in account.statements:
        for row in statements.get(sj_div, []):
            if id(row) in used:
                continue
            account_id = str(row.get("account_id") or "")
            canonical = _canonical_id(account_id)
            if by_id:
                if canonical in account.ids:
                    return row, account_id
            elif canonical not in account.exclude_ids:
                name = _compact(row.get("account_nm"))
                if any(re.search(pattern, name) for pattern in account.names):
                    return row, name
    return None


def _find(statements: _Statements, account: _Account) -> _Match | None:
    return _find_tier(statements, account, True, set()) or _find_tier(statements, account, False, set())


def _match_group(statements: _Statements, accounts: Sequence[_Account]) -> list[_Match]:
    """구성요소마다 최대 1행. ID 단계를 전 구성요소에 먼저 적용(이름 매칭이 ID 행을 가로채지 않게)하고 한 행은 한 번만 쓴다."""
    used: set[int] = set()
    matched: dict[int, _Match] = {}
    for by_id in (True, False):
        for index, account in enumerate(accounts):
            if index in matched:
                continue
            match = _find_tier(statements, account, by_id, used)
            if match is not None:
                matched[index] = match
                used.add(id(match[0]))
    return [matched[index] for index in sorted(matched)]


def _amount(row: _Row, absolute: bool = False) -> int | None:
    value = parse_amount(row.get("thstrm_amount"))
    return abs(value) if absolute and value is not None else value


def _sum_group(d: _Draft, name: str, matches: list[_Match]) -> int | None:
    """매칭 행 합계. 한 행이라도 값이 비면 합계를 알 수 없으므로 None."""
    values = [_amount(row) for row, _ in matches]
    total = sum(v for v in values if v is not None) if all(v is not None for v in values) else None
    d.put(name, total, "+".join(source for _, source in matches))
    return total


# ── 영역별 정규화 ──────────────────────────────────────────────────────


def _equity_minus_nci(d: _Draft, statements: _Statements) -> _Match | None:
    """지배지분 소계가 없는 연결 BS: 자본총계 − 비지배지분(둘 다 값이 있을 때). 가상 행으로 반환해 출처·플래그를 남긴다."""
    total, nci = _find(statements, _OFS_EQUITY), _find(statements, _NONCONTROLLING)
    if total is None or nci is None:
        return None
    total_value, nci_value = _amount(total[0]), _amount(nci[0])
    if total_value is None or nci_value is None:
        return None
    d.flag("지배지분=자본총계−비지배지분")
    return {"thstrm_amount": str(total_value - nci_value)}, f"{total[1]}-{nci[1]}"


def _apply_financials(d: _Draft, statements: _Statements, fs_div: str | None) -> None:
    ofs = fs_div == "OFS"
    if ofs:
        d.flag("별도재무제표")  # 비지배지분 구분이 없어 당기순이익·자본총계를 지배주주 값으로 사용
    singles = (
        ("controlling_net_income", _OFS_NET_INCOME if ofs else _NET_INCOME, False),
        ("controlling_equity", _OFS_EQUITY if ofs else _EQUITY, False),
        ("eps", _EPS, False),
        ("operating_cf", _OPERATING_CF, False),
        ("capex", _CAPEX, True),
    )
    for name, account, absolute in singles:
        match = _find(statements, account)
        if match is None and name == "controlling_equity" and not ofs:
            match = _equity_minus_nci(d, statements)
        if match is None:
            d.unmatched(name)
        else:
            d.put(name, _amount(match[0], absolute), match[1])

    for name, account in (("buyback_amount", _BUYBACK), ("treasury_disposal_amount", _DISPOSAL)):
        match = _find(statements, account)
        if match is None:
            d.values[name] = 0  # 현금흐름표에 행 자체가 없으면 거래 없음(플래그 없음)
        else:
            row = match[0]
            if _compact(row.get("thstrm_amount")) in (_DASH, ""):  # 자사주 행의 '-'·빈 값 = 거래 없음(0, 플래그 없음)
                d.values[name] = 0
                d.sources[name] = match[1]
            else:
                d.put(name, _amount(row, absolute=True), match[1])

    borrowing_matches = _match_group(statements, _BORROWINGS)
    borrowings: int | None = 0  # 차입금 계정이 하나도 없으면 무차입
    if borrowing_matches:
        borrowings = _sum_group(d, "total_borrowings", borrowing_matches)
    else:
        d.values["total_borrowings"] = 0

    cash_matches = _match_group(statements, _CASH)
    cash: int | None = None
    if cash_matches:
        cash = _sum_group(d, "cash_and_short_term", cash_matches)
    else:
        d.values["cash_and_short_term"] = None
        d.flag("현금 계정 미매칭")
    d.values["net_debt"] = None if borrowings is None or cash is None else borrowings - cash


def _dividend_value(row: _Row) -> int | None:
    """배당 보고서(000)의 당기값. '-'는 무배당 = 0(spec §8)."""
    raw = row.get("thstrm")
    return 0 if _compact(raw) == _DASH else parse_amount(raw)


def _first(rows: list[_Row], predicate: Callable[[str, _Row], bool]) -> _Row | None:
    return next((row for row in rows if predicate(_compact(row.get("se")), row)), None)


def _apply_dividends(d: _Draft, rows: list[_Row] | None, statements: _Statements | None) -> None:
    if rows is None:  # 배당 보고서 013/없음 → 결측(무배당 0과 구분)
        d.flag("배당사항 없음")
        return

    dps_rows = [row for row in rows if _compact(row.get("se")) == "주당현금배당금(원)"]
    dps = next((row for row in dps_rows if _compact(row.get("stock_knd")) in ("보통주", "보통주식")), None)
    if dps is None:
        dps = next((row for row in dps_rows if _compact(row.get("stock_knd")) in (_DASH, "")), None)
    if dps is None:
        d.unmatched("dps")
    else:
        d.put("dps", _dividend_value(dps), _compact(dps.get("se")))

    total = _first(rows, lambda se, _: se == "현금배당금총액(백만원)")
    paid = _find(statements, _DIVIDENDS_PAID) if total is None and statements is not None else None
    if total is not None:
        value = _dividend_value(total)
        d.put("total_cash_dividends", None if value is None else value * _DIVIDEND_UNIT, _compact(total.get("se")))
    elif paid is not None:  # 라벨 미매칭 → 현금흐름표 배당금 지급액(현금 지급 기준이라 시점이 다름)
        d.put("total_cash_dividends", _amount(paid[0], absolute=True), paid[1])
        d.flag("배당총액=현금흐름표 지급액")
    else:
        d.unmatched("total_cash_dividends")

    ratio = _first(rows, lambda se, _: "현금배당성향" in se)
    if ratio is None:
        d.unmatched("reported_payout_ratio")
    else:  # 대조용. '-'(무배당·적자)는 None, 플래그 없음
        d.values["reported_payout_ratio"] = _parse_float(ratio.get("thstrm"))
        d.sources["reported_payout_ratio"] = _compact(ratio.get("se"))


def _apply_shares(d: _Draft, rows: list[_Row] | None) -> None:
    if rows is None:
        d.flag("주식총수 없음")
        return
    row = _first(rows, lambda se, _: se == "합계") or _first(rows, lambda se, _: se == "보통주")
    if row is None:
        d.unmatched("issued_shares", "treasury_shares")
        return
    se = _compact(row.get("se"))
    d.put("issued_shares", parse_amount(row.get("istc_totqy")), se)  # 발행주식총수는 0일 수 없으므로 '-'는 결측
    treasury = row.get("tesstk_co")
    # 000 보고서의 '-' = 자기주식 없음. 단 발행주식총수도 비어 있으면(모든 칸 '-') 결측
    no_treasury = _compact(treasury) == _DASH and parse_amount(row.get("istc_totqy")) is not None
    d.put("treasury_shares", 0 if no_treasury else parse_amount(treasury), se)


def _settlement_date(d: _Draft, *row_groups: list[_Row] | None) -> date | None:
    """주식총수 → 배당사항 순으로 첫 유효 stlm_dt."""
    for rows in row_groups:
        for row in rows or []:
            stlm_dt = _parse_date(row.get("stlm_dt"))
            if stlm_dt is not None:
                if stlm_dt.month != 12:
                    d.flag(f"비12월결산({stlm_dt.month}월)")
                return stlm_dt
    d.flag("결산일 미상")
    return None


def _ok_rows(response: DartResponse | None) -> list[_Row] | None:
    return response.rows if response is not None and response.status == _STATUS_OK else None


def normalize_year(
        fiscal_year: int,
        financials: DartResponse | None,
        fs_div: str | None,
        dividends: DartResponse | None,
        shares: DartResponse | None,
) -> NormalizedYear:
    """한 사업연도의 원본 3종(000만 유효, 013/None은 없음) → 정규화 값. 순수 함수."""
    fs_rows, dividend_rows, share_rows = _ok_rows(financials), _ok_rows(dividends), _ok_rows(shares)
    d = _Draft()
    statements: _Statements | None = None
    if fs_rows is None:
        fs_div = None
        d.flag("재무제표 없음")
    else:
        statements = _by_statement(fs_rows)
        _apply_financials(d, statements, fs_div)
    _apply_dividends(d, dividend_rows, statements)
    _apply_shares(d, share_rows)
    stlm_dt = _settlement_date(d, share_rows, dividend_rows)

    foreign = sorted({str(row["currency"]) for row in fs_rows or [] if row.get("currency") not in (None, "", "KRW")})
    if foreign:  # 원화 외 통화는 그 해 금액 제외(spec §8)
        d.flag(f"비원화({','.join(foreign)})")
        for name in _MONETARY_FIELDS:
            d.values[name] = None

    rcept_no = next((str(row["rcept_no"]) for rows in (fs_rows, dividend_rows, share_rows) for row in rows or [] if row.get("rcept_no")), None)
    if rcept_no:
        d.sources["rcept_no"] = rcept_no

    return NormalizedYear(
        fiscal_year=fiscal_year,
        stlm_dt=stlm_dt,
        fs_div=fs_div,
        controlling_net_income=d.amount("controlling_net_income"),
        controlling_equity=d.amount("controlling_equity"),
        total_cash_dividends=d.amount("total_cash_dividends"),
        operating_cf=d.amount("operating_cf"),
        capex=d.amount("capex"),
        buyback_amount=d.amount("buyback_amount"),
        treasury_disposal_amount=d.amount("treasury_disposal_amount"),
        total_borrowings=d.amount("total_borrowings"),
        cash_and_short_term=d.amount("cash_and_short_term"),
        net_debt=d.amount("net_debt"),
        stock_comp_expense=None,
        eps=d.number("eps"),
        dps=d.number("dps"),
        issued_shares=d.count("issued_shares"),
        treasury_shares=d.count("treasury_shares"),
        reported_payout_ratio=d.number("reported_payout_ratio"),
        source_accounts=d.sources,
        flags=d.flags,
    )


def _normalize_reports(reports: list[DartRawReport]) -> list[NormalizedYear]:
    """회사 원본 전체 → 사업연도별 정규화. 재무제표는 CFS(000) 우선·없으면 OFS(000). 000 원본이 하나도 없는 해는 건너뜀."""
    by_year: dict[int, dict[tuple[str, str], DartResponse]] = defaultdict(dict)
    for report in reports:
        if report.reprt_code == REPRT_ANNUAL:
            by_year[report.bsns_year][(report.endpoint, report.fs_div)] = DartResponse(report.status, "", report.payload)

    years: list[NormalizedYear] = []
    for year in sorted(by_year):
        responses = by_year[year]
        fs_div = next((fs for fs in _FS_DIVS if _ok_rows(responses.get((ENDPOINT_FINANCIALS, fs))) is not None), None)
        financials = responses.get((ENDPOINT_FINANCIALS, fs_div)) if fs_div else None
        dividends = responses.get((ENDPOINT_DIVIDENDS, ""))
        shares = responses.get((ENDPOINT_SHARES, ""))
        if all(_ok_rows(res) is None for res in (financials, dividends, shares)):
            continue
        years.append(normalize_year(year, financials, fs_div, dividends, shares))
    return years


class DartFinancialNormalizer:
    """`dart_raw_reports` → `stock_annual_financials` 재정규화 (DART 재무 API 미호출, stock_codes 지정 시 corp_code 매핑만 DART 사용)."""

    def __init__(self, database: Database, client: DartFinancialClient) -> None:
        self._database = database
        self._client = client

    def normalize(self, stock_codes: list[str] | None = None) -> NormalizeResult:
        """stock_codes 미지정 시 원본이 있는 회사 전체(DART 호출 없음). 지정 시 `client.corp_code_of`로 매핑(corpCode.xml 다운로드 가능).

        회사마다 독립 session_scope로 커밋.
        """
        unmapped = 0
        if stock_codes is None:
            with self._database.session_scope() as session:
                pairs = DartRawReportRepository(session).find_corp_stock_pairs()
        else:
            pairs = []
            for stock_code in stock_codes:
                corp_code = self._client.corp_code_of(stock_code)
                if corp_code is None:
                    unmapped += 1
                    continue
                pairs.append((corp_code, stock_code))

        now = datetime.now(UTC)
        companies = years_written = no_ticker = failed = 0
        for corp_code, stock_code in pairs:
            try:
                written = self._normalize_company(corp_code, stock_code, now)
            except Exception:
                logger.exception("DART 정규화 실패 건너뜀 corp=%s stock=%s", corp_code, stock_code)
                failed += 1
                continue
            if written is None:
                no_ticker += 1
                continue
            companies += 1
            years_written += written
        return NormalizeResult(companies, years_written, unmapped, no_ticker, failed)

    def _normalize_company(self, corp_code: str, stock_code: str, now: datetime) -> int | None:
        """회사 1개 정규화·UPSERT 후 행 수. tickers 미등록이면 None."""
        with self._database.session_scope() as session:
            ticker = TickerRepository(session).find_by_ticker(stock_code)
            if ticker is None:
                logger.info("DART 정규화: tickers 미등록 종목 건너뜀 stock=%s", stock_code)
                return None
            years = _normalize_reports(DartRawReportRepository(session).find_by_corp(corp_code))
            entities = [StockAnnualFinancial(ticker_id=ticker.id, normalized_at=now, **asdict(year)) for year in years]
            StockAnnualFinancialRepository(session).bulk_upsert(entities)
            return len(entities)
