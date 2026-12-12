from datetime import date
from unittest.mock import MagicMock

import pytest

from src.database.database import Database
from src.providers.pykrx_ticker_client import MarketCapRow
from src.service.shareholder_screener.config import load_config
from src.service.shareholder_screener.provider import KrDataProvider
from src.service.shareholder_screener.service import ShareholderScreenerService

from .test_provider import seed_annual, seed_ticker

CFG = load_config(None)


def _seed_company(db: Database, code: str, roe: float) -> None:
    """2015~2025 11개 연도. 순이익·EPS 연 8% 성장, 배당성향 40%, 주식수 불변. roe로 합격/탈락을 가른다."""
    tid = seed_ticker(db, code, f"회사{code}")
    for k, year in enumerate(range(2015, 2026)):
        ni = 1e10 * 1.08**k
        seed_annual(
            db, tid, year, stlm_dt=date(year, 12, 31), fs_div="CFS", controlling_net_income=ni, controlling_equity=ni / roe, eps=ni / 1e6, dps=ni / 1e6 * 0.4,
            total_cash_dividends=ni * 0.4, issued_shares=1_000_000, treasury_shares=0, operating_cf=3e10, capex=5e9, buyback_amount=0, treasury_disposal_amount=0,
            net_debt=0,
        )


def test_service_end_to_end_classifies(db: Database) -> None:
    _seed_company(db, "A00010", roe=0.20)  # 통과
    _seed_company(db, "B00020", roe=0.02)  # ROE 미달 → 탈락
    seed_ticker(db, "C00030", "재무없음")  # 데이터 부족
    pykrx = MagicMock()
    pykrx.fetch_market_cap.return_value = [MarketCapRow("A00010", 15000.0, 1e12, 1), MarketCapRow("B00020", 15000.0, 1e12, 1)]
    service = ShareholderScreenerService(KrDataProvider(db, pykrx, CFG, lambda: date(2026, 12, 12)), CFG)

    res = service.screen(None, 2025, 10)

    assert [r.company.code for r in res.rows] == ["A00010", "B00020", "C00030"]
    assert {r.company.code: r.classification for r in res.rows} == {"A00010": "통과", "B00020": "탈락", "C00030": "데이터 부족"}
    by = {r.company.code: r for r in res.rows}
    assert by["A00010"].score == pytest.approx(100.0)
    assert by["B00020"].score is None and by["C00030"].score is None
    assert "ROE" in by["B00020"].reason_text
    assert "시세 없음" in by["C00030"].flags and "시세 없음" not in by["A00010"].flags
    pykrx.fetch_market_cap.assert_called_once()  # 전 종목 1회
    assert (res.as_of_year, res.years) == (2025, 10)
