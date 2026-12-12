# 주주환원 우량주 스크리너 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** DART 재무·배당·주식총수를 genie DB에 원본 저장·정규화하고, 주주환원 지표·필터·점수를 계산해 `results.xlsx`(4시트)와 콘솔 요약을 출력한다.

**Architecture:** 수집(`DartFinancialClient` → `DartFinancialCollector` → `dart_raw_reports`) → 정규화(`DartFinancialNormalizer` → `stock_annual_financials`) → 스크리닝(`KrDataProvider` → `adjust` → `metrics` → `criteria` → `scoring` → `report`). 수집·정규화만 DB에 쓰고 스크리닝은 읽기 전용. 분할 보정은 조회 시점 계산.

**Tech Stack:** Python 3.12, SQLAlchemy, alembic, dependency_injector, tenacity, requests, OpenDartReader(고유번호 매핑만), pykrx 1.2.8, pandas, pydantic, PyYAML, openpyxl, matplotlib, pytest(SQLite 인메모리).

**Spec:** `docs/superpowers/specs/2026-12-12-shareholder-return-screener-design.md` (모든 규칙·공식의 근거. 각 태스크는 해당 절 번호를 참조한다)

## Global Constraints

- 커밋은 사용자 허락 후에만 한다 (CLAUDE.md). 실행 시작 시 "태스크마다 커밋"을 한 번 허락받고, 못 받으면 커밋 단계는 건너뛰고 변경을 쌓아 둔다.
- 각 태스크 끝: `uv run ruff check src/ tests/ scripts/` → `uv run mypy src/` → 해당 테스트 순서로 통과.
- DB 쓰기(마이그레이션 적용·수집 실행)는 대상 호스트를 `uv run python -c "from src.config import DatabaseConfig; print(DatabaseConfig().database_url)"`로 확인하고 사용자 승인 후. 테스트는 SQLite만 사용.
- 외부 API 키는 `OpenDartConfig().api_key`로만 읽고 출력하지 않는다. 테스트는 실제 DART/KRX를 호출하지 않는다(mock).
- 결측은 `None`(0과 구분, spec §8). 금액 단위는 원.
- DART 대상 연도는 `bsns_year >= 2015`(API 제공 시작). 사업보고서 `reprt_code = "11011"`만.
- 새 의존성: `openpyxl`, `pyyaml` (2026-12-12 승인됨). 그 외 추가 금지.
- JSON 컬럼은 `JSON().with_variant(JSONB(), "postgresql")` (SQLite 테스트 호환).
- 업서트는 기존 리포지토리 패턴(`sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_update`, SQLite 테스트에서도 동작) 그대로.
- 테스트 코드 ≤ 구현 2배, Integration 지향 (CLAUDE.md).

## Review Focus

1. **우선주 티커가 범위에 섞임** — 같은 회사가 보통주·우선주로 두 번 평가되면 안 된다. 보통주만 평가하고 우선주 시가총액은 합산만 한다 → Task 9 `test_provider_excludes_preferred_and_spac`.
2. **최신 사업연도 보고서가 아직 없는 회사** — Y를 as_of_year 이하에서 데이터가 있는 마지막 해로 잡고 플래그 `최신연도 결측(YYYY)`. 데이터 부족으로 떨어뜨리지 않는다 → Task 7 `test_latest_year_falls_back_with_flag`.
3. **DART 고유번호 매핑 실패(신규상장·코드 변경)·재무 데이터 전무** — 수집은 건너뛰고 카운트, 스크리닝은 데이터 부족 + 사유 `재무 데이터 없음` → Task 3 `test_unmapped_company_is_skipped`, Task 8 `test_no_records_is_data_insufficient`.
4. **DART 금액 문자열 변형** — `""`, `"-"`, `" 1,446 "`, `"-1811775000000"`을 None/정수로 바르게 파싱 → Task 4 `test_parse_amount_variants`.
5. **시가총액 스냅샷에 없는 종목(거래정지 등)** — 주주환원수익률·PBR만 MISSING, 다른 지표·판정은 정상. `min_market_cap`이 꺼져 있으면 분류에 영향 없음 → Task 7 `test_missing_snapshot_only_affects_market_metrics`.

---

### Task 1: 스키마 — 원본 캐시·정규화 테이블

**Files:**
- Modify: `src/database/models.py` (StockDailyCandle 앞에 두 모델 추가)
- Create: `alembic/versions/020_add_dart_raw_and_annual_financials.py`
- Create: `src/database/dart_raw_report_repository.py`
- Create: `src/database/stock_annual_financial_repository.py`
- Test: `tests/database/test_dart_financial_repositories.py`

**Interfaces:**
- Produces:
  - `DartRawReport` (`__tablename__ = "dart_raw_reports"`): PK `(corp_code String(8), endpoint String(32), bsns_year Integer, reprt_code String(5), fs_div String(3))`, `stock_code String(6)`, `status String(3)`, `payload JSON/JSONB (list[dict])`, `fetched_at DateTime(timezone=True)`. TimestampMixin 불필요.
  - `StockAnnualFinancial` (`"stock_annual_financials"`, TimestampMixin): PK `(ticker_id FK tickers.id, fiscal_year Integer)`, `stlm_dt Date?`, `fs_div String(3)?`, 금액 `Numeric(22,0)?`: `controlling_net_income, controlling_equity, total_cash_dividends, operating_cf, capex, buyback_amount, treasury_disposal_amount, total_borrowings, cash_and_short_term, net_debt, stock_comp_expense`, 주당 `Float?`: `eps, dps`, 주식수 `BigInteger?`: `issued_shares, treasury_shares`, `reported_payout_ratio Float?`, `source_accounts JSON`, `flags JSON (list[str])`, `normalized_at DateTime(timezone=True)`.
  - `DartRawReportRepository(session)`: `find_keys(corp_code: str) -> dict[tuple[str, int, str], tuple[str, datetime]]` (키 `(endpoint, bsns_year, fs_div)` → `(status, fetched_at)`), `find_by_corp(corp_code: str) -> list[DartRawReport]`, `upsert(report: DartRawReport) -> None`, `count_fetched_since(since: datetime) -> int`.
  - `StockAnnualFinancialRepository(session)`: `bulk_upsert(entities: list[StockAnnualFinancial]) -> None`, `find_by_tickers(ticker_ids: list[int]) -> dict[int, list[StockAnnualFinancial]]` (fiscal_year 오름차순).
- 마이그레이션: `revision = "020_dart_annual_financials"`, `down_revision = "019_infinite_buying"`. 신규 테이블 2개만 생성, 추가 인덱스는 `ix_dart_raw_reports_fetched_at`(예산 집계용) 하나. downgrade는 두 테이블 drop.

- [ ] **Step 1: 실패 테스트 작성** — `tests/database/test_dart_financial_repositories.py`

