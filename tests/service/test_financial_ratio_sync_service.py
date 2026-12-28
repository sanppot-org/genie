"""재무비율 동기화(DART 캐시) — 계산 정의, 기존 값 보존, 빈 칸 채우기, 캐시 이상 알림, 0행 교체·복원."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.database import Database
from src.database.models import DartRawReport, StockAnnualFinancial, StockFinancialRatio, Ticker
from src.providers.dart_financial_client import ENDPOINT_FINANCIALS, REPRT_ANNUAL
from src.service.dart_financial_ratio import ShareCounts, ratio_values
from src.service.financial_ratio_sync_service import FinancialRatioSyncService, coverage_year
from src.service.zero_financial_ratio_repair import ZeroFinancialRatioRepair

NOW = datetime(2026, 12, 28, 10, 45, tzinfo=UTC)


def _row(sj_div: str, account_id: str, name: str, current: int, prior: int) -> dict:
    return {"sj_div": sj_div, "account_id": account_id, "account_nm": name, "thstrm_amount": str(current), "frmtrm_amount": str(prior), "currency": "KRW"}


def _statement(**override: tuple[int, int]) -> list[dict]:
    amounts = {
        "revenue": (1200, 1000), "op": (150, 100), "net": (110, 100), "owner_net": (90, 80), "liabilities": (500, 400),
        "equity": (1100, 900), "owner_equity": (1000, 800), "minority": (100, 100), "capital": (100, 100), "surplus": (300, 300), "retained": (600, 400),
    } | override
    accounts = {
        "revenue": ("IS", "ifrs-full_Revenue", "매출액"), "op": ("IS", "dart_OperatingIncomeLoss", "영업이익"),
        "net": ("IS", "ifrs-full_ProfitLoss", "당기순이익"),
        "owner_net": ("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 당기순이익"),
        "liabilities": ("BS", "ifrs-full_Liabilities", "부채총계"), "equity": ("BS", "ifrs-full_Equity", "자본총계"),
        "owner_equity": ("BS", "ifrs-full_EquityAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 자본"),
        "minority": ("BS", "ifrs-full_NoncontrollingInterests", "비지배지분"), "capital": ("BS", "ifrs-full_IssuedCapital", "자본금"),
        "surplus": ("BS", "dart_CapitalSurplus", "자본잉여금"), "retained": ("BS", "ifrs-full_RetainedEarnings", "이익잉여금(결손금)"),
    }
    return [_row(*accounts[k], *v) for k, v in amounts.items()]


def test_ratio_definitions() -> None:
    values = ratio_values(_statement(), "CFS", ShareCounts(10, 2), ShareCounts(10, 0)).values
    assert values == {
        "roe": 10.0,             # 90 / 평균(1000, 800)
        "debt_ratio": 45.45,     # 500 / 1100
        "reserve_rate": 900.0,   # (300 + 600) / 100
        "revenue_growth": 20.0, "op_growth": 50.0, "net_growth": 10.0,
        "eps": 9.0, "sps": 120.0,  # 자사주를 빼지 않은 주식수
        "bps": 125.0,            # 1000 / (10 − 2)
    }


def test_uncomputable_values_are_blank_with_reason() -> None:
    impaired = ratio_values(_statement(equity=(-50, 900), owner_equity=(-50, 800), net=(-10, 100)), "CFS", ShareCounts(103, 0), ShareCounts(100, 0))
    assert impaired.values["net_growth"] == 0.0  # 적자는 KIS처럼 0
    assert impaired.blanks == {"roe": "자본잠식", "debt_ratio": "자본잠식", "eps": "주식수 2% 초과 변동", "sps": "주식수 2% 초과 변동"}

    no_surplus = [r for r in _statement() if r["account_id"] != "dart_CapitalSurplus"]
    assert ratio_values(no_surplus, "CFS", ShareCounts(10, 0), ShareCounts()).blanks == {
        "reserve_rate": "자본잉여금 없음", "eps": "전년 주식수 없음", "sps": "전년 주식수 없음",
    }
    assert ratio_values([{**r, "currency": "USD"} for r in _statement()], "CFS", ShareCounts(10, 0), ShareCounts(10, 0)).is_empty


def test_controlling_values_fall_back_only_without_minority() -> None:
    def drop(*ids: str) -> list[dict]:
        return [r for r in _statement() if not r["account_id"].endswith(ids)]

    owners = ("AttributableToOwnersOfParent",)
    shares = ShareCounts(10, 0)
    assert ratio_values(drop(*owners, "NoncontrollingInterests"), "CFS", shares, shares).values["roe"] == 11.0  # 110 / 평균(1100, 900)
    partial = ratio_values(drop(*owners), "CFS", shares, shares)
    assert partial.blanks["roe"] == "지배주주 순이익 없음" and partial.values["bps"] == 100.0  # 자본총계 − 비지배지분


def _seed(
        db: Database, code: str, name: str = "회사", cached_year: int | None = 2025, shares: bool = True, kis: dict[str, dict[str, float | None]] | None = None,
        fetched_at: datetime = NOW - timedelta(days=2),
) -> int:
    with db.session_scope() as s:
        ticker = Ticker(ticker=code, name=name, asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value)
        s.add(ticker)
        s.flush()
        assert ticker.id is not None
        for ym, values in (kis or {}).items():
            s.add(StockFinancialRatio(ticker_id=ticker.id, stac_yymm=ym, **values))
        if cached_year is not None:
            s.add(DartRawReport(
                corp_code=f"00{code}", endpoint=ENDPOINT_FINANCIALS, bsns_year=cached_year, reprt_code=REPRT_ANNUAL, fs_div="CFS",
                stock_code=code, status="000", payload=_statement(), fetched_at=fetched_at,
            ))
            if shares:
                _add_shares(s, ticker.id, cached_year)
        return ticker.id


def _add_shares(session, ticker_id: int, year: int) -> None:  # noqa: ANN001
    for y in (year - 1, year):
        session.add(StockAnnualFinancial(
            ticker_id=ticker_id, fiscal_year=y, stlm_dt=date(y, 12, 31), issued_shares=10, treasury_shares=0, source_accounts={}, flags=[], normalized_at=NOW,
        ))


def _ratios(db: Database, ticker_id: int) -> dict[str, StockFinancialRatio]:
    with db.session_scope() as s:
        rows = {r.stac_yymm: r for r in s.query(StockFinancialRatio).filter_by(ticker_id=ticker_id)}
        s.expunge_all()
    return rows


_KIS = {"roe": 7.7, "debt_ratio": 1.0, "reserve_rate": 1.0, "revenue_growth": 0.0, "op_growth": 0.0, "net_growth": 0.0, "eps": 1.0, "bps": 1.0, "sps": 1.0}


def test_sync_fills_missing_only_and_ignores_preferred(db: Database) -> None:
    missing = _seed(db, "000010", kis={"202412": _KIS})
    kept = _seed(db, "000020", kis={"202512": _KIS})
    preferred = _seed(db, "000015", name="회사우", cached_year=None)
    _seed(db, "000030", name="무슨스팩1호", cached_year=None)
    service = FinancialRatioSyncService(db)

    preview = service.sync(now=NOW, dry_run=True)
    assert preview.inserted == 1 and "202512" not in _ratios(db, missing)

    result = service.sync(now=NOW)

    assert (result.targets, result.excluded, result.inserted, result.already_filled, result.covered) == (2, 2, 1, 1, 2)
    assert not result.broken  # 우선주·스팩은 채울 수 없어도 문제로 보지 않는다
    assert _ratios(db, missing)["202512"].roe == 10.0
    assert _ratios(db, missing)["202412"].roe == 7.7 and _ratios(db, kept)["202512"].roe == 7.7  # KIS 값 보존
    assert _ratios(db, preferred) == {}
    again = service.sync(now=NOW)
    assert (again.inserted, again.filled, again.already_filled, again.broken) == (0, 0, 2, False)


def test_blank_cells_are_filled_when_shares_arrive_later(db: Database) -> None:
    ticker_id = _seed(db, "000010", shares=False)
    service = FinancialRatioSyncService(db)
    first = service.sync(now=NOW)
    assert first.blank_reasons == {"eps: 당년 주식수 없음": 1, "bps: 당년 주식수 없음": 1, "sps: 당년 주식수 없음": 1}
    assert _ratios(db, ticker_id)["202512"].eps is None

    with db.session_scope() as s:
        s.query(StockFinancialRatio).filter_by(ticker_id=ticker_id).update({"roe": 99.0})
        _add_shares(s, ticker_id, 2025)
    second = service.sync(now=NOW)
    assert (second.inserted, second.filled, second.blank_reasons) == (0, 1, {})
    row = _ratios(db, ticker_id)["202512"]
    assert row.eps == 9.0 and row.roe == 99.0  # 빈 칸만 채우고 있던 값은 그대로


def test_empty_stale_or_thin_cache_is_a_problem(db: Database) -> None:
    ticker_id = _seed(db, "000010", cached_year=None)
    service = FinancialRatioSyncService(db)
    assert "비어 있음" in service.sync(now=NOW).problems[0]

    _seed(db, "000020", fetched_at=NOW - timedelta(days=20))
    stale, thin = service.sync(now=NOW).problems
    assert "20일째" in stale and "1/2개" in thin
    assert service.sync(now=NOW, stock_codes=["000010"]).problems == ()  # 일부 종목 실행은 전체 보유율을 보지 않는다
    assert _ratios(db, ticker_id) == {}
    assert [coverage_year(date(2027, m, 1)) for m in (5, 6)] == [2025, 2026]


def test_zero_rows_are_replaced_with_backup_and_restored(db: Database, tmp_path: Path) -> None:
    zero: dict[str, float | None] = dict.fromkeys(_KIS, 0.0)
    replaced = _seed(db, "000010", kis={"202512": zero | {"sps": 77.0}, "202312": zero})  # 2023은 캐시가 없어 계산 불가
    normal = _seed(db, "000020", kis={"202512": _KIS})
    FinancialRatioSyncService(db).sync(now=NOW)
    assert _ratios(db, replaced)["202512"].roe == 0.0  # 정기 작업은 0행을 건드리지 않는다

    repair = ZeroFinancialRatioRepair(db)
    plan = repair.plan([2023, 2024, 2025])
    assert plan.zero_rows == 2 and [(c.ticker, c.stac_yymm) for c in plan.changes] == [("000010", "202512")]
    assert _ratios(db, replaced)["202512"].roe == 0.0  # plan은 읽기만

    backup = tmp_path / "zero.jsonl"
    assert repair.apply(plan.changes, backup) == 1
    after = _ratios(db, replaced)
    assert after["202512"].roe == 10.0 and after["202512"].sps == 77.0 and after["202312"].roe == 0.0
    assert _ratios(db, normal)["202512"].roe == 7.7
    with pytest.raises(FileExistsError):  # 백업을 덮어쓰지 않는다
        repair.apply(plan.changes, backup)

    assert repair.restore(backup, dry_run=True) == (1, 1) and _ratios(db, replaced)["202512"].roe == 10.0
    assert repair.restore(backup, dry_run=False) == (1, 1)
    restored = _ratios(db, replaced)["202512"]
    assert restored.roe == 0.0 and restored.sps == 77.0
