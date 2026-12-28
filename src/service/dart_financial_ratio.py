"""DART 사업보고서 재무제표 원본 → `stock_financial_ratios` 값 계산 (순수 함수).

정의는 기존 KIS 값과 표본 대조해 맞췄다(SOT/decisions.md 2026-12-28).
- ROE = 지배주주 순이익 / 기초·기말 평균 지배지분. 기초·기말 중 하나라도 0 이하(자본잠식)면 비운다.
- 부채비율 = 부채총계 / 자본총계. 자본총계가 0 이하면 비운다(KIS의 0은 우량으로 오해된다).
- 유보비율 = (자본잉여금 + 이익잉여금) / 자본금. 자본잉여금 합계 계정이 없으면 비운다(주식발행초과금만으로 추정하지 않는다).
- 증가율 = 같은 보고서의 당기 / 전기(재작성 반영). 이익은 당기나 전기가 0 이하면 KIS처럼 0.
- EPS·SPS = 지배주주 순이익·매출 / 기초·기말 평균 발행주식총수(우선주·자사주 포함). KIS는 연중 가중평균을 쓰지만 DART 캐시에 없어,
  주식수가 1년 새 2% 넘게 변했거나 전년 주식수를 모르면 비운다.
- BPS = 지배지분 / (발행주식총수 − 자기주식).
"""

from collections.abc import Callable
from dataclasses import dataclass

from src.service.dart_financial_normalizer import (
    _BS,
    _EQUITY,
    _NET_INCOME,
    _NONCONTROLLING,
    _OFS_EQUITY,
    _Account,
    _by_statement,
    _find,
    _Statements,
    parse_amount,
)
from src.service.dart_income_statement import _ACCOUNTS as _INCOME_ACCOUNTS

RATIO_COLUMNS = ("roe", "debt_ratio", "reserve_rate", "revenue_growth", "op_growth", "net_growth", "eps", "bps", "sps")
MAX_SHARE_CHANGE = 0.02

_KRW = "KRW"
_REVENUE, _OPERATING, _TOTAL_NET = (_INCOME_ACCOUNTS[c] for c in ("sale_account", "bsop_prti", "thtr_ntin"))
_LIABILITIES = _Account(_BS, ("ifrs-full_Liabilities",), (r"^부채총계$",))
_CAPITAL = _Account(_BS, ("ifrs-full_IssuedCapital",), (r"^자본금$",))
_CAPITAL_SURPLUS = _Account(_BS, ("dart_CapitalSurplus",), (r"^자본잉여금$",))
_RETAINED = _Account(_BS, ("ifrs-full_RetainedEarnings",), (r"^이익잉여금(\(결손금\))?$", r"^결손금$"))


@dataclass(frozen=True)
class ShareCounts:
    """사업연도 말 발행주식총수·자기주식수(우선주 포함). 모르면 None."""

    issued: int | None = None
    treasury: int | None = None


@dataclass(frozen=True)
class RatioValues:
    values: dict[str, float | None]  # RATIO_COLUMNS 전부. 계산 불가는 None
    blanks: dict[str, str]           # 비운 컬럼 → 이유

    @property
    def is_empty(self) -> bool:
        return all(v is None for v in self.values.values())


class _BlankError(Exception):
    """계산할 수 없음 — 메시지는 비운 이유."""


@dataclass(frozen=True)
class _Pair:
    """한 계정의 당기·전기 금액(원)."""

    current: int | None
    prior: int | None

    def need(self, label: str) -> int:
        if self.current is None:
            raise _BlankError(f"{label} 없음")
        return self.current

    def need_prior(self, label: str) -> int:
        if self.prior is None:
            raise _BlankError(f"전기 {label} 없음")
        return self.prior


_MISSING = _Pair(None, None)


def _pair(statements: _Statements, account: _Account) -> _Pair:
    match = _find(statements, account)
    return _MISSING if match is None else _Pair(parse_amount(match[0].get("thstrm_amount")), parse_amount(match[0].get("frmtrm_amount")))


