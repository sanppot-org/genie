"""손익계산서 동기화(DART) — 수집→정규화 통합 + 변환 규칙(누적·단위·경상이익 대체·결산월)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

from src.common.data_adapter import DataSource
from src.constants import PERIOD_ANNUAL, PERIOD_QUARTER, AssetType
from src.database.models import StockAnnualFinancial, StockIncomeStatement, Ticker
from src.database.ticker_repository import TickerRepository
from src.providers.dart_financial_client import (
    REPRT_ANNUAL,
    REPRT_HALF,
    REPRT_Q1,
    REPRT_Q3,
    DartFinancialClient,
    DartResponse,
)
from src.service.dart_financial_collector import DartFinancialCollector
from src.service.dart_income_statement import FiscalCalendar
from src.service.income_statement_sync_service import IncomeStatementSyncService, due_reports

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


def _row(account_id: str, name: str, th: str, add: str = "", sj_div: str = "IS") -> dict:
    return {"sj_div": sj_div, "account_id": account_id, "account_nm": name, "thstrm_amount": th, "thstrm_add_amount": add, "currency": "KRW", "ord": "1"}


def _statement(revenue: tuple[str, str], op: tuple[str, str], pbt: tuple[str, str], net: tuple[str, str]) -> list[dict]:
    return [
        _row("ifrs-full_Revenue", "매출액", *revenue),
        _row("dart_OperatingIncomeLoss", "영업이익", *op),
        _row("ifrs-full_ProfitLossBeforeTax", "법인세비용차감전순이익", *pbt),
        _row("ifrs-full_ProfitLoss", "분기순이익", *net),
        _row("ifrs-full_ProfitLoss", "분기순이익", "999", "999", sj_div="CIS"),  # IS 우선
    ]


# 삼성전자 2026 실측 일부(원). 반기·3분기는 당기(3개월)와 누적이 따로 온다.
_PAYLOADS = {
    REPRT_Q1: _statement(("133873444000000", "133873444000000"), ("57232797000000", ""), ("58828434000000", ""), ("47225272000000", "")),
    REPRT_HALF: _statement(("171499470000000", "305372914000000"), ("89492412000000", "146725209000000"),
                           ("94439805000000", "153268239000000"), ("71624461000000", "118849733000000")),
    REPRT_Q3: _statement(("195253209000000", "500626123000000"), ("107440482000000", "254165691000000"),
                         ("98532222000000", "251800461000000"), ("-75136138000000", "-1062000000")),
}


def _fetch(endpoint: str, corp: str, year: int, fs_div: str | None = None, reprt_code: str = REPRT_ANNUAL) -> DartResponse:
    if year == 2026 and reprt_code in _PAYLOADS and fs_div == "CFS":
        return DartResponse("000", "", _PAYLOADS[reprt_code])
    return DartResponse("013", "", [])


def test_sync_collects_latest_reports_and_upserts_cumulative_quarters(db) -> None:
    client = MagicMock(spec=DartFinancialClient)
    client.corp_code_of.return_value = "00126380"
    client.fetch.side_effect = _fetch
    with db.session_scope() as s:
        ticker_id = TickerRepository(s).save(Ticker(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value)).id
        s.add(StockIncomeStatement(ticker_id=ticker_id, period_type=PERIOD_QUARTER, stac_yymm="202606", sale_account=Decimal("1")))  # KIS 기존 행
    service = IncomeStatementSyncService(db, DartFinancialCollector(db, client, clock=lambda: NOW), client, daily_budget=100)

    result = service.sync(now=date(2026, 12, 21))

    # 2026 Q3→H1→Q1, 2025 사업→Q3→H1→Q1 (2026 사업보고서는 기간 미종료라 제외). 013이면 OFS까지.
    first = [(c.args[2], c.args[4]) for c in client.fetch.call_args_list[:3]]
    assert first == [(2026, REPRT_Q3), (2026, REPRT_HALF), (2026, REPRT_Q1)]
    assert result.saved == 3 + 4 * 2 and result.rows_upserted == 3 and not result.broken
    with db.session_scope() as s:
        rows = {r.stac_yymm: r for r in s.query(StockIncomeStatement).filter_by(ticker_id=ticker_id, period_type=PERIOD_QUARTER)}
        s.expunge_all()
    assert set(rows) == {"202603", "202606", "202609"}
    q1, h1, q3 = rows["202603"], rows["202606"], rows["202609"]
    assert q1.sale_account == Decimal("1338734.44")             # 1분기 = 당기, 억원
    assert h1.sale_account == Decimal("3053729.14")             # 반기 = 누적 (KIS 기존 값 덮어씀)
    assert q3.bsop_prti == Decimal("2541656.91")
    assert q3.op_prfi == Decimal("2518004.61")                  # 경상이익 자리 = 법인세비용차감전순이익
    assert q3.thtr_ntin == Decimal("-10.62")                    # 적자 음수, IS 우선
    assert q3.sale_cost is None                                 # 계정 없음 → None

    # 재실행: 캐시로 호출 없음
    client.fetch.reset_mock()
    service.sync(now=date(2026, 12, 21))
    assert client.fetch.call_count == 0


def test_annual_report_writes_annual_and_q4_rows_with_settlement_month(db) -> None:
    """사업보고서는 ANNUAL·QUARTER(4분기 누적) 둘 다. 3월 결산 법인은 결산기준일로 결산년월을 잡는다."""
    annual = [_row("ifrs-full_Revenue", "매출액", "250000000000")]
    client = MagicMock(spec=DartFinancialClient)
    client.corp_code_of.return_value = "00000001"
    client.fetch.side_effect = lambda e, c, y, fs=None, r=REPRT_ANNUAL: (
        DartResponse("000", "", annual) if (y, r, fs) == (2025, REPRT_ANNUAL, "CFS") else DartResponse("013", "", [])
    )
    with db.session_scope() as s:
        ticker_id = TickerRepository(s).save(Ticker(ticker="000020", name="삼월결산", asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value)).id
        s.add(StockAnnualFinancial(ticker_id=ticker_id, fiscal_year=2024, stlm_dt=date(2025, 3, 31), source_accounts={}, flags=[], normalized_at=NOW))
    service = IncomeStatementSyncService(db, DartFinancialCollector(db, client, clock=lambda: NOW), client)

    service.sync(now=date(2026, 12, 21))

    with db.session_scope() as s:
        rows = {(r.period_type, r.stac_yymm): r.sale_account for r in s.query(StockIncomeStatement).filter_by(ticker_id=ticker_id)}
    assert rows == {(PERIOD_ANNUAL, "202603"): Decimal("2500.00"), (PERIOD_QUARTER, "202603"): Decimal("2500.00")}


def test_fiscal_calendar_and_due_reports() -> None:
    dec = FiscalCalendar()
    assert [dec.stac_yymm(2026, r) for r in (REPRT_Q1, REPRT_HALF, REPRT_Q3, REPRT_ANNUAL)] == ["202603", "202606", "202609", "202612"]
    mar = FiscalCalendar.from_settlement(2024, date(2025, 3, 31))  # 사업연도 2024 → 2025-03 결산
    assert [mar.stac_yymm(2025, r) for r in (REPRT_Q1, REPRT_ANNUAL)] == ["202506", "202603"]
    assert due_reports(date(2026, 5, 20))[:3] == [(2026, REPRT_Q1), (2025, REPRT_ANNUAL), (2025, REPRT_Q3)]