```python
def test_raw_report_upsert_overwrites_and_keys(session):
    repo = DartRawReportRepository(session)
    repo.upsert(DartRawReport(corp_code="00126380", endpoint="alotMatter", bsns_year=2024, reprt_code="11011",
                              fs_div="", stock_code="005930", status="013", payload=[], fetched_at=T1))
    repo.upsert(DartRawReport(..., status="000", payload=[{"se": "주당 현금배당금(원)"}], fetched_at=T2))
    keys = repo.find_keys("00126380")
    assert keys[("alotMatter", 2024, "")] == ("000", T2)
    assert repo.find_by_corp("00126380")[0].payload == [{"se": "주당 현금배당금(원)"}]
    assert repo.count_fetched_since(T2 - timedelta(seconds=1)) == 1

def test_annual_financial_upsert_and_find(session, kr_ticker_id):
    repo = StockAnnualFinancialRepository(session)
    repo.bulk_upsert([_annual(kr_ticker_id, 2023, eps=2131.0), _annual(kr_ticker_id, 2024, eps=4950.0)])
    repo.bulk_upsert([_annual(kr_ticker_id, 2024, eps=4951.0, flags=["별도재무제표"])])
    rows = repo.find_by_tickers([kr_ticker_id])[kr_ticker_id]
    assert [r.fiscal_year for r in rows] == [2023, 2024]
    assert rows[1].eps == 4951.0 and rows[1].flags == ["별도재무제표"]
```

- [ ] **Step 2:** `uv run pytest tests/database/test_dart_financial_repositories.py -v` → FAIL (ImportError)
- [ ] **Step 3:** 모델 2개 + 리포지토리 2개 구현. `bulk_upsert`는 `(ticker_id, fiscal_year)` dedup 후 ON CONFLICT로 PK 외 전 컬럼 갱신(`StockIncomeStatementRepository.bulk_upsert` 패턴). `DartRawReportRepository.upsert`는 단건 ON CONFLICT(5개 PK)로 `status, payload, fetched_at, stock_code` 갱신.
- [ ] **Step 4:** 마이그레이션 020 작성 (019 형식 그대로, JSON 컬럼은 `postgresql.JSONB()`).
- [ ] **Step 5:** 테스트 PASS 확인 + `uv run alembic upgrade 019_infinite_buying:020_dart_annual_financials --sql`로 오프라인 SQL 생성만 확인(DB 미접속·미적용). 출력에 `CREATE TABLE dart_raw_reports`, `CREATE TABLE stock_annual_financials`가 있어야 한다.
- [ ] **Step 6: Commit** — `git add src/database/models.py src/database/dart_raw_report_repository.py src/database/stock_annual_financial_repository.py alembic/versions/020_add_dart_raw_and_annual_financials.py tests/database/test_dart_financial_repositories.py && git commit -m "feat(screener): DART 원본 캐시·연간 재무 정규화 테이블 추가"`

---

### Task 2: DART 원본 클라이언트

**Files:**
- Create: `src/providers/dart_financial_client.py`
- Test: `tests/providers/test_dart_financial_client.py`

**Interfaces:**
- Produces:
  - 상수 `ENDPOINT_FINANCIALS = "fnlttSinglAcntAll"`, `ENDPOINT_DIVIDENDS = "alotMatter"`, `ENDPOINT_SHARES = "stockTotqySttus"`, `REPRT_ANNUAL = "11011"`, `DART_MIN_YEAR = 2015`.
  - `@dataclass(frozen=True) DartResponse(status: str, message: str, rows: list[dict])` — `status`는 `"000"` 또는 `"013"`만 (그 외는 예외).
  - 예외: `DartQuotaExceededError`(020), `DartMaintenanceError`(800), `DartAuthError`(010/011/012/901), `DartApiError`(그 외 비정상: 100/101/900 등, 900은 재시도 후).
  - `class DartFinancialClient(config: OpenDartConfig, min_interval_sec: float = 0.2)`:
    - `corp_code_of(stock_code: str) -> str | None` — 내부 `OpenDartReader(config.api_key).find_corp_code(stock_code)`; 매핑 실패(ValueError/None) → None.
    - `fetch(endpoint: str, corp_code: str, bsns_year: int, fs_div: str | None = None) -> DartResponse` — `GET https://opendart.fss.or.kr/api/{endpoint}.json`, 파라미터 `crtfc_key, corp_code, bsns_year, reprt_code="11011"` + 재무제표만 `fs_div`. 재무제표 응답에서 `sj_div == "SCE"` 행 제거(spec §7.1). 호출 사이 `min_interval_sec` 보장(마지막 호출 시각 기준 sleep).
    - 재시도: `requests.RequestException`·HTTP 5xx·status `900`만 tenacity `stop_after_attempt(3)`, `wait_exponential(multiplier=2, min=2, max=10)`.

- [ ] **Step 1: 실패 테스트 작성** (`requests.get`을 `unittest.mock.patch`로 대체, sleep도 patch)

```python
def test_fetch_ok_drops_sce_rows(client, fake_get):
    fake_get.return_value = _json({"status": "000", "message": "정상", "list": [{"sj_div": "BS"}, {"sj_div": "SCE"}]})
    res = client.fetch(ENDPOINT_FINANCIALS, "00126380", 2024, "CFS")
    assert res.status == "000" and res.rows == [{"sj_div": "BS"}]
    assert fake_get.call_args.kwargs["params"]["fs_div"] == "CFS"
    assert fake_get.call_args.kwargs["params"]["reprt_code"] == "11011"

def test_fetch_no_data_returns_013(client, fake_get):
    fake_get.return_value = _json({"status": "013", "message": "조회된 데이타가 없습니다."})
    assert client.fetch(ENDPOINT_DIVIDENDS, "00126380", 2015).rows == []

@pytest.mark.parametrize("status,exc", [("020", DartQuotaExceededError), ("800", DartMaintenanceError),
                                        ("010", DartAuthError), ("011", DartAuthError), ("012", DartAuthError),
                                        ("901", DartAuthError), ("100", DartApiError)])
def test_fetch_error_statuses_raise_without_retry(client, fake_get, status, exc):
    fake_get.return_value = _json({"status": status, "message": "x"})
    with pytest.raises(exc):
        client.fetch(ENDPOINT_SHARES, "00126380", 2024)
    assert fake_get.call_count == 1

def test_fetch_retries_network_error_then_succeeds(client, fake_get):
    fake_get.side_effect = [requests.ConnectionError("boom"), _json({"status": "000", "message": "정상", "list": []})]
    assert client.fetch(ENDPOINT_SHARES, "00126380", 2024).status == "000"
    assert fake_get.call_count == 2
```

- [ ] **Step 2:** `uv run pytest tests/providers/test_dart_financial_client.py -v` → FAIL
- [ ] **Step 3:** 구현. `OpenDartReader` 생성은 `corp_code_of` 첫 호출 시 지연 생성(테스트에서 corpCode 다운로드 방지).
- [ ] **Step 4:** PASS 확인
- [ ] **Step 5: Commit** — `feat(screener): DART 재무·배당·주식총수 원본 클라이언트`

---

### Task 3: 증분 수집 서비스

**Files:**
- Create: `src/service/dart_financial_collector.py`
- Test: `tests/service/test_dart_financial_collector.py`

**Interfaces:**
- Consumes: Task 1 `DartRawReport`, `DartRawReportRepository`; Task 2 `DartFinancialClient`, `DartResponse`, 예외, 상수.
- Produces:
  - `@dataclass(frozen=True) CollectResult(companies: int, skipped_unmapped: int, calls: int, cached_skips: int, saved: int, stopped_reason: str | None)` — `stopped_reason ∈ {None, "budget", "quota", "maintenance"}`.
  - `class DartFinancialCollector(database: Database, client: DartFinancialClient)`:
    - `collect(stock_codes: list[str], years: list[int], daily_budget: int, refresh: bool = False, now: datetime | None = None) -> CollectResult`