def _controlling(statements: _Statements, fs_div: str) -> tuple[_Pair, _Pair]:
    """(지배주주 순이익, 지배지분). 별도재무제표이거나 비지배지분 계정이 아예 없으면 전체 값이 곧 지배주주 값이다."""
    total_income, total_equity = _pair(statements, _TOTAL_NET), _pair(statements, _OFS_EQUITY)
    if fs_div == "OFS":
        return total_income, total_equity
    income, equity = _pair(statements, _NET_INCOME), _pair(statements, _EQUITY)
    has_minority = _find(statements, _NONCONTROLLING) is not None
    minority = _pair(statements, _NONCONTROLLING) if has_minority else _Pair(0, 0)
    if equity == _MISSING:
        equity = _Pair(_minus(total_equity.current, minority.current), _minus(total_equity.prior, minority.prior))
    if income == _MISSING and not has_minority:
        income = total_income
    return income, equity


def _minus(a: int | None, b: int | None) -> int | None:
    return None if a is None or b is None else a - b


def _growth(pair: _Pair, label: str, loss_as_zero: bool) -> float:
    current, prior = pair.need(label), pair.need_prior(label)
    if loss_as_zero and (current <= 0 or prior <= 0):
        return 0.0
    if prior <= 0:
        raise _BlankError(f"전기 {label} 0 이하")
    return (current / prior - 1) * 100


def _average_shares(shares: ShareCounts, prior: ShareCounts) -> float:
    if not shares.issued:
        raise _BlankError("당년 주식수 없음")
    if not prior.issued:
        raise _BlankError("전년 주식수 없음")
    if abs(shares.issued / prior.issued - 1) > MAX_SHARE_CHANGE:
        raise _BlankError(f"주식수 {MAX_SHARE_CHANGE:.0%} 초과 변동")
    return (shares.issued + prior.issued) / 2


def ratio_values(rows: list[dict], fs_div: str, shares: ShareCounts, prior_shares: ShareCounts) -> RatioValues:
    """사업보고서 재무제표 행 → 재무비율. 원화가 아니면 전부 비운다."""
    if any((row.get("currency") or _KRW) != _KRW for row in rows):
        return RatioValues(dict.fromkeys(RATIO_COLUMNS), dict.fromkeys(RATIO_COLUMNS, "원화 외 통화"))
    statements = _by_statement(rows)
    revenue = _pair(statements, _REVENUE)
    income, equity = _controlling(statements, fs_div)

    def roe() -> float:
        end, start = equity.need("지배지분"), equity.need_prior("지배지분")
        if end <= 0 or start <= 0:
            raise _BlankError("자본잠식")
        return income.need("지배주주 순이익") / ((end + start) / 2) * 100

    def debt_ratio() -> float:
        total = _pair(statements, _OFS_EQUITY).need("자본총계")
        if total <= 0:
            raise _BlankError("자본잠식")
        return _pair(statements, _LIABILITIES).need("부채총계") / total * 100

    def reserve_rate() -> float:
        capital = _pair(statements, _CAPITAL).need("자본금")
        if capital <= 0:
            raise _BlankError("자본금 0 이하")
        return (_pair(statements, _CAPITAL_SURPLUS).need("자본잉여금") + _pair(statements, _RETAINED).need("이익잉여금")) / capital * 100

    def bps() -> float:
        if not shares.issued:
            raise _BlankError("당년 주식수 없음")
        if shares.treasury is None or shares.treasury >= shares.issued:
            raise _BlankError("자기주식수 없음")
        return equity.need("지배지분") / (shares.issued - shares.treasury)

    formulas: dict[str, Callable[[], float]] = {
        "roe": roe,
        "debt_ratio": debt_ratio,
        "reserve_rate": reserve_rate,
        "revenue_growth": lambda: _growth(revenue, "매출", loss_as_zero=False),
        "op_growth": lambda: _growth(_pair(statements, _OPERATING), "영업이익", loss_as_zero=True),
        "net_growth": lambda: _growth(_pair(statements, _TOTAL_NET), "순이익", loss_as_zero=True),
        "eps": lambda: income.need("지배주주 순이익") / _average_shares(shares, prior_shares),
        "bps": bps,
        "sps": lambda: revenue.need("매출") / _average_shares(shares, prior_shares),
    }
    values: dict[str, float | None] = {}
    blanks: dict[str, str] = {}
    for column, formula in formulas.items():
        try:
            values[column] = round(formula(), 0 if column in ("eps", "bps", "sps") else 2)
        except _BlankError as e:
            values[column] = None
            blanks[column] = str(e)
    return RatioValues(values, blanks)
