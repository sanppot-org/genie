from datetime import date

import pytest

from src.service.shareholder_screener.config import load_config
from src.service.shareholder_screener.criteria import evaluate
from src.service.shareholder_screener.models import CRITERIA_ORDER, METRIC_KEYS, AnnualRecord, CompanyData, MarketSnapshot, MetricSet, MetricStatus, MetricValue

CFG = load_config(None)
SNAP = MarketSnapshot(close=15000.0, market_cap=3.0e11, as_of=date(2026, 12, 11))
PASSING: dict[str, float] = {
    "dps_decline_count": 0.0, "net_income_cagr": 0.10, "eps_cagr": 0.10, "share_count_change_5y": -0.01,
    "roe_avg_5y": 0.15, "payout_ratio": 0.30, "return_to_fcf_5y": 0.5,
}


def m(**kw: float | MetricValue | None) -> MetricSet:
    """통과 기본값 위에 덮어쓴다. None은 MISSING, MetricValue는 그대로."""
    vals: dict[str, float | MetricValue | None] = {**PASSING, **kw}
    out: MetricSet = {k: MetricValue(None, MetricStatus.MISSING) for k in METRIC_KEYS}
    for k, v in vals.items():
        if isinstance(v, MetricValue):
            out[k] = v
        elif v is not None:
            out[k] = MetricValue(v, MetricStatus.OK)
    return out


def co(records: bool = True, financial: bool = False) -> CompanyData:
    rec = AnnualRecord(
        fiscal_year=2025, stlm_dt=date(2025, 12, 31), fs_div="CFS", controlling_net_income=None, controlling_equity=None, eps=None, dps=None, total_cash_dividends=None,
        issued_shares=None, treasury_shares=None, operating_cf=None, capex=None, buyback_amount=None, treasury_disposal_amount=None, net_debt=None,
        reported_payout_ratio=None, stock_comp_expense=None, fy_close=None, flags=(), source_accounts={},
    )
    recs = (rec,) if records else ()
    return CompanyData(code="000000", name="t", sector=None, is_financial=financial, is_reit=False, records=recs, price_factors={})


def unc(note: str) -> MetricValue:
    return MetricValue(None, MetricStatus.UNCOMPUTABLE, note)


def _with_cap(cfg, value):
    entry = cfg.criteria["min_market_cap"].model_copy(update={"enabled": True, "value": value})
    return cfg.model_copy(update={"criteria": {**cfg.criteria, "min_market_cap": entry}})


def test_all_pass():
    outcomes, cls, reason = evaluate(co(), m(), SNAP, CFG)
    assert cls == "통과" and reason == ""
    assert set(outcomes) == set(CRITERIA_ORDER)
    assert outcomes["min_market_cap"].status == "미적용"


def test_reason_string_lists_failures_in_order_with_fixed_formats():
    _, cls, reason = evaluate(co(), m(dps_decline_count=3.0, roe_avg_5y=0.078, share_count_change_5y=0.05, payout_ratio=0.7, return_to_fcf_5y=1.234), SNAP, CFG)
    assert cls == "탈락"
    assert reason == "DPS 감소 3회; 주식수 +5.0%; ROE 7.8%; 배당성향 70.0%; 환원/FCF 1.23"


def test_boundaries_inclusive():
    _, cls, _ = evaluate(
        co(), m(dps_decline_count=1.0, net_income_cagr=0.05, eps_cagr=0.05, share_count_change_5y=0.0, roe_avg_5y=0.10, payout_ratio=0.60, return_to_fcf_5y=1.0), SNAP, CFG
    )
    assert cls == "통과"


def test_share_count_tolerates_split_adjust_rounding_noise():
    assert evaluate(co(), m(share_count_change_5y=0.0008), SNAP, CFG)[1] == "통과"
    _, cls, reason = evaluate(co(), m(share_count_change_5y=0.0011), SNAP, CFG)
    assert cls == "탈락" and reason == "주식수 +0.1%"


def test_data_insufficient_wins_over_fail():
    outcomes, cls, reason = evaluate(co(), m(dps_decline_count=None, roe_avg_5y=0.078), SNAP, CFG)
    assert cls == "데이터 부족" and outcomes["roe_avg_5y_min"].status == "탈락"
    assert reason == "DPS 감소 데이터 없음; ROE 7.8%"


def test_earnings_combines_both_metrics_in_order():
    _, cls, reason = evaluate(co(), m(net_income_cagr=0.03, eps_cagr=unc("적자")), SNAP, CFG)
    assert cls == "탈락" and reason == "순이익 CAGR 3.0%; EPS CAGR 계산 불가(적자)"
    # MISSING이 UNCOMPUTABLE보다 우선
    o, cls, reason = evaluate(co(), m(net_income_cagr=None, eps_cagr=unc("적자")), SNAP, CFG)
    assert o["earnings_cagr_min"].status == "데이터 부족" and reason == "순이익 CAGR 데이터 없음; EPS CAGR 계산 불가(적자)"


def test_uncomputable_skip_policy():
    cfg = CFG.model_copy(update={"uncomputable_policy": "skip"})
    o, cls, _ = evaluate(co(), m(net_income_cagr=unc("적자"), eps_cagr=unc("적자"), roe_avg_5y=unc("자본잠식")), SNAP, cfg)
    assert cls == "통과" and o["earnings_cagr_min"].status == "미적용" and o["roe_avg_5y_min"].status == "미적용"
    # 한쪽만 skip이면 나머지로 판정
    _, cls, reason = evaluate(co(), m(net_income_cagr=unc("적자"), eps_cagr=0.01), SNAP, cfg)
    assert cls == "탈락" and reason == "EPS CAGR 1.0%"
    o, _, _ = evaluate(co(), m(net_income_cagr=unc("적자")), SNAP, cfg)
    assert o["earnings_cagr_min"].status == "통과"


def test_financial_sector_skips_fcf_criterion():
    o, cls, _ = evaluate(co(financial=True), m(return_to_fcf_5y=unc("합 ≤ 0")), SNAP, CFG)
    assert o["return_to_fcf_5y_max"].status == "미적용" and o["return_to_fcf_5y_max"].reason is None and cls == "통과"


def test_no_records_is_data_insufficient():
    o, cls, reason = evaluate(co(records=False), m(), SNAP, CFG)
    assert cls == "데이터 부족" and reason == "재무 데이터 없음"
    assert o["dps_decline_years_max"].reason == "재무 데이터 없음" and o["min_market_cap"].status == "미적용"


def test_min_market_cap():
    cfg = _with_cap(CFG, 5e11)
    _, cls, reason = evaluate(co(), m(), SNAP, cfg)
    assert cls == "탈락" and reason == "시가총액 3,000억"
    _, cls, reason = evaluate(co(), m(), None, cfg)
    assert cls == "데이터 부족" and reason == "시가총액 데이터 없음"
    with pytest.raises(ValueError):
        evaluate(co(), m(), SNAP, _with_cap(CFG, None))


def test_absent_criterion_key_is_not_applied():
    cfg = CFG.model_copy(update={"criteria": {k: v for k, v in CFG.criteria.items() if k != "roe_avg_5y_min"}})
    o, cls, _ = evaluate(co(), m(roe_avg_5y=0.0), SNAP, cfg)
    assert o["roe_avg_5y_min"].status == "미적용" and cls == "통과"
