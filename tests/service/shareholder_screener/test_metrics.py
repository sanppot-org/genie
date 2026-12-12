from datetime import date

import pytest

from src.service.shareholder_screener.config import load_config
from src.service.shareholder_screener.metrics import METRIC_KEYS, cagr, compute_metrics, count_declines
from src.service.shareholder_screener.models import AdjustedYear, AnnualRecord, CompanyData, MarketSnapshot, MetricStatus, MetricValue

CFG = load_config(None)
SNAP = MarketSnapshot(close=15000.0, market_cap=900.0, as_of=date(2026, 12, 11))
OK, MISSING, UNCOMPUTABLE = MetricStatus.OK, MetricStatus.MISSING, MetricStatus.UNCOMPUTABLE

_BASE: dict[str, object] = {
    "fs_div": "CFS", "controlling_net_income": 10.0, "controlling_equity": 100.0, "eps": 1000.0, "dps": 300.0, "total_cash_dividends": 3.0,
    "issued_shares": 1000.0, "treasury_shares": 0.0, "operating_cf": 20.0, "capex": 5.0, "buyback_amount": 0.0, "treasury_disposal_amount": 0.0,
    "net_debt": 50.0, "reported_payout_ratio": None, "stock_comp_expense": None, "fy_close": 10000.0, "flags": (), "source_accounts": {},
}


def _company(years: dict[int, dict[str, object]], g: float = 1.0) -> tuple[CompanyData, dict[int, AdjustedYear]]:
    """연도별 덮어쓸 값만 받아 레코드를 합성. g는 전 연도 공통 보정 계수(원값 × g = 보정 주당값)."""
    records = [AnnualRecord(**{**_BASE, "fiscal_year": y, "stlm_dt": date(y, 12, 31), **kw}) for y, kw in sorted(years.items())]
    adjusted = {
        r.fiscal_year: AdjustedYear(
            record=r, g=g, eps=None if r.eps is None else r.eps * g, dps=None if r.dps is None else r.dps * g,
            issued_shares=None if r.issued_shares is None else r.issued_shares / g,
            treasury_shares=None if r.treasury_shares is None else r.treasury_shares / g,
        )
        for r in records
    }
    co = CompanyData(code="000000", name="t", sector=None, is_financial=False, is_reit=False, records=tuple(records), price_factors={})
    return co, adjusted


def _span(first: int, last: int, **per_year: dict[str, object]) -> dict[int, dict[str, object]]:
    """first..last 전 연도 기본값, per_year["y2020"] 형태로 특정 연도만 덮어쓴다."""
    return {y: dict(per_year.get(f"y{y}", {})) for y in range(first, last + 1)}


def _run(years: dict[int, dict[str, object]], as_of: int = 2025, n: int = 10, snap: MarketSnapshot | None = SNAP, g: float = 1.0):
    co, adj = _company(years, g)
    return compute_metrics(co, adj, snap, as_of, n, CFG)


def test_cagr_uncomputable_on_loss_start():
    assert cagr(-10, 100, 10).status is UNCOMPUTABLE and cagr(-10, 100, 10).note == "적자"
    assert cagr(0, 100, 10).note == "0" and cagr(None, 100, 10).status is MISSING
    assert cagr(100, 259.37, 10).value == pytest.approx(0.10, abs=1e-4)


def test_decline_count_skips_one_missing_year():
    # 2019 결측: 2018↔2020(12.5 < 13)은 비교하지 않는다. 감소는 2022 한 번
    s = {2015: 10.0, 2016: 11.0, 2017: 12.0, 2018: 13.0, 2019: None, 2020: 12.5, 2021: 14.0, 2022: 13.0, 2023: 14.0, 2024: 15.0, 2025: 16.0}
    assert count_declines(s, 2015, 2025, max_missing=1).value == 1


def test_decline_ignores_split_adjust_rounding_noise():
    assert count_declines({2024: 200.0, 2025: 199.99}, 2024, 2025, max_missing=0).value == 0
    assert count_declines({2024: 200.0, 2025: 190.0}, 2024, 2025, max_missing=0).value == 1
    assert count_declines({2024: -100.0, 2025: -99.8}, 2024, 2025, max_missing=0).value == 0  # 적자 축소는 감소가 아님


def test_two_missing_years_is_missing():
    s2 = {y: float(y) for y in range(2015, 2026)} | {2019: None, 2023: None}
    assert count_declines(s2, 2015, 2025, max_missing=1).status is MISSING


