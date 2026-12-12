import pytest

from src.service.shareholder_screener.adjust import adjust
from src.service.shareholder_screener.models import AnnualRecord, CompanyData

BAND = (0.67, 1.5)


def _rec(year: int, shares: float | None, eps: float | None = None, dps: float | None = None) -> AnnualRecord:
    return AnnualRecord(
        fiscal_year=year, stlm_dt=None, fs_div="CFS", controlling_net_income=None, controlling_equity=None, eps=eps, dps=dps,
        total_cash_dividends=None, issued_shares=shares, treasury_shares=None, operating_cf=None, capex=None, buyback_amount=None,
        treasury_disposal_amount=None, net_debt=None, reported_payout_ratio=None, stock_comp_expense=None, fy_close=None, flags=(), source_accounts={},
    )


def _co(records: list[AnnualRecord], factors: dict[int, float | None]) -> CompanyData:
    return CompanyData(code="000000", name="t", sector=None, is_financial=False, is_reit=False, records=tuple(records), price_factors=factors)


def test_samsung_style_50_to_1_split():
    co = _co([_rec(2017, 1.47e8, eps=40000, dps=1000), _rec(2018, 7.35e9, eps=900)], {2017: 0.02, 2018: 1.0})
    adj, flags = adjust(co, BAND)
    assert adj[2017].g == pytest.approx(0.02) and adj[2017].eps == pytest.approx(800)
    assert adj[2017].dps == pytest.approx(20) and adj[2017].issued_shares == pytest.approx(7.35e9)
    assert adj[2018].g == 1.0 and flags == []


def test_split_ratio_snapped_to_one_over_n():
    # 리노공업 5:1 — 수정주가 노이즈로 r=0.20023
    adj, flags = adjust(_co([_rec(2020, 1.0e7), _rec(2021, 5.0e7)], {2020: 0.20023, 2021: 1.0}), BAND)
    assert adj[2020].g == 0.2 and adj[2020].issued_shares == pytest.approx(5.0e7) and flags == []


def test_small_bonus_issue_matched_by_share_count():
    adj, flags = adjust(_co([_rec(2020, 1.0e7), _rec(2021, 1.3e7)], {2020: 0.77, 2021: 1.0}), BAND)
    assert adj[2020].g == pytest.approx(0.77) and flags == []


def test_rights_offering_not_adjusted():
    adj, flags = adjust(_co([_rec(2020, 1.0e7), _rec(2021, 1.2e7)], {2020: 0.95, 2021: 1.0}), BAND)
    assert adj[2020].g == 1.0 and adj[2020].issued_shares == 1.0e7 and flags == []


def test_missing_factor_keeps_neighbor_and_flags():
    co = _co([_rec(2015, 1.0e7), _rec(2016, 1.0e7), _rec(2017, 5.0e6), _rec(2018, 5.0e6)], {2015: 0.5, 2016: None, 2017: 0.5, 2018: 1.0})
    adj, flags = adjust(co, BAND)
    assert "분할 보정 불가(2016)" in flags
    # 2018→2017 구간에서 분할(r=0.5) 반영, 2016은 이웃 g 승계, 2015는 기준점(2017) 유지로 추가 이벤트 없음
    assert adj[2017].g == pytest.approx(0.5) and adj[2016].g == pytest.approx(0.5) and adj[2015].g == pytest.approx(0.5)


def test_split_ratio_mismatch_flagged():
    adj, flags = adjust(_co([_rec(2020, 1.0e7), _rec(2021, 1.0e7)], {2020: 0.5, 2021: 1.0}), BAND)
    assert "분할 비율 불일치(2020)" in flags and adj[2020].g == pytest.approx(0.5)


def test_uncertain_flag_and_flags_chronological_without_duplicates():
    # 2020: r=0.85 (밴드 안, 주식수 불변 → 불일치, 노이즈 아님) → 미반영+불확실 / 2019: r=0.5 (큰 변화, 주식수 불변 → 비율 불일치)
    co = _co([_rec(2019, 1.0e7), _rec(2020, 1.0e7), _rec(2021, 1.0e7)], {2019: 0.425, 2020: 0.85, 2021: 1.0})
    adj, flags = adjust(co, BAND)
    assert flags == ["분할 비율 불일치(2019)", "보정 판정 불확실(2020)"]
    assert adj[2020].g == 1.0 and adj[2019].g == pytest.approx(0.5)
