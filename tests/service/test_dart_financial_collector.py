from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.models import DartRawReport
from src.providers.dart_financial_client import (
    ENDPOINT_DIVIDENDS,
    ENDPOINT_FINANCIALS,
    ENDPOINT_SHARES,
    DartApiError,
    DartAuthError,
    DartFinancialClient,
    DartMaintenanceError,
    DartQuotaExceededError,
    DartResponse,
)
from src.service.dart_financial_collector import DartFinancialCollector

NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
OK = DartResponse("000", "", [{"a": 1}])
NO_DATA = DartResponse("013", "", [])


@pytest.fixture
def client():
    c = MagicMock(spec=DartFinancialClient)
    c.corp_code_of.side_effect = lambda code: "0" + code
    c.fetch.return_value = OK
    return c


@pytest.fixture
def collector(db, client):
    return DartFinancialCollector(db, client, clock=lambda: NOW)


def _fs_divs(client):
    return [c.args[3] for c in client.fetch.call_args_list if c.args[0] == ENDPOINT_FINANCIALS]


def test_collects_all_endpoints_and_skips_cached_on_rerun(collector):
    r1 = collector.collect(["005930"], [2023, 2024], 1000, now=NOW)
    assert r1.calls == 6 and r1.saved == 6 and r1.companies == 1 and r1.stopped_reason is None
    r2 = collector.collect(["005930"], [2023, 2024], 1000, now=NOW)
    assert r2.calls == 0 and r2.cached_skips == 6


def test_years_below_min_dropped_and_refresh_refetches(collector):
    assert collector.collect(["005930"], [2010, 2024], 1000, now=NOW).calls == 3
    assert collector.collect(["005930"], [2024], 1000, refresh=True, now=NOW).calls == 3


def test_falls_back_to_ofs_when_cfs_is_013(db, collector, client):
    client.fetch.side_effect = lambda endpoint, corp, year, fs_div=None, reprt_code="11011": NO_DATA if fs_div == "CFS" else OK
    r = collector.collect(["005930"], [2023, 2024], 1000, now=NOW)
    assert _fs_divs(client) == ["CFS", "OFS", "CFS", "OFS"]
    assert r.saved == 8
    with db.session_scope() as s:
        keys = DartRawReportRepository(s).find_keys("0005930")
    assert keys[(ENDPOINT_FINANCIALS, 2023, "11011", "CFS")][0] == "013" and keys[(ENDPOINT_FINANCIALS, 2023, "11011", "OFS")][0] == "000"


def test_tries_cfs_first_every_year_after_ofs_fallback(collector, client):
    # 2015만 CFS 013, 2016부터 연결 제출 → 같은 실행의 다음 연도도, 다음 실행도 OFS 성공에 끌려가지 않고 CFS로 받는다
    client.fetch.side_effect = lambda endpoint, corp, year, fs_div=None, reprt_code="11011": NO_DATA if (year, fs_div) == (2015, "CFS") else OK
    collector.collect(["005930"], [2015, 2016, 2017], 1000, now=NOW)
    collector.collect(["005930"], [2018], 1000, now=NOW)
    assert _fs_divs(client) == ["CFS", "OFS", "CFS", "CFS", "CFS"]


def test_quota_and_maintenance_stop_and_keep_saved(collector, client):
    client.fetch.side_effect = [OK, OK, OK, DartQuotaExceededError("020")]
    r = collector.collect(["005930", "000660"], [2024, 2023], 1000, now=NOW)
    assert r.stopped_reason == "quota" and r.saved == 3
    client.fetch.side_effect = DartMaintenanceError("800")
    assert collector.collect(["000660"], [2024], 1000, now=NOW).stopped_reason == "maintenance"


def test_budget_counts_today_usage_and_stops(collector):
    r = collector.collect(["005930", "000660"], [2024], 2, now=NOW)
    assert r.calls == 2 and r.stopped_reason == "budget"
    # 오늘 이미 2건 사용 → 예산 3이면 1건만
    assert collector.collect(["000660"], [2024], 3, now=NOW).calls == 1