규칙 (spec §7.2·7.3):
- 회사 순서 = 입력 `stock_codes` 순서(호출부가 시가총액 내림차순으로 넘김). 회사 단위로 3개 엔드포인트 × 연도 전부 처리 후 다음 회사.
- 캐시 skip: `find_keys`에 키가 있으면 호출 안 함. 예외 — `refresh=True`, 또는 status `013`이면서 `bsns_year == max(years)`이고 `fetched_at`이 7일 넘게 지난 경우.
- 재무제표 fs_div: 이 회사의 직전 성공 fs_div(캐시 포함, 기본 `CFS`)부터 시도, `013`이면 다른 쪽 시도. 두 결과 모두 저장.
- 예산: 시작 시 `count_fetched_since(오늘 00:00 KST)` + 이번 실행 호출 수가 `daily_budget` 이상이면 즉시 `stopped_reason="budget"`.
- `DartQuotaExceededError` → `"quota"`, `DartMaintenanceError` → `"maintenance"`로 즉시 중단(그때까지 저장분 유지). `DartAuthError`는 그대로 전파.
- 저장: 응답마다 `with database.session_scope()`로 `upsert` 1건(API 호출은 트랜잭션 밖).
- `years`는 `DART_MIN_YEAR` 미만 제거.

- [ ] **Step 1: 실패 테스트 작성** (client는 `MagicMock(spec=DartFinancialClient)`, `fetch.side_effect`로 키별 응답)

```python
def test_collects_all_endpoints_and_skips_cached_on_rerun(db, collector, client):
    r1 = collector.collect(["005930"], [2023, 2024], daily_budget=1000)
    assert r1.calls == 6 and r1.saved == 6            # 3 endpoints × 2 years, CFS 성공
    r2 = collector.collect(["005930"], [2023, 2024], daily_budget=1000)
    assert r2.calls == 0 and r2.cached_skips == 6

def test_falls_back_to_ofs_when_cfs_is_013(...):
    # CFS → 013, OFS → 000 : 두 행 저장, 다음 해는 OFS부터 시도
    assert fs_divs_called == ["CFS", "OFS", "OFS"]

def test_quota_error_stops_and_keeps_saved(...):
    # 4번째 호출에서 DartQuotaExceededError
    assert result.stopped_reason == "quota" and result.saved == 3

def test_budget_stops_before_exceeding(...):
    assert collector.collect([...], [2024], daily_budget=2).calls == 2
    # stopped_reason == "budget"

def test_auth_error_propagates(...):
    with pytest.raises(DartAuthError): collector.collect(["005930"], [2024], daily_budget=10)

def test_unmapped_company_is_skipped(...):   # Review Focus 3
    client.corp_code_of.return_value = None
    assert collector.collect(["999990"], [2024], daily_budget=10).skipped_unmapped == 1

def test_latest_year_013_rechecked_after_7_days(...):
    # 2024 alotMatter 013, fetched_at = now - 8일 → 재호출 / now - 3일 → skip
```

- [ ] **Step 2:** FAIL 확인 → **Step 3:** 구현 → **Step 4:** `uv run pytest tests/service/test_dart_financial_collector.py -v` PASS
- [ ] **Step 5: Commit** — `feat(screener): DART 재무 증분 수집 서비스 (예산·한도 중단)`

---

### Task 4: 정규화 (계정 매핑)

**Files:**
- Create: `tests/fixtures/dart/005930_2024_fnltt_cfs.json`, `005930_2024_alot.json`, `005930_2024_stock.json`
- Create: `src/service/dart_financial_normalizer.py`
- Test: `tests/service/test_dart_financial_normalizer.py`

**Interfaces:**
- Consumes: Task 1 모델·리포지토리, Task 2 상수.
- Produces:
  - `parse_amount(value: object) -> int | None` — 공백·콤마 제거, `""`/`"-"`/None → None, 부호 유지.
  - `@dataclass(frozen=True) NormalizedYear` — `StockAnnualFinancial`의 값 컬럼과 같은 이름·타입(+`fiscal_year`, `flags: list[str]`, `source_accounts: dict[str, str]`).
  - `normalize_year(fiscal_year: int, financials: DartResponse | None, fs_div: str | None, dividends: DartResponse | None, shares: DartResponse | None) -> NormalizedYear` — 순수 함수.
  - `class DartFinancialNormalizer(database: Database, client: DartFinancialClient)`: `normalize(stock_codes: list[str] | None = None) -> NormalizeResult(companies: int, years_written: int)` — 원본을 corp별로 읽어 연도별 CFS(000) 우선·없으면 OFS(000) 선택 → `normalize_year` → ticker_id 매핑(tickers.ticker == stock_code) → `bulk_upsert`. 회사마다 독립 session_scope.

매핑 규칙은 spec §5.1 계정 표와 §8을 그대로 따른다. 구현 시 확정할 값:
- 계정 매칭 순서: `account_id` 목록 → `account_nm`(공백 제거) 정규식. IS에 없으면 CIS.
- 유출 항목(`capex`, `buyback_amount`, `treasury_disposal_amount`)은 `abs()`.
- OFS면 지배주주 값 = `ifrs-full_ProfitLoss` / `ifrs-full_Equity` + flag `별도재무제표`.
- 배당: `se`(공백 제거)가 `주당현금배당금(원)`이고 `stock_knd == "보통주"` → dps, `현금배당금총액(백만원)` × 1,000,000 → total_cash_dividends, `현금배당성향` 포함 행 → reported_payout_ratio. 보고서 000인데 값이 `-` → 0. 보고서 013/None → None + flag `배당사항 없음`. 배당총액 미매칭 시 CF `ifrs-full_DividendsPaidClassifiedAsFinancingActivities`(abs) + flag `배당총액=현금흐름표 지급액`.
- 주식수: `se == "합계"` 행(없으면 `보통주`)의 `istc_totqy`, `tesstk_co`.
- `stlm_dt`: 주식총수 → 배당사항 행의 `stlm_dt`, 둘 다 없으면 None + flag `결산일 미상`. 월 ≠ 12면 flag `비12월결산(M월)`.
- 자사주 매입·처분: CF에 매칭 행 자체가 없으면 0, 행은 있는데 값 None이면 None.
- 순차입금: spec §8 공식, 리스부채 제외. 차입금 계정 0개면 borrowings=0, 현금 계정 0개면 net_debt=None + flag `현금 계정 미매칭`.
- 미매칭 필드: None + flag `계정 미매칭: <필드명>`. `currency != "KRW"` 행이 있으면 flag `비원화(<통화>)` 후 금액 필드 None.

- [ ] **Step 1: 픽스처 생성** — 일회성 스니펫(커밋하지 않음)으로 삼성전자(`corp_code=00126380`) 2024 사업보고서 3개 API를 1회씩 호출해 `list`를 저장. 재무제표는 SCE 제외. 키는 출력하지 않는다. (DART 3회 호출)
- [ ] **Step 2: 실패 테스트 작성**

