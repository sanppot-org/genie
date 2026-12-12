import pytest

from src.service.shareholder_screener.models import MetricSet, MetricStatus, MetricValue
from src.service.shareholder_screener.scoring import score


def m(**kw: float | None) -> MetricSet:
    return {k: MetricValue(v, MetricStatus.OK if v is not None else MetricStatus.MISSING) for k, v in kw.items()}


def test_score_percentile_weighted_and_renormalized():
    s = score([("A", m(dps_cagr=0.10, roe_avg_5y=0.20)), ("B", m(dps_cagr=0.05, roe_avg_5y=None))], {"dps_cagr": 0.5, "roe_avg_5y": 0.5})
    assert s["A"] == pytest.approx(100.0) and s["B"] == pytest.approx(50.0)


def test_lower_is_better_and_no_ok_metric_is_none():
    s = score(
        [("A", m(share_count_change_5y=-0.05)), ("B", m(share_count_change_5y=0.02)), ("C", m(eps_cagr=None))],
        {"share_count_change_5y": 0.5, "per_vs_5y_avg": 0.5},
    )
    assert s["A"] == pytest.approx(100.0) and s["B"] == pytest.approx(50.0) and s["C"] is None