def test_missing_window_endpoint_is_missing():
    # 결측 허용은 창 내부만. 기록 2016..2025뿐(Y−N=2015 없음)·DPS_Y 결측·DPS_{Y−N} 결측(배당사항 없음)은 데이터 부족
    for years in (_span(2016, 2025), _span(2015, 2025, y2025={"dps": None}), _span(2015, 2025, y2015={"dps": None})):
        assert _run(years)[1]["dps_decline_count"].status is MISSING
    assert count_declines({2024: 5.0, 2025: None}, 2024, 2025, max_missing=1).status is MISSING
    assert count_declines({2023: 5.0, 2024: None, 2025: 6.0}, 2023, 2025, max_missing=1).status is MISSING  # 유효 비교 0개


def test_roe_missing_when_window_endpoint_missing():
    # 지분 Y−5·지분 Y·순이익 Y 결측 → 데이터 부족 (내부 Y−4..Y−1 결측만 건너뜀)
    for override in ({"y2020": {"controlling_equity": None}}, {"y2025": {"controlling_equity": None}}, {"y2025": {"controlling_net_income": None}}):
        assert _run(_span(2015, 2025, **override))[1]["roe_avg_5y"].status is MISSING


def test_roe_uses_average_equity():
    # NI 10, 지분 90→110→90… 교대 → 매년 평균지분 100 → ROE 0.10 (기말지분만 쓰면 ≈0.103, 기초지분만 쓰면 0.099)
    m = _run(_span(2015, 2025, **{f"y{y}": {"controlling_equity": 90.0 if y % 2 else 110.0} for y in range(2015, 2026)}))[1]
    assert m["roe_avg_5y"].value == pytest.approx(0.10)


def test_return_to_fcf_uncomputable_when_fcf_sum_nonpositive():
    m = _run(_span(2015, 2025, **{f"y{y}": {"operating_cf": 5.0, "capex": 10.0} for y in range(2021, 2026)}))[1]
    assert m["return_to_fcf_5y"] == MetricValue(None, UNCOMPUTABLE, "FCF 합 ≤ 0") and m["fcf"].value == -5.0


def test_payout_5y_is_ratio_of_sums():
    # 2021~2025 배당 6씩 = 30, 순이익 30·30·-20·30·30 = 100 → 0.30. 최근 연도는 6/30
    ni = {"y2021": 30.0, "y2022": 30.0, "y2023": -20.0, "y2024": 30.0, "y2025": 30.0}
    m = _run(_span(2015, 2025, **{k: {"controlling_net_income": v, "total_cash_dividends": 6.0} for k, v in ni.items()}))[1]
    assert m["payout_ratio_5y"].value == pytest.approx(0.30) and m["payout_ratio"].value == pytest.approx(0.20)


def test_one_missing_year_in_5y_window_is_skipped_two_are_missing():
    # 2023 지분·CAPEX 결측(1개 연도): ROE는 2023·2024를 건너뛴 3개년 평균, 환원/FCF는 2023 쌍을 분자·분모에서 함께 제외
    _, m, _ = _run(_span(2015, 2025, y2023={"controlling_equity": None, "capex": None}, y2025={"controlling_net_income": 40.0}))
    assert m["roe_avg_5y"].value == pytest.approx((0.1 + 0.1 + 0.4) / 3) and m["return_to_fcf_5y"].value == pytest.approx(12 / 60)
    _, m, _ = _run(_span(2015, 2025, y2021={"capex": None}, y2023={"capex": None}))
    assert m["return_to_fcf_5y"].status is MISSING and m["roe_avg_5y"].status is OK


def test_latest_year_falls_back_with_flag():
    y, m, flags = _run(_span(2014, 2024))
    assert y == 2024 and "최신연도 결측(2025)" in flags
    assert m["dps_cagr"].status is OK  # 2014..2024 창으로 계산, 데이터 부족으로 떨어뜨리지 않음


def test_window_start_before_dart_min_year_is_flagged():
    _, m, flags = _run(_span(2015, 2024))  # 2025 결측 → Y=2024, 창 시작 2014 (DART 미제공)
    assert "창 시작 2014 < 2015 (DART 제공 범위 밖)" in flags and m["dps_cagr"].status is MISSING
    assert not any(f.startswith("창 시작") for f in _run(_span(2015, 2025))[2])


def test_latest_year_skips_row_without_financial_statements():
    # 2025는 배당만 있는 행(fs_div None, `재무제표 없음`) → Y는 재무제표가 있는 2024
    no_fs: dict[str, object] = dict.fromkeys(("fs_div", "controlling_net_income", "controlling_equity", "eps", "operating_cf", "capex", "net_debt"))
    y, _, flags = _run(_span(2014, 2025, y2025=no_fs | {"flags": ("재무제표 없음",)}))
    assert y == 2024 and "최신연도 결측(2025)" in flags


