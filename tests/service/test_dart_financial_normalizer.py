"""Tests for DART 원본 → 연간 재무 정규화 (삼성전자 2024 사업보고서 실응답 픽스처 + 합성 변형)."""

from datetime import UTC, date, datetime
from decimal import Decimal
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.common.data_adapter import DataSource
from src.constants import AssetType
from src.database.dart_raw_report_repository import DartRawReportRepository
from src.database.models import DartRawReport, Ticker
from src.database.stock_annual_financial_repository import StockAnnualFinancialRepository
from src.database.ticker_repository import TickerRepository
from src.providers.dart_financial_client import (
    ENDPOINT_DIVIDENDS,
    ENDPOINT_FINANCIALS,
    ENDPOINT_SHARES,
    DartFinancialClient,
    DartResponse,
)
from src.service.dart_financial_normalizer import DartFinancialNormalizer, normalize_year, parse_amount

FIXTURES = Path(__file__).parent.parent / "fixtures" / "dart"
CAPEX_ID = "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"
BUYBACK_ID = "ifrs-full_PurchaseOfTreasuryShares"
CASH_IDS = ("ifrs-full_CashAndCashEquivalents", "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents")
BORROWING_NAMES = ("단기차입금", "유동성장기부채", "사채", "장기차입금")


def _rows(name):
    return json.loads((FIXTURES / f"005930_2024_{name}.json").read_text(encoding="utf-8"))


def _load(name, rows=None):
    return DartResponse("000", "정상", _rows(name) if rows is None else rows)


def _edit(rows, match, **changes: str):
    return [{**r, **changes} if match(r) else r for r in rows]


def _cfs(fin=None, alot=None, stock=None, fs_div="CFS"):
    return normalize_year(2024, _load("fnltt_cfs", fin), fs_div, _load("alot", alot), _load("stock", stock))


def test_parse_amount_variants():
    assert parse_amount("") is None and parse_amount("-") is None and parse_amount(None) is None
    assert parse_amount(" 1,446 ") == 1446
    assert parse_amount("-1811775000000") == -1811775000000


def test_samsung_2024_cfs():
    y = normalize_year(2024, _load("fnltt_cfs"), "CFS", _load("alot"), _load("stock"))
    assert y.controlling_net_income == 33_621_363_000_000
    assert y.controlling_equity == 391_687_603_000_000
    assert y.eps == 4950 and y.dps == 1446
    assert y.operating_cf == 72_982_621_000_000
    assert y.capex == 51_406_355_000_000            # 원본 양수
    assert y.buyback_amount == 1_811_775_000_000    # 원본 음수 → abs
    assert y.treasury_disposal_amount == 0          # 현금흐름표에 처분 행 없음 → 거래 없음
    assert y.total_cash_dividends == 9_810_767_000_000
    assert y.reported_payout_ratio == 29.20
    assert y.issued_shares == 6_792_669_250 and y.treasury_shares == 33_750_000
    assert y.cash_and_short_term == 112_614_913_000_000
    # 단기차입금(비표준 ID) 13,172,504 + 유동성장기부채 2,207,290 + 사채 14,530 + 장기차입금 3,935,860 (백만원)
    assert y.total_borrowings == 19_330_184_000_000 and y.net_debt == -93_284_729_000_000
    assert y.stlm_dt == date(2024, 12, 31) and y.fs_div == "CFS"
    assert y.source_accounts["capex"] == CAPEX_ID
    assert y.source_accounts["total_borrowings"].startswith("단기차입금+ifrs-full_CurrentPortionOfLongtermBorrowings")
    assert y.source_accounts["rcept_no"] == "20250311001085"
    assert y.flags == []


def test_ofs_uses_profit_loss_and_flags():
    fin = [r for r in _rows("fnltt_cfs") if "OwnersOfParent" not in r["account_id"]]
    y = _cfs(fin, fs_div="OFS")
    assert "별도재무제표" in y.flags and y.controlling_net_income == 34_451_351_000_000
    assert y.controlling_equity == 402_192_070_000_000 and y.fs_div == "OFS"


def test_nonstandard_account_name_matched():
    y = _cfs(_edit(_rows("fnltt_cfs"), lambda r: r["account_id"] == CAPEX_ID, account_id="-표준계정코드 미사용-"))
    assert y.capex == 51_406_355_000_000 and y.source_accounts["capex"] == "유형자산의취득"