```python
def test_parse_amount_variants():                 # Review Focus 4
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
    assert y.total_cash_dividends == 9_810_767_000_000
    assert y.reported_payout_ratio == 29.20
    assert y.issued_shares == 6_792_669_250 and y.treasury_shares == 33_750_000
    assert y.cash_and_short_term == 112_614_913_000_000
    assert y.total_borrowings >= 17_122_894_000_000 and y.net_debt < 0
    assert y.stlm_dt == date(2024, 12, 31) and y.fs_div == "CFS"
    assert y.source_accounts["capex"] == "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"

def test_ofs_uses_profit_loss_and_flags():        # 합성: 픽스처에서 OwnersOfParent 행 제거, fs_div="OFS"
    assert "별도재무제표" in y.flags and y.controlling_net_income == 34_451_351_000_000

def test_nonstandard_account_name_matched():      # 합성: CAPEX 행 account_id를 "-표준계정코드 미사용-"로
    assert y.capex == 51_406_355_000_000 and y.source_accounts["capex"] == "유형자산의취득"

def test_dividend_dash_is_zero_and_missing_report_is_none():
    # alot 000 + 주당 현금배당금 thstrm "-" → dps == 0 ; dividends=None → dps is None and "배당사항 없음" in flags

def test_normalizer_writes_annual_rows(db, ...):  # 원본 3건 시드 → normalize(["005930"]) → find_by_tickers 1행
```

- [ ] **Step 3:** FAIL 확인 → **Step 4:** 구현 → **Step 5:** `uv run pytest tests/service/test_dart_financial_normalizer.py -v` PASS
- [ ] **Step 6: Commit** — 픽스처 포함. `feat(screener): DART 원본 → 연간 재무 정규화`

---

### Task 5: 시가총액·수집 스크립트·주간 job

**Files:**
- Modify: `src/providers/pykrx_ticker_client.py` (메서드 추가)
- Modify: `src/container.py` (client/collector/normalizer 등록)
- Create: `scripts/collect_dart_financials.py`
- Modify: `src/scheduled_tasks/tasks.py`, `src/scheduled_tasks/schedules.py`
- Test: `tests/providers/test_pykrx_ticker_client.py`(추가), `tests/scheduled_tasks/test_dart_financial_task.py`, `tests/scripts/test_backfill_scripts.py`(추가)

**Interfaces:**
- Consumes: Task 3 `DartFinancialCollector.collect`, Task 4 `DartFinancialNormalizer.normalize`.
- Produces:
  - `@dataclass(frozen=True) MarketCapRow(ticker: str, close: float, market_cap: float, listed_shares: int)`
  - `PykrxTickerClient.fetch_market_cap(base_date: date) -> list[MarketCapRow]` — `ensure_krx_login()` 선행, `stock.get_market_cap(yyyymmdd, market="ALL")`(컬럼 `종가, 시가총액, 상장주식수`), 빈 응답 → `EmptyPykrxResponseError`(기존 재시도 데코레이터 동일 정책).
  - DI: `dart_financial_client = providers.Singleton(DartFinancialClient, opendart_config)`, `dart_financial_collector = providers.Factory(DartFinancialCollector, database=database, client=dart_financial_client)`, `dart_financial_normalizer = providers.Factory(DartFinancialNormalizer, database=database, client=dart_financial_client)`.
  - `default_as_of_year(today: date) -> int` (`src/service/dart_financial_collector.py`에 둠): 4월 1일 이후면 `today.year - 1`, 이전이면 `today.year - 2`.
  - 스크립트 CLI: `--years 10`, `--as-of-year`(기본 `default_as_of_year`), `--tickers 005930,033780`, `--budget 15000`, `--refresh`, `--normalize-only`. 대상 = active KR_STOCK 보통주(`preferred_stock.is_preferred` 제외), 이름에 `스팩` 제외. 순서 = 최근 영업일 `fetch_market_cap` 시가총액 내림차순; `KrxAuthError`/`EmptyPykrxResponseError`면 WARNING 로그 후 종목코드 순. 수집 후 같은 대상에 `normalize()`. 연도 = `as_of_year - years .. as_of_year`.
  - job `collect_dart_financials_weekly` — `@db_scoped @inject`, `CronTrigger(day_of_week="sat", hour=6, minute=0)`, years=`[default_as_of_year(today)]`, budget 3,000, 수집 후 정규화. `DartAuthError` 등 예외 → `mark_rollback_only()` + Slack `"DART 재무 수집 실패: {e}"`. `stopped_reason`이 `"quota"`/`"maintenance"`면 Slack 경고.

- [ ] **Step 1: 실패 테스트 작성**

```python
def test_fetch_market_cap_parses_columns(krx_login):           # tests/providers 기존 conftest의 로그인 mock 사용
    with patch("src.providers.pykrx_ticker_client.stock.get_market_cap", return_value=_df_samsung()):
        rows = PykrxTickerClient().fetch_market_cap(date(2026, 12, 11))
    assert rows[0] == MarketCapRow("005930", 51900.0, 309831714345000.0, 5969782550)

def test_default_as_of_year():
    assert default_as_of_year(date(2026, 3, 31)) == 2024 and default_as_of_year(date(2026, 4, 1)) == 2025

def test_weekly_job_alerts_slack_on_auth_error(...):           # collector.collect.side_effect = DartAuthError("011")
    assert "DART 재무 수집 실패" in slack.send_status.call_args.args[0]

def test_collect_script_commits(file_db, monkeypatch):         # 기존 file_db 패턴: client mock이 모든 호출에 삼성 픽스처(000) 반환
    # argv: --tickers 005930 --years 10 --as-of-year 2025  (2015..2025 = 11개 연도, CFS 성공이라 OFS 호출 없음)
    # 새 세션에서 dart_raw_reports 행 수 == 33, stock_annual_financials 행 수 == 11
```

- [ ] **Step 2:** FAIL → **Step 3:** 구현 → **Step 4:** 위 테스트 PASS + `uv run pytest tests/test_container.py -v`
- [ ] **Step 5: Commit** — `feat(screener): DART 재무 수집 스크립트·주간 job·시가총액 조회`

---

### Task 6: 스크리너 모델·설정·분할 보정

**Files:**
- Modify: `pyproject.toml`, `uv.lock` (`uv add openpyxl pyyaml`)
- Create: `src/service/shareholder_screener/__init__.py`, `models.py`, `config.py`, `default_config.yaml`, `adjust.py`
- Test: `tests/service/shareholder_screener/__init__.py`, `test_config.py`, `test_adjust.py`