def test_missing_snapshot_only_affects_market_metrics():
    _, m, _ = _run(_span(2015, 2025), snap=None)
    assert {k for k, v in m.items() if v.status is MISSING} == {"per", "pbr", "shareholder_yield", "per_vs_5y_avg", "sbc_to_buyback"}
    assert m["roe_avg_5y"].status is OK and m["per_5y_avg"].status is OK


def test_buyback_only_growth_flagged():
    # 순이익 CAGR 2%, EPS CAGR 8% → 차이 6%p > 3%p
    years = _span(2015, 2025, y2015={"controlling_net_income": 100.0, "eps": 1000.0},
                  y2025={"controlling_net_income": 100 * 1.02**10, "eps": 1000 * 1.08**10})
    _, m, flags = _run(years)
    assert m["eps_cagr"].value == pytest.approx(0.08) and m["net_income_cagr"].value == pytest.approx(0.02)
    assert "자사주 효과 위주 성장" in flags


def test_full_metric_set_values():
    # 2026년 분할로 g=0.5(전 연도). PER은 원 EPS × g = 보정 EPS로 한 번만 보정
    years = _span(
        2015, 2025,
        y2020={"issued_shares": 1000.0, "treasury_shares": 100.0, "net_debt": 50.0},
        y2023={"eps": -100.0},
        y2024={"fy_close": 20000.0},
        y2025={"issued_shares": 1100.0, "treasury_shares": 200.0, "total_cash_dividends": 30.0, "buyback_amount": 20.0,
               "treasury_disposal_amount": 5.0, "controlling_net_income": 100.0, "net_debt": 30.0},
    )
    y, m, _ = _run(years, g=0.5)
    assert y == 2025 and tuple(m) == METRIC_KEYS
    assert m["share_count_change_5y"].value == pytest.approx(0.10) and m["float_share_change_5y"].value == pytest.approx(0.0)
    assert m["shareholder_return_ratio"].value == pytest.approx(0.45) and m["shareholder_yield"].value == pytest.approx(0.05)
    assert m["per"].value == pytest.approx(30.0) and m["pbr"].value == pytest.approx(9.0)
    assert m["per_5y_avg"].value == pytest.approx(12.5) and m["per_vs_5y_avg"].value == pytest.approx(2.4)  # 2023 적자 제외: (10+10+20+10)/4
    assert m["fcf"].value == 15.0 and m["net_debt_change_5y"].value == -20.0 and m["net_debt_change_to_equity"].value == pytest.approx(-0.2)
    assert m["eps_decline_count"].value == 1 and m["dps_decline_count"].value == 0 and m["dps_cagr"].value == pytest.approx(0.0)
    # 환원/FCF는 총 매입액(배당 3×4+30, 매입 20), 주주환원율 5년은 순매입(20−5)
    assert m["return_to_fcf_5y"].value == pytest.approx(62 / 75) and m["shareholder_return_ratio_5y"].value == pytest.approx(57 / 140)
    assert m["sbc_to_buyback"] == MetricValue(None, MISSING, "미국 전용")


def test_fiscal_month_change_and_fs_div_switch():
    # 2018 CFS→OFS 전환, 2019 결산월 12→3 변경(2019 DPS 감소는 결측 취급이라 세지 않음)
    years = _span(2015, 2025, **{f"y{y}": {"fs_div": "OFS"} for y in range(2018, 2026)})
    for y in range(2019, 2026):
        years[y]["stlm_dt"] = date(y, 3, 31)
    years[2019]["dps"] = 100.0
    _, m, flags = _run(years)
    assert flags == ["연결/별도 전환(2018)", "결산월 변경(2019)"]
    assert m["dps_decline_count"].value == 0
    assert _run(years, as_of=2019, n=4)[1]["dps_cagr"].status is MISSING  # 끝점이 변경 연도


def test_short_history_and_no_data_are_missing():
    _, m, _ = _run(_span(2018, 2025))  # Y−N=2015 이전 → 창을 당기지 않고 데이터 부족
    assert m["dps_cagr"].status is MISSING and m["dps_decline_count"].status is MISSING and m["roe_avg_5y"].status is OK
    y, m, flags = _run(_span(2018, 2025), as_of=2017)
    assert y is None and flags == ["최신연도 결측(2017)"] and all(m[k].status is MISSING for k in METRIC_KEYS)


def test_loss_and_capital_impairment_are_uncomputable():
    _, m, flags = _run(_span(2015, 2025, y2025={"controlling_net_income": -5.0, "eps": -50.0, "controlling_equity": -10.0}))
    assert (m["net_income_cagr"].status, m["net_income_cagr"].note) == (UNCOMPUTABLE, "적자")
    assert m["per"].status is UNCOMPUTABLE and m["per_vs_5y_avg"].status is UNCOMPUTABLE and m["payout_ratio"].note == "적자"
    assert m["pbr"].note == "자본잠식" and "CAGR 계산 불가(적자)" in flags