def test_dividend_dash_is_zero_and_missing_report_is_none():
    alot = _edit(_rows("alot"), lambda r: r["se"] in ("주당 현금배당금(원)", "현금배당금총액(백만원)"), thstrm="-")
    y = _cfs(alot=alot)
    assert y.dps == 0 and y.total_cash_dividends == 0 and "배당사항 없음" not in y.flags

    y = normalize_year(2024, _load("fnltt_cfs"), "CFS", None, _load("stock"))
    assert y.dps is None and y.total_cash_dividends is None and "배당사항 없음" in y.flags


def test_treasury_dash_is_zero_but_issued_dash_is_none():
    # 주식총수 보고서(000)의 자기주식수 '-' = 보유 없음 → 0, 플래그 없음 (spec §8 배당 '-'=0과 같은 해석)
    y = _cfs(stock=_edit(_rows("stock"), lambda r: r["se"] == "합계", tesstk_co="-"))
    assert y.treasury_shares == 0 and "값 없음: treasury_shares" not in y.flags
    # 발행주식총수는 0일 수 없으므로 '-'는 결측
    y = _cfs(stock=_edit(_rows("stock"), lambda r: r["se"] == "합계", istc_totqy="-"))
    assert y.issued_shares is None and "값 없음: issued_shares" in y.flags


def test_sample_fix_variants():
    fin = _rows("fnltt_cfs")
    # 2018 이전 ifrs_ 접두 ID도 ID 단계로 매칭, 출처는 원본 account_id
    old_id = "ifrs_PurchaseOfTreasuryShares"
    y = _cfs(_edit(fin, lambda r: r["account_id"] == BUYBACK_ID, account_id=old_id, account_nm="기타"))
    assert y.buyback_amount == 1_811_775_000_000 and y.source_accounts["buyback_amount"] == old_id
    # EPS 라벨 '기본및희석주당이익(손실)'
    eps_row = {"sj_div": "IS", "ord": "99", "account_id": "-표준계정코드 미사용-", "account_nm": "기본및희석주당이익(손실)", "thstrm_amount": "123", "currency": "KRW"}
    y = _cfs([r for r in fin if "BasicEarnings" not in r["account_id"] and r["account_nm"] != "기본주당이익"] + [eps_row])
    assert y.eps == 123
    # DPS stock_knd: '보통주식' 우선, 없으면 '-'/빈 값 행
    alot = _rows("alot")
    def common_dps(r):
        return r["se"] == "주당 현금배당금(원)" and r["stock_knd"] == "보통주"

    assert _cfs(alot=_edit(alot, common_dps, stock_knd="보통주식")).dps == _cfs().dps
    assert _cfs(alot=_edit(alot, common_dps, stock_knd="-")).dps == _cfs().dps
    # 주식총수 전 칸 '-' → 자기주식수 결측 + 플래그
    y = _cfs(stock=_edit(_rows("stock"), lambda r: r["se"] == "합계", tesstk_co="-", istc_totqy="-"))
    assert y.treasury_shares is None and "값 없음: treasury_shares" in y.flags
    # CF 자사주 매입·처분 행의 '-' = 0, 출처 기록, 플래그 없음
    y = _cfs(_edit(fin, lambda r: r["account_id"] == BUYBACK_ID, thstrm_amount="-"))
    assert y.buyback_amount == 0 and y.source_accounts["buyback_amount"] == BUYBACK_ID and "값 없음: buyback_amount" not in y.flags


