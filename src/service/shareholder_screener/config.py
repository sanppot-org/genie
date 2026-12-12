"""스크리너 설정 (spec §11.1) — YAML 로드 및 검증."""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator
import yaml

from src.service.shareholder_screener.models import CRITERIA_ORDER, METRIC_KEYS

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "default_config.yaml"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DartConfig(_Strict):
    daily_budget: int
    min_interval_sec: float


class CriterionConfig(_Strict):
    enabled: bool
    value: float | int | list[float] | None = None


class NetDebtConfig(_Strict):
    include_lease: bool = False


class FinancialSectorConfig(_Strict):
    sector_name_keywords: list[str]
    industry_code_prefixes: list[str]
    exclude_industry_codes: list[str]


class ScoringConfig(_Strict):
    weights: dict[str, float]

    @field_validator("weights")
    @classmethod
    def _known_metrics(cls, v: dict[str, float]) -> dict[str, float]:
        unknown = sorted(set(v) - set(METRIC_KEYS))
        if unknown:
            raise ValueError(f"알 수 없는 지표 키: {unknown}")
        return v


class ScreenerConfig(_Strict):
    years: int
    dart: DartConfig
    criteria: dict[str, CriterionConfig]
    uncomputable_policy: Literal["fail", "skip"]
    max_missing_years: int
    eps_vs_income_gap_flag: float
    split_detection_band: tuple[float, float]
    net_debt: NetDebtConfig
    financial_sector: FinancialSectorConfig
    financial_criteria: dict[str, Any]
    scoring: ScoringConfig

    @field_validator("criteria")
    @classmethod
    def _known_criteria(cls, v: dict[str, CriterionConfig]) -> dict[str, CriterionConfig]:
        unknown = sorted(set(v) - set(CRITERIA_ORDER))
        if unknown:
            raise ValueError(f"알 수 없는 기준 키: {unknown}")
        return v


def load_config(path: Path | None = None) -> ScreenerConfig:
    """path가 None이면 패키지 기본 설정(default_config.yaml)을 읽는다."""
    with (path or DEFAULT_CONFIG_PATH).open(encoding="utf-8") as f:
        return ScreenerConfig.model_validate(yaml.safe_load(f))