**Interfaces:**
- Produces (`models.py`, 전부 `@dataclass(frozen=True)`):
  - `AnnualRecord(fiscal_year: int, stlm_dt: date | None, fs_div: str | None, controlling_net_income, controlling_equity, eps, dps, total_cash_dividends, issued_shares, treasury_shares, operating_cf, capex, buyback_amount, treasury_disposal_amount, net_debt, reported_payout_ratio, stock_comp_expense: float | None, fy_close: float | None, flags: tuple[str, ...], source_accounts: Mapping[str, str])` — 금액·주당·주식수 모두 `float | None`, `fy_close`=결산일 원종가.
  - `CompanyData(code: str, name: str, sector: str | None, is_financial: bool, is_reit: bool, records: tuple[AnnualRecord, ...], price_factors: Mapping[int, float | None])` — `price_factors[fiscal_year] = adj_close/close`(결산일 이전 마지막 거래일).
  - `MarketSnapshot(close: float, market_cap: float, as_of: date)`
  - `AdjustedYear(record: AnnualRecord, g: float, eps: float | None, dps: float | None, issued_shares: float | None, treasury_shares: float | None)`
  - `class MetricStatus(str, Enum): OK="ok", MISSING="missing", UNCOMPUTABLE="uncomputable"`; `MetricValue(value: float | None, status: MetricStatus, note: str | None = None)`; `MetricSet = dict[str, MetricValue]`
  - `Classification = Literal["통과", "탈락", "데이터 부족"]`; `CriterionOutcome(status: Literal["통과", "탈락", "미적용", "데이터 부족"], reason: str | None)`
  - `CompanyResult(company: CompanyData, adjusted: Mapping[int, AdjustedYear], latest_year: int | None, metrics: MetricSet, outcomes: Mapping[str, CriterionOutcome], classification: Classification, reason_text: str, score: float | None, flags: tuple[str, ...])`
  - `ScreenResult(rows: tuple[CompanyResult, ...], as_of_year: int, years: int)`
- `config.py`: pydantic `ScreenerConfig`(spec §11.1 YAML 구조 그대로: `years, dart{daily_budget,min_interval_sec}, criteria{<name>: {enabled, value}}, uncomputable_policy: Literal["fail","skip"], max_missing_years, eps_vs_income_gap_flag, split_detection_band: tuple[float,float], net_debt{include_lease}, financial_sector{sector_name_keywords, industry_code_prefixes, exclude_industry_codes}, financial_criteria: dict, scoring{weights: dict[str, float]}`), `load_config(path: Path | None) -> ScreenerConfig`(None → `default_config.yaml`). 알 수 없는 criteria 키·weights 키는 ValidationError.
- `adjust.py`: `adjust(company: CompanyData, band: tuple[float, float], share_tolerance: float = 0.10) -> tuple[dict[int, AdjustedYear], list[str]]` — spec §9.1 알고리즘:

```
years 오름차순 y_1..y_k, 각 f_i = price_factors.get(y_i); 오늘 지점 f_{k+1} = 1.0
i = k..1 역순으로, f_i가 None이면 g_i = g_{i+1}(없으면 1.0), flag "분할 보정 불가(y_i)", 비교 기준점은 그대로 유지
그 외 r = f_i / f_next(다음으로 f가 있는 지점, 최신은 오늘)
  big   = r < band[0] or r > band[1]
  small = not big and abs(r - 1) > 0.01
  s = shares_next / shares_i  (다음 지점이 오늘이거나 주식수 None이면 s=None)
  big   → 반영; s가 있고 |s·r − 1| > share_tolerance면 flag "분할 비율 불일치(y_i)"
  small → s가 있고 |s·r − 1| ≤ share_tolerance일 때만 반영; s가 있는데 불일치면 flag "보정 판정 불확실(y_i)"는
          r < 0.9 또는 r > 1.1인 경우만(작은 권리락 노이즈는 무플래그)
  g_i = g_next × (r if 반영 else 1.0)
보정: eps·dps × g, 주식수 ÷ g
```

- [ ] **Step 1:** `uv add openpyxl pyyaml` → `pyproject.toml`/`uv.lock` 변경 확인
- [ ] **Step 2: 실패 테스트 작성**

```python
def test_default_config_loads_spec_values():
    c = load_config(None)
    assert c.criteria["dps_decline_years_max"].value == 1 and c.criteria["earnings_cagr_min"].value == 0.05
    assert c.criteria["payout_ratio_range"].value == [0.20, 0.60] and c.criteria["min_market_cap"].enabled is False
    assert c.split_detection_band == (0.67, 1.5) and c.uncomputable_policy == "fail"

def test_unknown_criterion_key_rejected(tmp_path): ...  # pytest.raises(ValidationError)

def test_samsung_style_50_to_1_split():          # 2017 f=0.02 shares 1.47e8 eps 40,000 / 2018 f=1.0 shares 7.35e9 eps 900
    adj, flags = adjust(company, (0.67, 1.5))
    assert adj[2017].g == pytest.approx(0.02) and adj[2017].eps == pytest.approx(800)
    assert adj[2017].issued_shares == pytest.approx(7.35e9) and flags == []

def test_small_bonus_issue_matched_by_share_count():   # f 0.77→1.0, shares 1.0e7→1.3e7
    assert adj[2020].g == pytest.approx(0.77)

def test_rights_offering_not_adjusted():               # f 0.95→1.0, shares 1.0e7→1.2e7
    assert adj[2020].g == 1.0 and adj[2020].issued_shares == 1.0e7

def test_missing_factor_keeps_neighbor_and_flags():
    assert "분할 보정 불가(2016)" in flags

def test_split_ratio_mismatch_flagged():               # f 0.5→1.0, shares 1.0e7→1.0e7
    assert "분할 비율 불일치(2020)" in flags
```

- [ ] **Step 3:** FAIL → **Step 4:** 구현 (`default_config.yaml`은 spec §11.1 블록 그대로) → **Step 5:** PASS
- [ ] **Step 6: Commit** — `feat(screener): 스크리너 모델·설정·분할 보정`

---

### Task 7: 지표 계산

**Files:**
- Create: `src/service/shareholder_screener/metrics.py`
- Test: `tests/service/shareholder_screener/test_metrics.py`

**Interfaces:**
- Consumes: Task 6 모델·`ScreenerConfig`.
- Produces:
  - `METRIC_KEYS: tuple[str, ...] = ("dps_decline_count", "dps_cagr", "net_income_cagr", "eps_cagr", "eps_decline_count", "share_count_change_5y", "float_share_change_5y", "roe_avg_5y", "payout_ratio", "payout_ratio_5y", "fcf", "return_to_fcf_5y", "net_debt_change_5y", "net_debt_change_to_equity", "shareholder_return_ratio", "shareholder_return_ratio_5y", "shareholder_yield", "per", "pbr", "per_5y_avg", "per_vs_5y_avg", "sbc_to_buyback")`
  - `resolve_latest_year(adjusted: Mapping[int, AdjustedYear], as_of_year: int) -> tuple[int | None, list[str]]` — as_of 이하 최대 연도, as_of와 다르면 flag `최신연도 결측(as_of_year)`.
  - `cagr(start: float | None, end: float | None, periods: int) -> MetricValue` — 하나라도 None → MISSING, start ≤ 0 or end ≤ 0 → UNCOMPUTABLE(note `"적자"` 또는 `"0"`), 그 외 `(end/start)**(1/periods) - 1`.
  - `count_declines(series: Mapping[int, float | None], start: int, end: int, max_missing: int) -> MetricValue` — `start+1..end` 각 연도 t에서 t·t−1 둘 다 값이 있을 때만 비교, 결측 연도 수 > max_missing → MISSING.
  - `compute_metrics(company: CompanyData, adjusted: Mapping[int, AdjustedYear], snapshot: MarketSnapshot | None, as_of_year: int, years: int, cfg: ScreenerConfig) -> tuple[int | None, MetricSet, list[str]]`

