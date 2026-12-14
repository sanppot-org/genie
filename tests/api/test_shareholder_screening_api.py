"""GET /api/screening/shareholder-return API 테스트."""

from collections.abc import Generator
from datetime import date, datetime
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app import app, container
from src.service.shareholder_screener.models import METRIC_KEYS, CompanyData, CompanyResult, MetricStatus, MetricValue, ScreenResult


def _row(code: str, cls: str, score: float | None, metrics: dict[str, MetricValue]) -> CompanyResult:
    company = CompanyData(code=code, name=f"회사{code}", sector=None, is_financial=False, is_reit=False, records=(), price_factors={})
    return CompanyResult(
        company=company, adjusted={}, latest_year=2025, metrics=metrics, outcomes={}, classification=cls,  # type: ignore[arg-type]
        reason_text="", score=score, flags=(), market_cap=1e12 if cls == "통과" else None,
    )


@pytest.fixture
def screener() -> Generator[MagicMock, None, None]:
    mock = MagicMock()
    container.shareholder_screener.override(mock)
    yield mock
    container.shareholder_screener.reset_override()


def test_returns_sorted_rows_with_null_metrics(screener: MagicMock) -> None:
    ok = {k: MetricValue(1.5, MetricStatus.OK) for k in METRIC_KEYS}
    ok["per"] = MetricValue(float("nan"), MetricStatus.OK)
    ok["pbr"] = MetricValue(2.0, MetricStatus.MISSING)
    result = ScreenResult(
        rows=(_row("C", "데이터 부족", None, {}), _row("B", "탈락", None, ok), _row("A", "통과", 80.0, ok)),
        as_of_year=2025, years=10, snapshot_date=date(2026, 12, 12),
    )
    screener.get.return_value = (result, datetime(2026, 12, 14, 9, 0))

    res = TestClient(app, raise_server_exceptions=False).get("/api/screening/shareholder-return")

    assert res.status_code == 200
    data = res.json()["data"]
    assert data["counts"] == {"통과": 1, "탈락": 1, "데이터 부족": 1}
    assert [r["code"] for r in data["rows"]] == ["A", "B", "C"]
    assert data["snapshot_date"] == "2026-12-12"
    first = data["rows"][0]
    assert first["metrics"]["per"] is None and first["metrics"]["pbr"] is None and first["metrics"]["fcf"] == 1.5
    assert set(data["rows"][2]["metrics"]) == set(METRIC_KEYS)


def test_computation_error_returns_5xx(screener: MagicMock) -> None:
    screener.get.side_effect = RuntimeError("KRX login failed")
    res = TestClient(app, raise_server_exceptions=False).get("/api/screening/shareholder-return")
    assert res.status_code >= 500