def test_budget_counts_failed_calls(collector, client):
    client.fetch.side_effect = DartApiError("boom")
    r = collector.collect(["005930", "000660"], [2024], 4, now=NOW)
    assert r.calls == 4 and r.failed == 4 and r.stopped_reason == "budget"


def test_consecutive_failures_trip_breaker_and_success_resets_it(collector, client):
    err = DartApiError("boom")
    codes = [f"{i:06d}" for i in range(1, 14)]  # 13개사 × 3 엔드포인트 = 39콜
    client.fetch.side_effect = [err] * 19 + [OK] + [err] * 19
    r = collector.collect(codes, [2024], 1000, now=NOW)
    assert r.stopped_reason is None and r.calls == 39 and r.failed == 38
    client.fetch.side_effect = err
    r = collector.collect(codes, [2024], 1000, now=NOW)
    assert r.stopped_reason == "errors" and r.calls == 20 and r.failed == 20


def test_fetched_at_is_each_call_time_not_run_start(db, client):
    ticks = iter(NOW + timedelta(minutes=i) for i in range(1, 10))
    DartFinancialCollector(db, client, clock=lambda: next(ticks)).collect(["005930"], [2024], 1000, now=NOW)
    with db.session_scope() as s:
        stored = sorted(f.replace(tzinfo=UTC) for _, f in DartRawReportRepository(s).find_keys("0005930").values())
    assert stored == [NOW + timedelta(minutes=i) for i in (1, 2, 3)]


def test_auth_error_propagates_and_api_error_is_skipped(collector, client):
    client.fetch.side_effect = DartAuthError("bad key")
    with pytest.raises(DartAuthError):
        collector.collect(["005930"], [2024], 10, now=NOW)
    client.fetch.side_effect = DartApiError("boom")
    r = collector.collect(["005930"], [2024], 10, now=NOW)
    assert r.failed == 3 and r.saved == 0 and r.stopped_reason is None


def test_unmapped_company_is_skipped(collector, client):
    client.corp_code_of.side_effect = None
    client.corp_code_of.return_value = None
    r = collector.collect(["999990"], [2024], 10, now=NOW)
    assert r.skipped_unmapped == 1 and r.calls == 0 and r.companies == 0


@pytest.mark.parametrize("age_days, expected_calls", [(6, 1), (5, 0)])
def test_latest_year_013_rechecked_after_6_days(db, collector, age_days, expected_calls):
    rows = [(ENDPOINT_DIVIDENDS, "", "013"), (ENDPOINT_FINANCIALS, "CFS", "000"), (ENDPOINT_SHARES, "", "000")]
    with db.session_scope() as s:
        for endpoint, fs_div, status in rows:
            DartRawReportRepository(s).upsert(DartRawReport(
                corp_code="0005930", endpoint=endpoint, bsns_year=2024, reprt_code="11011", fs_div=fs_div,
                stock_code="005930", status=status, payload=[], fetched_at=NOW - timedelta(days=age_days),
            ))
    assert collector.collect(["005930"], [2024], 1000, now=NOW).calls == expected_calls


def test_default_as_of_year():
    from datetime import date

    from src.service.dart_financial_collector import default_as_of_year

    assert default_as_of_year(date(2026, 3, 31)) == 2024
    assert default_as_of_year(date(2026, 4, 1)) == 2025


def test_screening_universe_excludes_preferred_spac_inactive_and_sorts():
    from src.constants import AssetType
    from src.database.models import Ticker
    from src.service.dart_financial_collector import screening_universe

    def t(code, name="종목", active=True, asset=AssetType.KR_STOCK):
        return Ticker(ticker=code, name=name, asset_type=asset, active=active)

    tickers = [t("005935"), t("005930"), t("000660"), t("123450", "하나제1호스팩"), t("111110", active=False), t("069500", asset=AssetType.KR_ETF)]
    assert screening_universe(tickers) == ["000660", "005930"]