공식은 spec §10 표 그대로. 구현 시 확정할 값:
- N년 지표(1~3): 연도 `Y−N..Y`(N+1개). CAGR periods = N. 5년 지표: `Y−5`와 `Y`, 합계·평균은 `Y−4..Y`(ROE는 `Y−5` 지분 필요).
- 순자사주매입 = `buyback_amount − treasury_disposal_amount`(하나라도 None이면 그 값 None).
- 배당성향 5년·환원/FCF·주주환원율 5년: 합계 비율. 분모 합 ≤ 0 → UNCOMPUTABLE.
- `per = snapshot.close / (eps_Y × g_Y)`(eps ≤ 0 → UNCOMPUTABLE), `pbr = snapshot.market_cap / controlling_equity_Y`, `per_5y_avg` = `Y−4..Y`에서 `fy_close / record.eps`(원값끼리, eps > 0만) 평균(유효 0개 → MISSING), `per_vs_5y_avg = per / per_5y_avg`.
- `shareholder_yield = (total_cash_dividends_Y + 순자사주매입_Y) / snapshot.market_cap`. snapshot None → `per, pbr, shareholder_yield, per_vs_5y_avg` MISSING.
- `float_share_change_5y`: (발행 − 자기) 보정값 기준.
- flag `자사주 효과 위주 성장`: eps_cagr·net_income_cagr 모두 OK이고 `eps_cagr − net_income_cagr > cfg.eps_vs_income_gap_flag`.
- `sbc_to_buyback`: KR은 항상 MISSING(note `"미국 전용"`).
- 결산월 변경 연도(인접 연도와 `stlm_dt` 월이 다름)는 CAGR 끝점·감소 비교에서 결측 취급 + flag `결산월 변경(YYYY)`.

- [ ] **Step 1: 실패 테스트 작성** (헬퍼 `_company(years={2014: dict(...), ...})`로 합성)

```python
def test_cagr_uncomputable_on_loss_start():
    assert cagr(-10, 100, 10).status is MetricStatus.UNCOMPUTABLE
    assert cagr(100, 259.37, 10).value == pytest.approx(0.10, abs=1e-4)

def test_decline_count_skips_one_missing_year():     # 2015..2025, 2019 결측, 2022만 감소
    assert count_declines(s, 2015, 2025, max_missing=1).value == 1
def test_two_missing_years_is_missing():
    assert count_declines(s2, 2015, 2025, max_missing=1).status is MetricStatus.MISSING

def test_roe_uses_average_equity():                   # NI 10, 지분 90→110 → 0.10 (5개년 동일)
    assert m["roe_avg_5y"].value == pytest.approx(0.10)

def test_return_to_fcf_uncomputable_when_fcf_sum_nonpositive(): ...
def test_payout_5y_is_ratio_of_sums(): ...            # Σ배당 30 / ΣNI 100 = 0.30 (한 해 적자 포함)

def test_latest_year_falls_back_with_flag():          # Review Focus 2: as_of 2025, 데이터는 2024까지
    y, m, flags = compute_metrics(c, adj, snap, 2025, 10, cfg)
    assert y == 2024 and "최신연도 결측(2025)" in flags

def test_missing_snapshot_only_affects_market_metrics():   # Review Focus 5
    _, m, _ = compute_metrics(c, adj, None, 2025, 10, cfg)
    assert m["shareholder_yield"].status is MetricStatus.MISSING and m["pbr"].status is MetricStatus.MISSING
    assert m["roe_avg_5y"].status is MetricStatus.OK

def test_buyback_only_growth_flagged(): ...           # EPS CAGR 8%, NI CAGR 2% → "자사주 효과 위주 성장"
```

- [ ] **Step 2:** FAIL → **Step 3:** 구현 → **Step 4:** PASS
- [ ] **Step 5: Commit** — `feat(screener): 주주환원 지표 계산`

---

### Task 8: 필터 판정·점수

**Files:**
- Create: `src/service/shareholder_screener/criteria.py`, `scoring.py`
- Test: `tests/service/shareholder_screener/test_criteria.py`, `test_scoring.py`

**Interfaces:**
- Consumes: Task 6 모델·설정, Task 7 `MetricSet`.
- Produces:
  - `CRITERIA_ORDER: tuple[str, ...] = ("dps_decline_years_max", "earnings_cagr_min", "share_count_change_5y_max", "roe_avg_5y_min", "payout_ratio_range", "return_to_fcf_5y_max", "min_market_cap")`
  - `CRITERIA_LABELS: dict[str, str] = {"dps_decline_years_max": "DPS 감소", "earnings_cagr_min": "이익 성장", "share_count_change_5y_max": "주식수 변화", "roe_avg_5y_min": "ROE", "payout_ratio_range": "배당성향", "return_to_fcf_5y_max": "환원/FCF", "min_market_cap": "시가총액"}`
  - `METRIC_LABELS: dict[str, str] = {"dps_decline_count": "DPS 감소", "net_income_cagr": "순이익 CAGR", "eps_cagr": "EPS CAGR", "share_count_change_5y": "주식수 변화율", "roe_avg_5y": "ROE", "payout_ratio": "배당성향", "return_to_fcf_5y": "환원/FCF"}` — 데이터 없음 사유는 `f"{METRIC_LABELS[k]} 데이터 없음"`(시가총액은 `"시가총액 데이터 없음"`), 계산 불가 사유는 `f"{METRIC_LABELS[k]} 계산 불가({note})"`.
  - `evaluate(company: CompanyData, metrics: MetricSet, snapshot: MarketSnapshot | None, cfg: ScreenerConfig) -> tuple[dict[str, CriterionOutcome], Classification, str]`
  - `score(passed: Sequence[tuple[str, MetricSet]], weights: Mapping[str, float]) -> dict[str, float]` — 0~100.

판정 규칙 (spec §11.2):
- 기준별 사용 지표: dps_decline → `dps_decline_count ≤ v`; earnings → `net_income_cagr ≥ v` **그리고** `eps_cagr ≥ v`; share → `share_count_change_5y ≤ v`; roe → `roe_avg_5y ≥ v`; payout → `v[0] ≤ payout_ratio ≤ v[1]`; return_to_fcf → `return_to_fcf_5y ≤ v`; min_market_cap → `snapshot.market_cap ≥ v`.
- 꺼짐 → `미적용`. 금융업이면 `return_to_fcf_5y_max` → `미적용`(사유 None).
- 지표 MISSING → `데이터 부족`(사유는 위 `METRIC_LABELS` 형식). UNCOMPUTABLE → `uncomputable_policy == "fail"`이면 `탈락`(사유 위 형식), `"skip"`이면 `미적용`.
- 분류: 데이터 부족 ≥1 → `데이터 부족`; 아니면 탈락 ≥1 → `탈락`; 아니면 `통과`. records가 비어 있으면 모든 켜진 기준 `데이터 부족`, 사유 `재무 데이터 없음`.
- 사유 문자열 = 탈락·데이터 부족 사유를 `CRITERIA_ORDER` 순으로 `"; "` 연결. 탈락 사유 형식(고정 문구):
  `DPS 감소 {n}회` / `순이익 CAGR {x:.1%}` / `EPS CAGR {x:.1%}` / `주식수 {x:+.1%}` / `ROE {x:.1%}` / `배당성향 {x:.1%}` / `환원/FCF {x:.2f}` / `시가총액 {억:,.0f}억`.
