"""IncomeStatementSyncService 테스트 — 증분 가드 기준 함수 + 연속 실패 중단."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

from src.providers.kis_income_statement_client import PERIOD_ANNUAL, PERIOD_QUARTER, IncomeStatementRow
from src.service.income_statement_sync_service import (
    IncomeStatementSyncService,
    _latest_expected_annual_stac_yymm,
    _latest_expected_quarter_stac_yymm,
)


def test_expected_quarter_boundaries() -> None:
    """분기 보고서 마감 경계별 기대 결산년월."""
    assert _latest_expected_quarter_stac_yymm(date(2026, 3, 1)) == "202509"   # 전년 Q3
    assert _latest_expected_quarter_stac_yymm(date(2026, 4, 8)) == "202512"   # 전년말
    assert _latest_expected_quarter_stac_yymm(date(2026, 5, 22)) == "202603"  # 당년 Q1
    assert _latest_expected_quarter_stac_yymm(date(2026, 8, 22)) == "202606"  # 반기
    assert _latest_expected_quarter_stac_yymm(date(2026, 11, 22)) == "202609"  # Q3


def test_expected_annual_boundaries() -> None:
    """사업보고서(연간) 마감 경계별 기대 결산년월."""
    assert _latest_expected_annual_stac_yymm(date(2026, 3, 1)) == "202412"  # 마감 전 → 전전년
    assert _latest_expected_annual_stac_yymm(date(2026, 4, 8)) == "202512"  # 마감 후 → 전년
    assert _latest_expected_annual_stac_yymm(date(2026, 12, 31)) == "202512"


def _service(kis: MagicMock, targets: list[tuple[int, str]], max_consecutive_failures: int) -> tuple[IncomeStatementSyncService, list]:
    """DB I/O를 우회한 서비스 + 적재된 entity 수집 리스트."""
    upserted: list = []
    service = IncomeStatementSyncService(database=MagicMock(), kis_client=kis, max_consecutive_failures=max_consecutive_failures)
    service._load_targets = lambda: targets  # type: ignore[method-assign]

    def _commit(entities: list) -> tuple[int, bool]:
        upserted.extend(entities)
        return len(entities), True

    service._commit_chunk = _commit  # type: ignore[method-assign]
    return service, upserted


def test_sync_aborts_after_consecutive_failures_and_keeps_earlier_rows() -> None:
    """KIS가 통째로 거부하면(OPSQ0001) 연속 N회 실패에서 멈추고, 그 전 성공분은 적재한다."""
    row = IncomeStatementRow("202512", PERIOD_ANNUAL, Decimal("100"), None, None, Decimal("10"), None, Decimal("5"))
    kis = MagicMock()
    kis.fetch.side_effect = lambda code, period: [row] if code == "000001" else (_ for _ in ()).throw(Exception("OPSQ0001"))
    targets = [(i, f"{i:06d}") for i in range(1, 101)]
    service, upserted = _service(kis, targets, max_consecutive_failures=4)

    result = service.sync(skip_current=False, now=date(2026, 12, 21))

    assert result.aborted and result.broken
    assert result.api_calls_attempted == 6  # 000001 성공 2회 + 연속 실패 4회에서 중단
    assert result.api_calls_failed == 4
    assert result.ticker_count == 3
    assert len(upserted) == 2


def test_sync_success_resets_consecutive_failures() -> None:
    """실패가 사이사이 끼어도 연속이 아니면 끝까지 진행한다(자료 없는 종목 등)."""
    kis = MagicMock()
    kis.fetch.side_effect = lambda code, period: [] if period == PERIOD_QUARTER else (_ for _ in ()).throw(Exception("no data"))
    service, _ = _service(kis, [(i, f"{i:06d}") for i in range(1, 11)], max_consecutive_failures=2)

    result = service.sync(skip_current=False, now=date(2026, 12, 21))

    assert not result.aborted and not result.broken
    assert result.api_calls_attempted == 20
    assert result.api_calls_failed == 10