def test_round2_empty_treasury_cf_dart_ids_and_equity_minus_nci():
    fin = _rows("fnltt_cfs")
    # CF 자사주 행의 빈 문자열도 0 (플래그 없음), dart_ 접두 ID로도 매칭
    y = _cfs(_edit(fin, lambda r: r["account_id"] == BUYBACK_ID, account_id="dart_AcquisitionOfTreasuryShares", account_nm="기타", thstrm_amount=""))
    assert y.buyback_amount == 0 and y.source_accounts["buyback_amount"] == "dart_AcquisitionOfTreasuryShares" and "값 없음: buyback_amount" not in y.flags
    disposal = {"sj_div": "CF", "ord": "99", "account_id": "dart_DispositionOfTreasuryShares", "account_nm": "자기주식 거래", "thstrm_amount": "-500", "currency": "KRW"}
    assert _cfs(fin + [disposal]).treasury_disposal_amount == 500
    # 지배지분 소계 없는 CFS: 자본총계 − 비지배지분
    no_sub = [r for r in fin if not (r["sj_div"] == "BS" and ("지배" in r["account_nm"] or "자본총계" in r["account_nm"] or "Equity" in r["account_id"]))]
    bs = [
        {"sj_div": "BS", "ord": "98", "account_id": "ifrs_Equity", "account_nm": "자본총계", "thstrm_amount": "1,000", "currency": "KRW"},
        {"sj_div": "BS", "ord": "99", "account_id": "ifrs_NoncontrollingInterests", "account_nm": "비지배지분", "thstrm_amount": "300", "currency": "KRW"},
    ]
    y = _cfs(no_sub + bs)
    assert y.controlling_equity == 700 and "지배지분=자본총계−비지배지분" in y.flags
    assert y.source_accounts["controlling_equity"] == "ifrs_Equity-ifrs_NoncontrollingInterests"


def test_fallbacks_and_missing_accounts():
    fin = _rows("fnltt_cfs")
    # 배당총액 라벨 미매칭 → 현금흐름표 배당금의지급(abs) + 플래그
    y = _cfs(alot=[r for r in _rows("alot") if r["se"] != "현금배당금총액(백만원)"])
    assert y.total_cash_dividends == 10_888_749_000_000 and "배당총액=현금흐름표 지급액" in y.flags

    # 현금 계정 없음 → 순차입금 NULL, 차입금 계정 없음 → 무차입 0
    y = _cfs([r for r in fin if r["account_id"] not in CASH_IDS and r["account_nm"] not in BORROWING_NAMES])
    assert y.cash_and_short_term is None and y.net_debt is None and "현금 계정 미매칭" in y.flags
    assert y.total_borrowings == 0
    # 한 행이 두 구성요소 정규식(단기차입금·유동성장기부채)에 맞아도 한 번만 합산
    combined = {"sj_div": "BS", "ord": "99", "account_id": "-표준계정코드 미사용-", "account_nm": "단기차입금및유동성장기부채", "thstrm_amount": "100", "currency": "KRW"}
    assert _cfs([r for r in fin if r["account_nm"] not in BORROWING_NAMES] + [combined]).total_borrowings == 100

    # 유출 항목 부호는 회사마다 다름 → 음수 CAPEX도 절댓값
    assert _cfs(_edit(fin, lambda r: r["account_id"] == CAPEX_ID, thstrm_amount="-51406355000000")).capex == 51_406_355_000_000

    # 자사주 매입 행 없음 → 0(플래그 없음) / 행은 있는데 값 없음 → NULL
    assert _cfs([r for r in fin if r["account_id"] != BUYBACK_ID]).buyback_amount == 0
    assert _cfs(_edit(fin, lambda r: r["account_id"] == BUYBACK_ID, thstrm_amount="n/a")).buyback_amount is None
    # '의' 없는 계정명도 매칭 — 놓치면 '행 없음'으로 보고 조용히 0이 된다
    disposal = {"sj_div": "CF", "ord": "99", "account_id": "-표준계정코드 미사용-", "account_nm": "자기주식처분", "thstrm_amount": "-500", "currency": "KRW"}
    nonstandard_buyback = _edit(fin, lambda r: r["account_id"] == BUYBACK_ID, account_id="-표준계정코드 미사용-", account_nm="자기주식취득으로인한현금유출")
    y = _cfs(nonstandard_buyback + [disposal])
    assert y.treasury_disposal_amount == 500 and y.source_accounts["treasury_disposal_amount"] == "자기주식처분"
    assert y.buyback_amount == 1_811_775_000_000

    # 미매칭 필드 → NULL + 플래그 (0으로 채우지 않음)
    y = _cfs([r for r in fin if "BasicEarnings" not in r["account_id"] and r["account_nm"] != "기본주당이익"])
    assert y.eps is None and "계정 미매칭: eps" in y.flags