- 점수: 각 weights 키 지표를 통과 종목끼리 `pandas.Series.rank(pct=True)`(`share_count_change_5y`, `per_vs_5y_avg`는 `ascending=False`로 낮을수록 높은 순위). 종목별로 OK인 지표의 가중치만 합해 재정규화 후 ×100. OK 지표가 하나도 없으면 None.

- [ ] **Step 1: 실패 테스트 작성**

```python
def test_reason_string_lists_failures_in_order():
    outcomes, cls, reason = evaluate(c, m(dps_decline_count=3, roe_avg_5y=0.078), snap, cfg)
    assert cls == "탈락" and reason == "DPS 감소 3회; ROE 7.8%"

def test_data_insufficient_wins_over_fail(): ...         # dps MISSING + roe 탈락 → "데이터 부족"
def test_uncomputable_fails_by_default_and_skips_by_policy():
    assert "순이익 CAGR 계산 불가(적자)" in reason       # policy skip이면 earnings 미적용
def test_financial_sector_skips_fcf_criterion():
    assert outcomes["return_to_fcf_5y_max"].status == "미적용" and cls == "통과"
def test_no_records_is_data_insufficient():              # Review Focus 3
    assert cls == "데이터 부족" and reason == "재무 데이터 없음"

def test_score_percentile_weighted_and_renormalized():
    s = score([("A", m(dps_cagr=0.10, roe_avg_5y=0.20)), ("B", m(dps_cagr=0.05, roe_avg_5y=None))],
              {"dps_cagr": 0.5, "roe_avg_5y": 0.5})
    assert s["A"] == pytest.approx(100.0) and s["B"] == pytest.approx(50.0)
```

- [ ] **Step 2:** FAIL → **Step 3:** 구현 → **Step 4:** PASS
- [ ] **Step 5: Commit** — `feat(screener): 필터 판정·탈락 사유·백분위 점수`

---

### Task 9: 데이터 제공자·오케스트레이션

**Files:**
- Modify: `src/database/stock_daily_candle_repository.py` (메서드 추가)
- Create: `src/service/shareholder_screener/provider.py`, `service.py`
- Test: `tests/service/shareholder_screener/test_provider.py`, `test_service.py`, `tests/database/test_stock_daily_candle_repository.py`(추가)

**Interfaces:**
- Consumes: Task 1 `StockAnnualFinancialRepository`, Task 5 `PykrxTickerClient.fetch_market_cap`, Task 6~8 전부.
- Produces:
  - `StockDailyCandleRepository.find_last_on_or_before(ticker_ids: list[int], target_dates: list[date], lookback_days: int = 10) -> dict[tuple[int, date], StockDailyCandle]` — 고유 target_date마다 `date BETWEEN d−lookback AND d` 범위를 OR로 묶은 1쿼리, Python에서 (ticker, d)별 마지막 행 선택. 전구간 스캔 금지(2026-06-04 성능 교훈).
  - `class Market(str, Enum): KR="kr"; US="us"`
  - `class DataProvider(Protocol)`: `market: Market`; `load(universe: list[str] | None, as_of_year: int, years: int) -> list[CompanyData]`; `market_snapshot(codes: list[str]) -> dict[str, MarketSnapshot]`.
  - `class KrDataProvider(database: Database, pykrx_client: PykrxTickerClient, cfg: ScreenerConfig)` — 대상: active KR_STOCK, 보통주만, 이름 `스팩` 제외, `universe`가 있으면 그 코드만(없는 코드는 WARNING). `is_financial`: `sector_large_name`/`sector_mid_name`/`industry_name`에 키워드 포함 또는 `industry_code`가 접두 목록으로 시작, 단 `exclude_industry_codes` 접두면 False. `is_reit`: 이름에 `리츠`. `fy_close`·`price_factors`는 `find_last_on_or_before`(close>0 이고 adj_close not None일 때 factor). `market_snapshot`: 최근 영업일 `fetch_market_cap` → 보통주 close, 시가총액 = 보통주 + `common_code_of`로 매핑된 우선주 합. 단일 `session_scope` 안에서 읽기만.
  - `class ShareholderScreenerService(provider: DataProvider, cfg: ScreenerConfig)`: `screen(universe: list[str] | None, as_of_year: int, years: int) -> ScreenResult` — 회사별 `adjust → compute_metrics → evaluate`, 통과 종목만 `score`, flags = 기록 flags ∪ adjust ∪ metrics flags (+ `금융업`, `리츠`).
  - 조립: 설정이 실행 인자(`--config`)라 DI 컨테이너에 등록하지 않는다. `scripts/screen.py`가 `ApplicationContainer().database()`, `.pykrx_ticker_client()`와 `load_config()` 결과로 `KrDataProvider`·`ShareholderScreenerService`를 직접 만든다.

- [ ] **Step 1: 실패 테스트 작성** (SQLite `db` fixture에 tickers·annual·candles 시드, pykrx client는 MagicMock)

```python
def test_find_last_on_or_before_picks_last_trading_day(session): ...   # 12/31 휴장 → 12/30 행

def test_provider_excludes_preferred_and_spac(db):        # Review Focus 1
    codes = [c.code for c in KrDataProvider(db, pykrx, cfg).load(None, 2025, 10)]
    assert codes == ["005930"]                            # 005935(우선주)·"하나스팩10호" 제외
def test_snapshot_sums_preferred_market_cap(db):
    assert snap["005930"].market_cap == 309_831_714_345_000 + 40_000_000_000_000
def test_financial_detection_excludes_holding_company(db): ...   # 은행 True, 지주 64992 False

def test_service_end_to_end_classifies(db):               # 통과·탈락·데이터부족 각 1종 시드
    res = ShareholderScreenerService(provider, cfg).screen(None, 2025, 10)
    assert {r.company.code: r.classification for r in res.rows} == {"A00010": "통과", "B00020": "탈락", "C00030": "데이터 부족"}
    assert next(r for r in res.rows if r.classification == "통과").score == pytest.approx(100.0)
```

- [ ] **Step 2:** FAIL → **Step 3:** 구현 → **Step 4:** PASS
- [ ] **Step 5: Commit** — `feat(screener): 한국 데이터 제공자·스크리닝 오케스트레이션`

---

### Task 10: 엑셀·콘솔·차트 출력 + `screen.py`

**Files:**
- Create: `src/service/shareholder_screener/report.py`
- Create: `scripts/screen.py`
- Modify: `.gitignore` (`results*.xlsx`, `screening_output/`)
- Test: `tests/service/shareholder_screener/test_report.py`, `tests/scripts/test_screen_script.py`

