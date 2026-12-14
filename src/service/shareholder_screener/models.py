"""주주환원 스크리너 불변 데이터 모델 (spec §8~§11)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Literal

METRIC_KEYS: tuple[str, ...] = (
    "dps_decline_count",
    "dps_cagr",
    "net_income_cagr",
    "eps_cagr",
    "eps_decline_count",
    "share_count_change_5y",
    "float_share_change_5y",
    "roe_avg_5y",
    "payout_ratio",
    "payout_ratio_5y",
    "fcf",
    "return_to_fcf_5y",
    "net_debt_change_5y",
    "net_debt_change_to_equity",
    "shareholder_return_ratio",
    "shareholder_return_ratio_5y",
    "shareholder_yield",
    "per",
    "pbr",
    "per_5y_avg",
    "per_vs_5y_avg",
    "sbc_to_buyback",
)

CRITERIA_ORDER: tuple[str, ...] = (
    "dps_decline_years_max",
    "earnings_cagr_min",
    "share_count_change_5y_max",
    "roe_avg_5y_min",
    "payout_ratio_range",
    "return_to_fcf_5y_max",
    "min_market_cap",
)


@dataclass(frozen=True)
class AnnualRecord:
    """연도별 as-reported 값. 금액은 원, 결측은 None."""

    fiscal_year: int
    stlm_dt: date | None
    fs_div: str | None
    controlling_net_income: float | None
    controlling_equity: float | None
    eps: float | None
    dps: float | None
    total_cash_dividends: float | None
    issued_shares: float | None
    treasury_shares: float | None
    operating_cf: float | None
    capex: float | None
    buyback_amount: float | None
    treasury_disposal_amount: float | None
    net_debt: float | None
    reported_payout_ratio: float | None
    stock_comp_expense: float | None
    fy_close: float | None
    flags: tuple[str, ...]
    source_accounts: Mapping[str, str]


@dataclass(frozen=True)
class CompanyData:
    code: str
    name: str
    sector: str | None
    is_financial: bool
    is_reit: bool
    records: tuple[AnnualRecord, ...]
    price_factors: Mapping[int, float | None]  # fiscal_year -> adj_close/close


@dataclass(frozen=True)
class MarketSnapshot:
    close: float
    market_cap: float
    as_of: date


@dataclass(frozen=True)
class AdjustedYear:
    record: AnnualRecord
    g: float
    eps: float | None
    dps: float | None
    issued_shares: float | None
    treasury_shares: float | None


class MetricStatus(str, Enum):
    OK = "ok"
    MISSING = "missing"
    UNCOMPUTABLE = "uncomputable"


@dataclass(frozen=True)
class MetricValue:
    value: float | None
    status: MetricStatus
    note: str | None = None


MetricSet = dict[str, MetricValue]

Classification = Literal["통과", "탈락", "데이터 부족"]


@dataclass(frozen=True)
class CriterionOutcome:
    status: Literal["통과", "탈락", "미적용", "데이터 부족"]
    reason: str | None


@dataclass(frozen=True)
class CompanyResult:
    company: CompanyData
    adjusted: Mapping[int, AdjustedYear]
    latest_year: int | None
    metrics: MetricSet
    outcomes: Mapping[str, CriterionOutcome]
    classification: Classification
    reason_text: str
    score: float | None
    flags: tuple[str, ...]
    market_cap: float | None = None


@dataclass(frozen=True)
class ScreenResult:
    rows: tuple[CompanyResult, ...]
    as_of_year: int
    years: int
    snapshot_date: date | None = None