def test_no_financials_currency_and_fiscal_month_flags():
    y = normalize_year(2024, None, None, _load("alot"), _load("stock"))
    assert "재무제표 없음" in y.flags and y.fs_div is None
    assert y.capex is None and y.buyback_amount is None and y.dps == 1446

    y = _cfs(_edit(_rows("fnltt_cfs"), lambda r: True, currency="USD"))
    assert "비원화(USD)" in y.flags and y.controlling_net_income is None and y.eps is None and y.dps is None

    y = _cfs(alot=_edit(_rows("alot"), lambda r: True, stlm_dt="2024-03-31"), stock=_edit(_rows("stock"), lambda r: True, stlm_dt="2024-03-31"))
    assert y.stlm_dt == date(2024, 3, 31) and "비12월결산(3월)" in y.flags
    y = _cfs(alot=_edit(_rows("alot"), lambda r: True, stlm_dt=""), stock=_edit(_rows("stock"), lambda r: True, stlm_dt=""))
    assert y.stlm_dt is None and "결산일 미상" in y.flags


# ── 통합: dart_raw_reports → stock_annual_financials ──────────────────────

NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)


def _raw(corp_code, stock_code, endpoint, year, fs_div, status, payload):
    return DartRawReport(
        corp_code=corp_code, endpoint=endpoint, bsns_year=year, reprt_code="11011", fs_div=fs_div,
        stock_code=stock_code, status=status, payload=payload, fetched_at=NOW,
    )


@pytest.fixture
def seeded(db):
    """005930: 2024 CFS+OFS 000 / 2023 CFS 013·OFS 000 / 2022 배당만 000 / 2021 전부 013. 999999: 티커 미등록."""
    fin, alot, stock = _rows("fnltt_cfs"), _rows("alot"), _rows("stock")
    ofs = [r for r in fin if "OwnersOfParent" not in r["account_id"]]
    raws = [
        ("CFS", 2024, ENDPOINT_FINANCIALS, "000", fin), ("OFS", 2024, ENDPOINT_FINANCIALS, "000", ofs),
        ("", 2024, ENDPOINT_DIVIDENDS, "000", alot), ("", 2024, ENDPOINT_SHARES, "000", stock),
        ("CFS", 2023, ENDPOINT_FINANCIALS, "013", []), ("OFS", 2023, ENDPOINT_FINANCIALS, "000", ofs),
        ("CFS", 2022, ENDPOINT_FINANCIALS, "013", []), ("OFS", 2022, ENDPOINT_FINANCIALS, "013", []),
        ("", 2022, ENDPOINT_DIVIDENDS, "000", alot), ("", 2022, ENDPOINT_SHARES, "013", []),
        ("CFS", 2021, ENDPOINT_FINANCIALS, "013", []), ("", 2021, ENDPOINT_DIVIDENDS, "013", []),
    ]
    with db.session_scope() as s:
        repo = DartRawReportRepository(s)
        for fs_div, year, endpoint, status, payload in raws:
            repo.upsert(_raw("00126380", "005930", endpoint, year, fs_div, status, payload))
        repo.upsert(_raw("00999999", "999999", ENDPOINT_DIVIDENDS, 2024, "", "000", alot))
        ticker = TickerRepository(s).save(Ticker(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK, data_source=DataSource.PYKRX.value))
        s.flush()
        return ticker.id


def test_normalizer_writes_annual_rows(db, seeded):
    client = MagicMock(spec=DartFinancialClient)
    client.corp_code_of.side_effect = {"005930": "00126380"}.get
    normalizer = DartFinancialNormalizer(db, client)

    r = normalizer.normalize(["005930", "000000"])
    assert (r.companies, r.years_written, r.skipped_unmapped) == (1, 3, 1)

    with db.session_scope() as s:
        rows = {row.fiscal_year: row for row in StockAnnualFinancialRepository(s).find_by_tickers([seeded])[seeded]}
        assert sorted(rows) == [2022, 2023, 2024]
        assert rows[2024].fs_div == "CFS" and rows[2024].controlling_net_income == Decimal("33621363000000")
        assert rows[2024].issued_shares == 6_792_669_250 and rows[2024].flags == []
        assert rows[2023].fs_div == "OFS" and "별도재무제표" in rows[2023].flags and "배당사항 없음" in rows[2023].flags
        assert rows[2022].fs_div is None and "재무제표 없음" in rows[2022].flags and rows[2022].dps == 1446

    # 종목 미지정 → 원본의 (corp_code, stock_code) 전체. 티커 미등록 회사는 건너뜀. 재실행은 UPSERT.
    r = normalizer.normalize()
    assert (r.companies, r.years_written, r.skipped_no_ticker) == (1, 3, 1)