**Interfaces:**
- Consumes: Task 6 `ScreenResult`, Task 9 서비스·제공자, Task 5 `default_as_of_year`, Task 6 `load_config`.
- Produces:
  - `SHEETS = ("통과", "전체", "데이터 부족·플래그", "연도별 원자료")`
  - `write_excel(result: ScreenResult, path: Path, raw_codes: set[str] | None = None) -> None` — `pd.ExcelWriter(path, engine="openpyxl")`. 연도별 원자료 대상 = `raw_codes`가 있으면 그 종목, 없으면 통과 종목.
  - `summary_lines(result: ScreenResult) -> list[str]` — 순서·형식 고정: `"전체 종목: {n}"`, `"통과: {n} / 탈락: {n} / 데이터 부족: {n}"`, 그다음 `CRITERIA_ORDER` 순으로 `f"{CRITERIA_LABELS[k]} 기준 탈락: {n}"`, 마지막 `"최종 통과: {n}"`.
  - `raw_table(row: CompanyResult) -> pd.DataFrame` — 연도별 원값·보정값·fs_div·매칭 계정·flags (콘솔·시트 공용).
  - `write_charts(result: ScreenResult, out_dir: Path) -> list[Path]` — 통과 종목별 `{code}.png`(EPS·DPS·주식수 보정값 3개 서브플롯, matplotlib Agg).
  - CLI: `uv run python scripts/screen.py --market kr --years 10 --config <path> [--tickers ...] [--as-of-year] [--output results.xlsx] [--charts]`. `--market us` → `SystemExit("미국 시장은 아직 구현되지 않았습니다 (DataProvider 자리만 존재)")`. `--tickers` 지정 시 콘솔에 종목별 `raw_table` 출력. DB 쓰기 없음.

시트 컬럼 (spec §12):
- 통과: 종목코드, 종목명, 업종, 시가총액, `METRIC_KEYS` 중 KR 표시 대상(`sbc_to_buyback` 제외) 값, 종합점수 — 점수 내림차순.
- 전체: 종목코드, 종목명, 업종, 분류, `CRITERIA_ORDER` 각 상태, 탈락 사유.
- 데이터 부족·플래그: 분류가 데이터 부족이거나 flags가 있는 종목 — 종목코드, 종목명, 분류, 부족 항목(데이터 부족 사유), 플래그(`"; "` 연결).
- 연도별 원자료: 종목코드, 연도, 결산일, 연결/별도, 지배주주순이익, EPS(원값), EPS(보정), DPS(원값), DPS(보정), 발행주식수(원값), 발행주식수(보정), 자기주식수, 영업CF, CAPEX, FCF, 자사주 매입, 자사주 처분, 배당총액, 순차입금, 보정계수 g, 매칭 계정, 플래그.

- [ ] **Step 1: 실패 테스트 작성**

```python
def test_write_excel_has_four_sheets_sorted_by_score(tmp_path):
    write_excel(result, tmp_path / "r.xlsx")
    book = pd.read_excel(tmp_path / "r.xlsx", sheet_name=None)
    assert list(book) == list(SHEETS)
    assert list(book["통과"]["종합점수"]) == sorted(book["통과"]["종합점수"], reverse=True)
    assert set(book["연도별 원자료"]["종목코드"]) == {"A00010"}

def test_summary_counts_failures_per_criterion():
    lines = summary_lines(result)                                # 통과 1·탈락 1(DPS)·데이터부족 1
    assert lines[0] == "전체 종목: 3" and "DPS 감소 기준 탈락: 1" in lines and lines[-1] == "최종 통과: 1"

def test_screen_script_writes_output(file_db, tmp_path, monkeypatch):   # pykrx mock, --tickers A00010
    module.main()  # argv: --market kr --years 10 --output tmp/r.xlsx --as-of-year 2025
    assert (tmp_path / "r.xlsx").exists()

def test_screen_script_us_market_exits():
    with pytest.raises(SystemExit, match="미국 시장"): ...
```

- [ ] **Step 2:** FAIL → **Step 3:** 구현 → **Step 4:** PASS + 전체 `uv run pytest tests/ -q`
- [ ] **Step 5: Commit** — `feat(screener): results.xlsx·콘솔 요약·추이 차트 출력과 screen.py`

---

### Task 11: 문서·결정 기록

**Files:**
- Create: `docs/shareholder-screener.md`
- Modify: `SOT/decisions.md`(최신순 상단), `docs/stock.md`(TODO), `docs/종목_선정_점수표.md`는 변경 없음

- [ ] **Step 1:** `docs/shareholder-screener.md` 작성 — 설치(`uv sync`), DART 키 발급(opendart.fss.or.kr 인증키 신청 → `config/genie/.env`의 `DART_API_KEY`), KRX 계정(`KRX_ID`/`KRX_PW`, 시가총액용), 실행(수집·스크리닝 CLI, 샘플 → 전체 순서), 지표 정의(spec §10 표), 설정 항목(spec §11.1), 알려진 한계(DART 2015년 이후만, 수정주가 2014년~, 계정명 편차·매칭 플래그, 일 한도 미확인·백필 약 6일, 비12월 결산 연도 키, 리츠·금융업 처리, 미국 미구현).
- [ ] **Step 2:** `SOT/decisions.md`에 `## 2026-12-12: 주주환원 스크리너 (DART 원본 캐시 + 전용 모듈)` — 배경, 핵심 결정(spec §1 결정 표, §7.2 연도별 자기 보고서, §8 무배당 0, §9.1 주식수 교차확인 보정), 알려진 한계.
- [ ] **Step 3:** `docs/stock.md` 스크리닝 TODO에 `[x] 주주환원 스크리너 (DART 재무·배당·주식총수 원본 캐시, results.xlsx)`와 후속 `[ ] 검증된 지표를 조건 필터(rule_screener)에 등록`, `[ ] 미국 SEC EDGAR 제공자` 추가.
- [ ] **Step 4: Commit** — `docs(screener): 사용 문서·결정 기록·TODO 갱신`

---

### Task 12: 배포·샘플 5종목 검증·전체 확장 (각 단계 사용자 승인 필수)

이 태스크는 코드가 아니라 운영이다. 각 단계 전에 대상과 영향을 보고하고 승인받는다.

- [ ] **Step 1:** 커밋된 브랜치로 태그 배포(`v*.*.*`) 승인 요청 → 배포 시 `deploy.sh`가 마이그레이션 020 적용(새 테이블 2개만). 서버에서 `uv run alembic current`로 `020_dart_annual_financials` 확인.
- [ ] **Step 2:** 서버(arm, `/home/ubuntu/genie-app`, `PATH=/home/ubuntu/.local/bin`)에서 샘플 수집 승인 요청: `uv run python scripts/collect_dart_financials.py --tickers 005930,105560,033780,035720,<KOSDAQ 별도 전용 1종> --years 10`. KOSDAQ 종목은 prod 조회(읽기)로 CFS `013`인 종목 중 선정.
- [ ] **Step 3:** `uv run python scripts/screen.py --market kr --years 10 --tickers <위 5종> --output /tmp/screen_sample.xlsx` → 원자료 표를 사업보고서와 대조(삼성 2018 분할 연속성, KB금융 FCF 미적용, 카카오 적자 CAGR 계산 불가, KOSDAQ 별도 플래그).
- [ ] **Step 4:** spec §18 미확인 8건 확정 — 배당 라벨 편차, 처분·유동성 차입금 계정 ID, 비12월 `bsns_year`, 수정주가 유상증자 반영 여부, 금융업 코드 형식, 종목 수, `SELECT pg_column_size(payload)` 합으로 용량 추정. 매핑 보정이 필요하면 코드 수정(테스트 추가) → 재배포 → `--normalize-only`. 결과를 spec·decisions에 기록.
- [ ] **Step 5:** 전체 백필 승인 요청(서버 nohup, 하루 예산 15,000, 약 6일, 로그 경로 보고) → 완료 후 전체 `screen.py` 실행, 결과 파일 전달, 서버 임시 파일 정리.
