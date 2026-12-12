"""필터 판정 (spec §11.2~§11.3) — 지표를 기준별 통과/탈락/미적용/데이터 부족으로 변환하고 사유 문자열을 만든다."""

from collections.abc import Callable

from src.service.shareholder_screener.config import ScreenerConfig
from src.service.shareholder_screener.models import (
    CRITERIA_ORDER,
    Classification,
    CompanyData,
    CriterionOutcome,
    MarketSnapshot,
    MetricSet,
    MetricStatus,
    MetricValue,
)

__all__ = ["CRITERIA_LABELS", "CRITERIA_ORDER", "METRIC_LABELS", "evaluate"]

CRITERIA_LABELS: dict[str, str] = {
    "dps_decline_years_max": "DPS 감소",
    "earnings_cagr_min": "이익 성장",
    "share_count_change_5y_max": "주식수 변화",
    "roe_avg_5y_min": "ROE",
    "payout_ratio_range": "배당성향",
    "return_to_fcf_5y_max": "환원/FCF",
    "min_market_cap": "시가총액",
}

METRIC_LABELS: dict[str, str] = {
    "dps_decline_count": "DPS 감소",
    "net_income_cagr": "순이익 CAGR",
    "eps_cagr": "EPS CAGR",
    "share_count_change_5y": "주식수 변화율",
    "roe_avg_5y": "ROE",
    "payout_ratio": "배당성향",
    "return_to_fcf_5y": "환원/FCF",
}

NO_RECORDS_REASON = "재무 데이터 없음"
_MARKET_CAP_MISSING = "시가총액 데이터 없음"
_SHARE_CHANGE_TOLERANCE = 0.001  # 보정 주식수(원값 ÷ g)는 수정주가 반올림 노이즈(무상증자만 있어도 +8e-6 등)가 섞여 0.1%까지 허용

Check = Callable[[float], bool]
FailText = Callable[[float], str]


def _judge(key: str, mv: MetricValue | None, ok: Check, fail_text: FailText, policy: str) -> CriterionOutcome:
    """단일 지표 판정. 지표가 없거나 값이 None이면 MISSING으로 본다."""
    if mv is None or mv.status is MetricStatus.MISSING or (mv.status is MetricStatus.OK and mv.value is None):
        return CriterionOutcome("데이터 부족", f"{METRIC_LABELS[key]} 데이터 없음")
    if mv.status is MetricStatus.UNCOMPUTABLE or mv.value is None:
        if policy == "skip":
            return CriterionOutcome("미적용", None)
        return CriterionOutcome("탈락", f"{METRIC_LABELS[key]} 계산 불가({mv.note})")
    if ok(mv.value):
        return CriterionOutcome("통과", None)
    return CriterionOutcome("탈락", fail_text(mv.value))


def _combine(parts: list[CriterionOutcome]) -> CriterionOutcome:
    """데이터 부족 > 탈락 > 통과 > 미적용 순으로 합치고, 사유는 문제 있는 부분만 순서대로 잇는다."""
    reasons = "; ".join(p.reason for p in parts if p.status in ("탈락", "데이터 부족") and p.reason)
    for status in ("데이터 부족", "탈락", "통과"):
        if any(p.status == status for p in parts):
            return CriterionOutcome(status, reasons or None)  # type: ignore[arg-type]
    return CriterionOutcome("미적용", None)


def _value(cfg: ScreenerConfig, name: str) -> float | int | list[float]:
    v = cfg.criteria[name].value
    if v is None:
        raise ValueError(f"기준 {name}이(가) 켜져 있지만 value가 없습니다")
    return v


def _scalar(cfg: ScreenerConfig, name: str) -> float:
    v = _value(cfg, name)
    if isinstance(v, list):
        raise ValueError(f"기준 {name}의 value는 단일 숫자여야 합니다")
    return float(v)


def _evaluate_criterion(name: str, metrics: MetricSet, snapshot: MarketSnapshot | None, cfg: ScreenerConfig) -> CriterionOutcome:
    p = cfg.uncomputable_policy
    if name == "payout_ratio_range":
        rng = _value(cfg, name)
        if not isinstance(rng, list) or len(rng) != 2:
            raise ValueError("payout_ratio_range는 [하한, 상한] 두 값이어야 합니다")
        lo, hi = rng
        return _judge("payout_ratio", metrics.get("payout_ratio"), lambda x: lo <= x <= hi, lambda x: f"배당성향 {x:.1%}", p)
    v = _scalar(cfg, name)
    if name == "min_market_cap":
        if snapshot is None:
            return CriterionOutcome("데이터 부족", _MARKET_CAP_MISSING)
        if snapshot.market_cap >= v:
            return CriterionOutcome("통과", None)
        return CriterionOutcome("탈락", f"시가총액 {snapshot.market_cap / 1e8:,.0f}억")
    if name == "dps_decline_years_max":
        return _judge("dps_decline_count", metrics.get("dps_decline_count"), lambda x: x <= v, lambda x: f"DPS 감소 {int(x)}회", p)
    if name == "earnings_cagr_min":
        return _combine(
            [
                _judge("net_income_cagr", metrics.get("net_income_cagr"), lambda x: x >= v, lambda x: f"순이익 CAGR {x:.1%}", p),
                _judge("eps_cagr", metrics.get("eps_cagr"), lambda x: x >= v, lambda x: f"EPS CAGR {x:.1%}", p),
            ]
        )
    if name == "share_count_change_5y_max":
        return _judge("share_count_change_5y", metrics.get("share_count_change_5y"), lambda x: x <= v + _SHARE_CHANGE_TOLERANCE, lambda x: f"주식수 {x:+.1%}", p)
    if name == "roe_avg_5y_min":
        return _judge("roe_avg_5y", metrics.get("roe_avg_5y"), lambda x: x >= v, lambda x: f"ROE {x:.1%}", p)
    if name == "return_to_fcf_5y_max":
        return _judge("return_to_fcf_5y", metrics.get("return_to_fcf_5y"), lambda x: x <= v, lambda x: f"환원/FCF {x:.2f}", p)
    raise ValueError(f"알 수 없는 기준: {name}")


def evaluate(
    company: CompanyData, metrics: MetricSet, snapshot: MarketSnapshot | None, cfg: ScreenerConfig
) -> tuple[dict[str, CriterionOutcome], Classification, str]:
    """기준별 판정, 종합 분류, 사유 문자열(CRITERIA_ORDER 순 "; " 연결)을 돌려준다."""
    no_records = not company.records
    outcomes: dict[str, CriterionOutcome] = {}
    for name in CRITERIA_ORDER:
        entry = cfg.criteria.get(name)
        if entry is None or not entry.enabled:
            outcomes[name] = CriterionOutcome("미적용", None)
        elif name == "return_to_fcf_5y_max" and company.is_financial:
            outcomes[name] = CriterionOutcome("미적용", None)
        elif no_records:
            _value(cfg, name)  # 설정 오류는 데이터 유무와 무관하게 드러낸다
            outcomes[name] = CriterionOutcome("데이터 부족", NO_RECORDS_REASON)
        else:
            outcomes[name] = _evaluate_criterion(name, metrics, snapshot, cfg)

    statuses = {o.status for o in outcomes.values()}
    classification: Classification = "데이터 부족" if "데이터 부족" in statuses else "탈락" if "탈락" in statuses else "통과"
    if no_records and classification == "데이터 부족":
        return outcomes, classification, NO_RECORDS_REASON
    reason = "; ".join(o.reason for n in CRITERIA_ORDER if (o := outcomes[n]).status in ("탈락", "데이터 부족") and o.reason)
    return outcomes, classification, reason
