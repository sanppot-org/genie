# 주주환원 우량주 스크리너 설계 (Shareholder Return Screener)

- 작성일: 2026-12-12
- 상태: 설계 초안 (사용자 승인 대기)
- 목적: KOSPI·KOSDAQ 상장사 전체의 최근 N년(기본 10년) 재무로 주주환원 지표를 계산해, 기준 통과 종목과 종목별 탈락 사유를 엑셀로 출력한다.

## 1. 배경 / 의도

장기투자 후보를 좁히는 **1차 필터**다. 매수 추천은 하지 않는다. "배당을 꾸준히 늘리고, 이익이 실제로 성장하고, 주식수를 늘리지 않으며, 번 돈(FCF) 안에서 환원하는" 회사를 기계적으로 골라내고, 떨어진 종목은 왜 떨어졌는지 한 줄로 보여 주는 것이 핵심 가치다.

genie에는 이미 종목 마스터·업종, 일봉(원주가+수정주가), 배당 이력(KIS), 자사주 현황·공시(DART), 손익(KIS), 65점 스크리너, 조건 필터 웹 화면이 있다. 하지만 이 스크리너에 필요한 **현금흐름(영업CF·CAPEX·자기주식 취득/처분), 지배주주순이익·지배주주지분, 순차입금, 연도별 DPS·배당총액**은 없다. 이번 작업의 대부분은 이 데이터를 DART에서 받아 정규화하는 일이다.

### 사용자 결정 (대화에서 확정)

| 항목 | 결정 |
|---|---|
| 구현 위치 | **genie에 통합** — 기존 DB·데이터·분할 보정 재사용, 새 DART 데이터도 genie DB에 저장 |
| 시장 범위 | **한국(KOSPI·KOSDAQ) 먼저.** 미국은 인터페이스와 미국 전용 지표 칸만 만들어 둔다 |
| 구현 방식 | **A: 전용 스크리너 모듈 + DART 원본 DB 저장 + 엑셀 출력** (기존 조건 필터 엔진 확장안 B는 보류) |
| 진행 순서 | 설계 승인 → 구현 → 샘플 5종목 end-to-end 검증 → 전체 종목 확장 |

## 2. 목표 / 비목표 / 안티목표

**목표**
- 지침의 13개 지표 계산(미국 전용 13번은 칸만), 7개 필터(각각 on/off), 백분위 가중 종합점수.
- 통과 / 탈락 / 데이터 부족 3분류 + 종목별 탈락 사유 문자열 + 품질 플래그.
- `results.xlsx` 4개 시트 + 콘솔 요약 + (선택) 종목별 추이 차트 PNG.
- 샘플 종목은 계산에 쓴 원자료(계정명·접수번호 포함)를 같이 출력해 사업보고서와 직접 대조 가능.
- 모든 기준값·가중치는 YAML 설정으로 변경 가능.

**비목표 (이번 범위 밖)**
- 미국 SEC EDGAR 수집·계산 (인터페이스만).
- 웹 화면·API 노출 (검증 후 조건 필터 지표 목록 등록을 후속 작업으로).
- 금융업 전용 기준(자본비율 등) — 설정 자리만.
- 기존 65점 스크리너·`stock_treasury_stocks`·KIS 배당 이력 변경.

**안티목표 (기술적으로 돌아가도 실패인 것)**
- 액면분할·무상증자를 반영하지 않아 주식수 감소·DPS 증가를 잘못 계산하는 것.
- 결측·적자·데이터 부족을 조용히 0이나 통과/탈락으로 처리하는 것 (genie의 "결측≠0" 원칙, 2026-05-30 결정).
- DART 호출 한도를 넘겨 키가 차단되거나, 기존 DART 수집 job(자사주·소각)을 굶기는 것.
- 원본 없이 가공값만 저장해 계정 매핑 규칙을 고칠 때마다 전 종목을 재수집해야 하는 구조.

## 3. 제약

- Python 3.12(repo 기준, 지침의 3.11+ 충족), pandas, requests, PyYAML, python-dotenv. genie 컨벤션(DI 컨테이너, SQLAlchemy, alembic, tenacity, ruff/mypy/pytest) 준수.
- API 키는 기존 `config/genie/.env`의 `DART_API_KEY`(`OpenDartConfig`) 재사용. 하드코딩 금지.
- **신규 의존성 (2026-12-12 사용자 승인)**: `openpyxl`(엑셀 쓰기, 미설치). `PyYAML`은 이미 간접 설치돼 있으나 직접 의존성으로 명시 추가.
- prod DB 쓰기(마이그레이션·수집)는 대상 호스트 확인 + 사용자 승인 후에만. `deploy.sh`가 배포 시 `alembic upgrade head`를 실행하므로 **태그 배포 = prod 스키마 변경**이다.
- KRX(pykrx) 시가총액 조회는 KRX 로그인이 필요하다(2026-12-11 비밀번호 만료 사고 참고 — 로그인 실패는 즉시 오류로 드러나야 한다).

## 4. 접근 방식 (Approaches)

| 안 | 내용 | 장점 | 단점 | 결정 |
|---|---|---|---|---|
| **A. 전용 모듈 + DART 원본 저장** | DART 응답 원본을 DB에 저장 → 정규화 테이블 → 전용 스크리너가 계산 → 스크립트가 엑셀 출력 | 탈락 사유·데이터 부족·금융업 예외·다지표 비율·백분위 점수를 지침대로 구현. 매핑 규칙 수정 시 재호출 불필요 | 웹 노출은 후속 | **채택** |
| B. 기존 조건 필터(`rule_screener`) 확장 | 새 지표를 `METRIC_REGISTRY`에 등록, 기준을 count/cagr/avg 조건으로 표현 | 웹 `/screening/filter`에서 바로 사용 | 엔진이 통과/불통과만 판정 — 사유·3분류·금융업 예외·비율 지표를 넣으려면 엔진 대수술. 엑셀도 별도 | 보류 (A 검증 후 지표만 등록) |
| C. 원본 없이 정규화값만 저장 | 수집 시 필요한 계정만 추출 저장 | 저장 공간 최소 | 계정 매핑을 고칠 때마다 전 종목 재수집(호출 한도상 수일) | 기각 |

## 5. 데이터 소스와 API 명세

표기: ✅ 공식 문서 확인 / 🔬 실제 응답 확인(삼성전자 corp_code 00126380, 2024 사업보고서, 2026-12-12) / ⚠️ 미확인

### 5.1 OpenDART (재무·배당·주식수)

공통: `GET https://opendart.fss.or.kr/api/{endpoint}.json`, 파라미터 `crtfc_key`, `corp_code`(8자리), `bsns_year`(4자리), `reprt_code`(`11011` 사업보고서 / `11012` 반기 / `11013` 1분기 / `11014` 3분기) ✅. **세 API 모두 `bsns_year` 2015년 이후만 제공** ✅ → 10년 지표(YoY 10개 = 11개 연도)는 2015~2025로 정확히 맞는다. 응답 래퍼 `status`, `message`, `list` ✅.

| API | 엔드포인트 | 추가 파라미터 | 사용 필드 |
|---|---|---|---|
| 고유번호 | `corpCode.xml` (zip 바이너리) ✅ | — | `corp_code`, `corp_name`, `stock_code`, `modify_date` ✅ — 기존 OpenDartReader가 이미 다운로드·메모리 캐시하므로 매핑은 그것을 재사용 |
| 단일회사 전체 재무제표 | `fnlttSinglAcntAll.json` ✅ | `fs_div` = `CFS`(연결) / `OFS`(별도) ✅ | `sj_div`(BS/IS/CIS/CF/SCE) ✅, `account_id`(XBRL 표준계정, 미사용 시 `-표준계정코드 미사용-`) ✅🔬, `account_nm` ✅, `thstrm_amount`/`frmtrm_amount`/`bfefrmtrm_amount`(사업보고서만 전전기) ✅, `currency` ✅, `rcept_no` ✅ |
| 배당에 관한 사항 | `alotMatter.json` ✅ | — | `se`, `stock_knd`, `thstrm`/`frmtrm`/`lwfr`, `stlm_dt` ✅ |
| 주식의 총수 현황 | `stockTotqySttus.json` ✅ | — | `se`(보통주/우선주/합계/비고) 🔬, `istc_totqy`(Ⅳ 발행주식총수), `tesstk_co`(Ⅴ 자기주식수), `distb_stock_co`(Ⅵ 유통주식수), `stlm_dt` ✅🔬 |

**재무제표 계정 매핑 (🔬 = 삼성 2024 CFS 응답에서 확인)**

| 정규화 필드 | 1순위 `account_id` | 2순위 `account_nm` 정규식(공백 제거 후) | 비고 |
|---|---|---|---|
| 지배주주순이익 | `ifrs-full_ProfitLossAttributableToOwnersOfParent` 🔬 (IS, 없으면 CIS) | `지배기업.*소유` | OFS는 지배/비지배 구분이 없으므로 `ifrs-full_ProfitLoss` 🔬 사용 + 플래그 |
| 지배주주지분 | `ifrs-full_EquityAttributableToOwnersOfParent` 🔬 | `지배기업.*소유주지분` | OFS는 `ifrs-full_Equity` 🔬 |
| EPS | `ifrs-full_BasicEarningsLossPerShare` 🔬 (기본주당이익, 원) | `기본주당(순)?이익` | 희석 EPS는 미사용 |
| 영업현금흐름 | `ifrs-full_CashFlowsFromUsedInOperatingActivities` 🔬 | `영업활동.*현금흐름` | |
| CAPEX | `ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities` 🔬 | `유형자산의취득` | 🔬 삼성은 **양수**로 기재 → 절댓값 사용 |
| 자사주 매입액 | `ifrs-full_PurchaseOfTreasuryShares` 🔬 | `자기주식의취득` | 🔬 삼성은 **음수**로 기재 → 절댓값 사용 |
| 자사주 처분액 | ⚠️ 미확인 | `자기주식의처분` | 이름 매칭 우선, 샘플 검증에서 ID 확정 |
| 현금성 자산 | `ifrs-full_CashAndCashEquivalents` 🔬, `ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents`(단기금융상품) 🔬 | `현금및현금성자산`, `단기금융상품` | |
| 차입금 | `ifrs-full_NoncurrentPortionOfNoncurrentLoansReceived`(장기차입금) 🔬, `ifrs-full_NoncurrentPortionOfNoncurrentBondsIssued`(사채) 🔬 | `단기차입금`(🔬 삼성은 비표준 ID), `유동성장기(차입금\|부채)` ⚠️, `유동성사채` ⚠️ | 리스부채는 기본 제외(설정) |

부호가 회사마다 다르므로(🔬 CAPEX 양수, 자기주식 취득 음수) 유출 항목은 **절댓값**으로 정규화한다. 어떤 계정(ID 또는 이름)으로 매칭됐는지는 필드별로 기록한다.

**배당사항 행 라벨 (🔬 삼성 2024)**: `주당 현금배당금(원)`(`stock_knd`=보통주/우선주), `현금배당금총액(백만원)`, `(연결)현금배당성향(%)`, `(연결)당기순이익(백만원)`, `(별도)당기순이익(백만원)`, `(연결)주당순이익(원)`. 값은 `1,446` 같은 콤마 문자열, 없으면 `-`. 단위는 라벨 괄호 안에 있다(백만원 → ×1,000,000). DPS는 연간 합계(삼성 2024 1,446 = 분기배당 합). ⚠️ 라벨 표기가 회사·연도마다 같은지는 미확인 → 공백 제거 + 정규식 매칭, 미매칭은 플래그.

**호출 한도 ⚠️**: 상태코드 `020`(요청 제한 초과) 설명에 "일반적으로 20,000건 이상의 요청"이라고만 있고 **기간(일 단위) 명시가 없으며 키마다 다르게 설정될 수 있다**고 적혀 있다 ✅. 초당 제한은 문서에 없다 ⚠️. → 설계는 한도를 모른다고 가정한다(§7.3).

**상태코드** ✅: `000` 정상, `010` 미등록 키, `011` 사용 불가 키, `012` 접근 불가 IP, `013` 조회 데이터 없음, `014` 파일 없음, `020` 요청 제한 초과, `021` 회사 수 초과, `100` 부적절한 값, `101` 부적절한 접근, `800` 시스템 점검, `900` 정의되지 않은 오류, `901` 개인정보 보유기간 만료 키.

### 5.2 pykrx (시가총액)

`pykrx.stock.get_market_cap(date, market="ALL")` → 인덱스 티커, 컬럼 `종가`, `시가총액`, `거래량`, `거래대금`, `상장주식수` ✅ (설치된 pykrx 1.2.8 소스 `website/krx/market/wrap.py` 확인 — KRX 전종목시세 `MKTCAP`, `LIST_SHRS`). 1회 호출로 전 종목. KRX 로그인 필요 → 기존 `ensure_krx_login()` 재사용. 보통주·우선주가 별도 티커로 나오므로 회사 시가총액 = 보통주 + 우선주 합(`preferred_stock.common_code_of` 재사용).

### 5.3 genie 기존 데이터 (재사용)

| 용도 | 출처 |
|---|---|
| 종목 범위·종목명 | `tickers` (KR_STOCK, active, KOSPI+KOSDAQ — `PykrxTickerClient`가 KONEX 제외) |
| 업종 표시·금융업 판별 | `tickers.industry_code`(KIS 표준산업분류 `std_idst_clsf_cd`), `sector_large/mid_name`(KIS 지수업종) ⚠️ 실제 값 형식 미확인 |
| 결산일 종가(과거 PER), 분할 보정 계수 | `stock_daily_candles.close`(원주가), `adj_close`(네이버 수정주가, 2014년~) |

## 6. 아키텍처

```
[수집]  scripts/collect_dart_financials.py  (+ 주 1회 증분 job)
   │  DartFinancialClient (requests, 원본 JSON + status 반환, throttle·backoff)
   │  DartFinancialCollector: 미수집 (corp, endpoint, year, fs_div)만 호출, 예산·020 중단
   ▼
 dart_raw_reports (원본 JSONB, 000/013 결과 캐시)
   │  DartFinancialNormalizer: 계정 매핑·부호·단위·연결/별도 선택 (DART 호출 없음, 재실행 가능)
   ▼
 stock_annual_financials (종목·연도별 as-reported 값 + 매칭 계정 + 플래그)

[스크리닝]  scripts/screen.py --market kr --years 10 --config ...   (DB 읽기 전용)
   │  KrDataProvider (DataProvider 구현): 정규화 테이블 + tickers + 일봉(분할 계수·결산일 종가) + pykrx 시가총액
   ▼
 shareholder_screener: adjust(분할 보정) → metrics(지표) → criteria(필터·사유·3분류) → scoring(백분위 점수)
   ▼
 report: results.xlsx (4시트) + 콘솔 요약 + (--charts) PNG
```

데이터 흐름은 단방향이다. 수집·정규화만 DB에 쓰고, 스크리닝은 읽기만 한다. 분할 보정은 저장하지 않고 **조회 시점에 계산**한다(새 분할이 생겨도 재수집 불필요 — 2026-06-04 2e 결정과 같은 원칙).

### 6.1 폴더 구조 (생성/수정 파일)

```
src/providers/dart_financial_client.py          # 신규: DART 3개 API 원본 호출 (corp_code 매핑은 OpenDartReader 재사용)
src/providers/pykrx_ticker_client.py            # 수정: fetch_market_cap(date) 추가 (ensure_krx_login 선행)
src/database/models.py                          # 수정: DartRawReport, StockAnnualFinancial 모델
src/database/dart_raw_report_repository.py      # 신규
src/database/stock_annual_financial_repository.py  # 신규
alembic/versions/0xx_add_dart_raw_and_annual_financials.py  # 신규 마이그레이션
src/service/dart_financial_collector.py         # 신규: 증분 수집 (청크별 session_scope, API 호출은 트랜잭션 밖)
src/service/dart_financial_normalizer.py        # 신규: 원본 → 정규화 (account_mapping 포함)
src/service/shareholder_screener/
    __init__.py
    config.py        # YAML 로드 + pydantic 검증 (기준·가중치·on/off)
    default_config.yaml
    models.py        # AnnualRecord, CompanyData, MarketSnapshot, MetricSet, ScreenResult (frozen dataclass)
    provider.py      # DataProvider Protocol + KrDataProvider (+ 미국은 Protocol만)
    adjust.py        # 분할·무상증자 보정 계수
    metrics.py       # 지표 순수 함수
    criteria.py      # 필터 평가 → 통과/탈락/데이터 부족 + 사유 문자열 + 플래그
    scoring.py       # 통과 종목 백분위 × 가중치
    report.py        # 엑셀 4시트, 콘솔 요약, 차트
    service.py       # 오케스트레이션
src/container.py                                # 수정: client/repo/service DI 등록
src/scheduled_tasks/ (tasks, schedules)         # 수정: 주 1회 증분 수집 job
scripts/collect_dart_financials.py              # 신규
scripts/screen.py                               # 신규
tests/providers/test_dart_financial_client.py
tests/service/test_dart_financial_collector.py
tests/service/test_dart_financial_normalizer.py   # 픽스처: 삼성 2024 응답 축약본 + 합성 변형
tests/service/shareholder_screener/test_adjust.py, test_metrics.py, test_criteria.py, test_scoring.py, test_service.py
docs/shareholder-screener.md                    # 지침의 README 역할 (genie 루트에 README가 없어 docs/에 둠)
SOT/decisions.md, docs/stock.md                 # 결정·TODO 갱신
pyproject.toml / uv.lock                        # openpyxl, pyyaml 추가 (승인됨)
```

### 6.2 DataProvider 인터페이스

```python
class DataProvider(Protocol):
    market: Market                                   # KR / US
    def load(self, universe: list[str] | None, as_of_year: int, years: int) -> list[CompanyData]: ...
    def market_snapshot(self, codes: list[str]) -> dict[str, MarketSnapshot]: ...  # 시가총액·현재가
```

`CompanyData` = 종목코드·이름·업종·금융업 여부·`list[AnnualRecord]`(as-reported) + 분할 계수 시계열 + 결산일 종가. 스크리너 핵심(adjust 이후)은 시장을 모른다. 미국은 `--market us` 시 "미구현" 오류로 명확히 종료하고, `AnnualRecord.stock_comp_expense`(주식보상비용) 칸과 지표 13번 칸은 한국에선 `None`/표시 생략.

## 7. 수집 설계

### 7.1 DB 스키마

**`dart_raw_reports`** — 원본 캐시
| 컬럼 | 타입 | 비고 |
|---|---|---|
| corp_code | String(8) | PK |
| endpoint | String(32) | PK. `fnlttSinglAcntAll` / `alotMatter` / `stockTotqySttus` |
| bsns_year | Integer | PK |
| reprt_code | String(5) | PK. 이번 범위는 `11011`만 |
| fs_div | String(3) | PK. 재무제표만 `CFS`/`OFS`, 나머지 `''` |
| stock_code | String(6) | 조회 편의 |
| status | String(3) | `000` 또는 `013`만 저장 (오류는 저장하지 않음) |
| payload | JSONB | `list` 원본. 재무제표는 SCE(자본변동표) 행 제외로 용량 절감 |
| fetched_at | DateTime | |

**`stock_annual_financials`** — 정규화 (as-reported, 원 단위)
PK `(ticker_id, fiscal_year)`. 컬럼: `stlm_dt`, `fs_div`(CFS/OFS), `controlling_net_income`, `controlling_equity`, `eps`, `dps`(보통주), `total_cash_dividends`, `issued_shares`(합계), `treasury_shares`(합계), `operating_cf`, `capex`, `buyback_amount`, `treasury_disposal_amount`, `total_borrowings`, `cash_and_short_term`, `net_debt`, `reported_payout_ratio`(DART 배당성향, 대조용), `stock_comp_expense`(미국용, KR NULL), `source_accounts` JSONB(필드별 매칭 account_id/이름·statement·rcept_no), `flags` JSONB(문자열 배열), `normalized_at`. 금액은 `Numeric(22,0)`, 주당값은 `Float`, 결측은 NULL(0과 구분).

### 7.2 호출 전략

- **연도별 자기 사업보고서의 당기값(as-reported)을 쓴다.** 후년 보고서의 전기·전전기 값은 쓰지 않는다. 이유: K-IFRS(IAS 33)상 후년 보고서의 전기 EPS는 분할을 소급 재작성하므로, 거기에 다시 분할 계수를 곱하면 이중 보정된다. 자기 보고서 값 + 결산일 분할 계수로 통일하면 규칙이 하나다.
- 회사당 호출: 재무제표 11회(2015~2025, CFS 우선 → `013`이면 그 해 OFS 재호출, 회사별로 마지막 성공 fs_div를 먼저 시도) + 배당 11회 + 주식총수 11회 ≈ **33~40회**.
- **규모 추정 ⚠️**: 보통주 약 2,400~2,500개사(실제 수는 prod `tickers`로 확인) × 약 35회 ≈ **8.5만 회 → 하루 예산 1.5만 회 기준 약 6일** 1회성 백필. 이후 증분은 연 1회 신규 사업연도 약 3회 × 2,500 ≈ 7,500회.
- **처리 순서**: 시가총액 내림차순 회사 단위(한 회사의 모든 연도를 끝내고 다음 회사). 백필 1일차에 상위 약 400개사가 완결돼 부분 스크리닝이 가능하다. `--tickers`로 샘플만 수집 가능.
- 호출량 절감안(보류): 사업보고서 1건에 3개년이 있으므로 3년 간격 호출로 1/3까지 줄일 수 있으나, 위 이중 보정 문제와 재작성 값 혼재 때문에 1차에선 쓰지 않는다.

### 7.3 한도·재시도·캐시

- **증분**: `dart_raw_reports`에 같은 키가 있으면 호출하지 않는다. 단 `013`(데이터 없음)이면서 최신 사업연도인 경우는 보고서 미제출일 수 있으므로 7일 지나면 재확인. 과거 연도는 `--refresh` 없이는 재호출하지 않는다(정정공시 반영은 `--refresh --years-from`).
- **예산**: 설정 `dart.daily_budget`(기본 15,000) — 당일 `fetched_at` 건수로 계산. 기존 DART job(자사주 현황·매입·소각) 몫을 남긴다.
- **속도**: 문서에 초당 제한이 없으므로 보수적으로 호출 간 `dart.min_interval_sec`(기본 0.2초).
- **재시도**: 네트워크 오류·5xx·`900`은 tenacity 지수 backoff 3회. `020`(한도 초과)·`800`(점검)은 **즉시 중단**하고 진행 상황 요약을 남긴다(다음 실행이 이어받음). `010`/`011`/`012`/`901`(키 문제)는 즉시 오류로 실패시키고 알림 — KRX 비밀번호 만료 사고처럼 조용히 skip하지 않는다.
- **트랜잭션**: API 호출은 트랜잭션 밖, 회사(또는 청크)마다 독립 `session_scope()` 커밋 — 손익계산서/소각 수집과 같은 패턴(idle-in-transaction·백필 무커밋 버그 회피).
- **정규화 단계**는 DART를 호출하지 않으므로 `--normalize-only`로 언제든 재실행.

### 7.4 증분 job

주 1회(예: 토 06:00) 최신 사업연도 미수집분만 수집하는 job을 `@db_scoped` 골격으로 추가. 예산은 별도 설정(기본 3,000). 실패 시 Slack 알림. 사업보고서는 3~4월(비12월 결산은 그 외)에 몰리므로 주 1회로 충분하다.

## 8. 정규화 규칙

- **연결/별도**: 연도별로 CFS가 있으면 CFS, 없으면 OFS. 사용한 쪽을 `fs_div`에 기록. 윈도우 안에서 CFS↔OFS가 바뀌면 플래그 `연결/별도 전환(YYYY)`.
- **OFS의 지배주주 값**: 비지배지분 개념이 없으므로 당기순이익·자본총계를 지배주주 값으로 쓰고 플래그 `별도재무제표`.
- **단위**: 재무제표는 원(`currency`=KRW 🔬), 배당총액은 백만원 → 원 환산. KRW 외 통화는 플래그 후 해당 연도 제외.
- **결측**: 매칭 실패 필드는 NULL + 플래그 `계정 미매칭: <필드>`. 0으로 채우지 않는다. 단 자사주 매입·처분은 현금흐름표에 해당 행이 아예 없으면 "거래 없음"으로 보고 0(플래그 없음), 행이 있는데 값이 `-`면 NULL.
- **배당의 무배당 vs 결측**: 배당 보고서가 있고(`000`) DPS·배당총액 행 값이 `-`이면 **무배당 = 0**으로 본다. 그해 배당 보고서가 `013`(없음)인데 재무제표는 있으면 **결측(NULL)** + 플래그 `배당사항 없음`. 따라서 한 해 배당을 쉰 회사는 DPS 감소로 잡히고(감소 필터 탈락), 기간 중 배당을 시작한 회사는 시작 연도 DPS가 0이라 DPS CAGR 계산 불가(→ 기본 탈락)로 처리된다. 무배당을 결측으로 두면 감소가 숨거나 데이터 부족으로 빠지는 왜곡이 생기기 때문이다.
- **배당총액 폴백**: `현금배당금총액` 미매칭 시 현금흐름표 `배당금의지급`(🔬 `ifrs-full_DividendsPaidClassifiedAsFinancingActivities`)으로 대체 + 플래그(현금 지급 기준이라 시점이 다름).
- **순차입금** = (단기차입금 + 유동성장기차입금 + 유동성사채 + 장기차입금 + 사채) − (현금및현금성자산 + 단기금융상품). 리스부채는 `net_debt.include_lease`(기본 false). 차입금 계정이 하나도 없으면 무차입으로 보고 0, 현금 계정이 없으면 NULL + 플래그.

## 9. 데이터 품질 규칙

### 9.1 액면분할·병합·무상증자 보정

- 결산일(`stlm_dt`) 이전 마지막 거래일의 `f_y = adj_close / close`(오늘 기준 누적 보정 계수, 2026-06-04 결정과 동일 정의)를 구한다.
- 연속 결산일 사이 계수 변화 `r_y = f_y / f_{y+1}`(최신 연도 다음은 오늘 f=1)와 같은 구간의 발행주식수 비율 `s_y = 주식수_{y+1} / 주식수_y`를 함께 보고 **주식수 변동형 이벤트**(분할·병합·무상증자·주식배당)인지 판정한다.
  - **큰 변화**(`r_y`가 밴드 `< 0.67` 또는 `> 1.5` 밖, 설정): 분할·병합으로 보고 무조건 반영. `s_y`가 `1/r_y`의 ±10% 밖이면 플래그 `분할 비율 불일치`.
  - **작은 변화**(밴드 안, `|r_y − 1| > 0.01`): `s_y`가 `1/r_y`의 ±10% 안일 때만 반영(소규모 무상증자·주식배당 — 예: 0.3주 무상증자는 r≈0.77, s≈1.3으로 일치). 일치하지 않으면 반영하지 않는다(유상증자 권리락 등 — 수정주가가 이를 조정했더라도 r≈0.95인데 s≈1.2라 불일치 → 진짜 희석이 주식수 변화율에 그대로 드러난다). 이 교차확인 덕분에 미확인 항목 5(네이버 수정주가의 유상증자 반영 여부)와 무관하게 동작한다.
  - 같은 해에 무상증자와 유상증자가 겹쳐 비율이 어긋나면 반영하지 않고 플래그 `보정 판정 불확실(YYYY)`.
- 보정 계수 `g_y` = 그 해 이후 반영된 이벤트 비율의 곱. 보정 주당값 = 원값 × `g_y`(EPS, DPS), 보정 주식수 = 원값 ÷ `g_y`.
- 결산일 수정주가가 없으면(2014년 이전·거래정지 등) `g=1` + 플래그 `분할 보정 불가`.

### 9.2 결산월·회계기준·결측 연도

- **비12월 결산**: `stlm_dt` 월이 12가 아니면 플래그 `비12월결산(M월)`. 연도 키는 DART `bsns_year`를 그대로 쓴다 ⚠️(비12월 결산사의 `bsns_year` 의미는 샘플로 확인). 윈도우 안에서 결산월이 바뀌면 플래그 `결산월 변경` + 그 해 값은 기간이 12개월이 아닐 수 있어 CAGR·감소 횟수 계산에서 제외.
- **회계기준**: 2015년 이후 상장사는 모두 K-IFRS라 기준 자체의 변경은 없다. 대신 위 연결/별도 전환과 결산월 변경을 "회계 기준 변화"로 표시한다.
- **결측 연도**: 윈도우 내부 결측이 `max_missing_years`(기본 1) 이하면 그 쌍만 건너뛰고 계산(감소 횟수는 결측 양옆을 비교하지 않음), 초과하면 데이터 부족. CAGR의 시작·끝 연도 결측은 데이터 부족.

### 9.3 적자·계산 불가·데이터 부족

- CAGR은 시작·끝 값이 모두 양수일 때만 계산. 아니면 값 "계산 불가" + 플래그 `CAGR 계산 불가(적자)`. 해당 필터는 **탈락**으로 판정하고 사유 "순이익 CAGR 계산 불가(적자)"를 남긴다(설정 `uncomputable_policy: fail|skip`, 기본 fail — 우량주 1차 필터 취지상 시작·끝 연도 적자는 탈락이 맞다고 판단).
- **데이터 부족**: 켜진 필터 중 하나라도 필요한 연도 수(10년 지표는 11개 연도, 5년 지표는 6개 연도)를 못 채우면 분류 = 데이터 부족(탈락시키지 않음). 계산 가능한 지표는 그대로 표시.
- **금융업**(은행·보험·증권 등): FCF·환원/FCF·순차입금 기준 미적용 + 플래그 `금융업`. 판별은 설정의 업종명 키워드·산업코드 접두로 하며, **지주회사(KSIC 64992)는 금융업에서 제외**(산업분류상 64(금융)에 속하지만 일반 지주사는 FCF 기준이 의미 있음). 정확한 코드 형식은 prod `tickers` 값으로 확정 ⚠️. 금융업 전용 기준은 `financial_criteria: {}` 자리만.
- **스팩**(종목명 `스팩`)은 범위에서 제외, **리츠**는 포함하되 플래그 `리츠`(배당성향 구조가 달라 대부분 탈락함을 표시).

## 10. 지표 정의

Y = 회사별 최신 사업연도(`--as-of-year` 이하에서 데이터가 있는 마지막 해, 최신 연도 결측 시 플래그), N = `--years`(기본 10). 주당값·주식수는 §9.1 보정값.

| # | 지표 | 정의 |
|---|---|---|
| 1 | DPS 감소 횟수 | Y−N+1..Y 각 연도에서 DPS < 전년 DPS인 해의 수 (N개 비교) |
| 2 | DPS CAGR | (DPS_Y / DPS_{Y−N})^(1/N) − 1 |
| 3 | 지배주주순이익 CAGR, EPS CAGR, EPS 감소 횟수 | 같은 방식. 두 CAGR 차이가 크면(EPS만 성장) 플래그 `자사주 효과 위주 성장` (EPS CAGR − 순이익 CAGR > 설정값, 기본 3%p) |
| 4 | 주식수 변화율(5년) | 발행주식총수_Y / 발행주식총수_{Y−5} − 1. 참고로 유통주식수 기준 변화율도 표시 |
| 5 | ROE 5년 평균 | Y−4..Y 각 연도 지배주주순이익 ÷ ((지배주주지분_t + 지배주주지분_{t−1}) / 2)의 산술평균 |
| 6 | 배당성향 | 최근: 배당총액_Y / 지배주주순이익_Y. 5년: Σ배당총액 / Σ지배주주순이익(Y−4..Y, 합계 비율 — 적자 연도에 평균이 튀는 것 방지) |
| 7 | FCF | 영업현금흐름 − CAPEX (연도별) |
| 8 | 환원/FCF(5년) | Σ(배당총액 + 자사주 매입액) / ΣFCF (Y−4..Y). ΣFCF ≤ 0이면 계산 불가 |
| 9 | 순차입금 변화(5년) | 순차입금_Y − 순차입금_{Y−5} (원) 및 지배주주지분_Y 대비 비율. 표시 전용 |
| 10 | 주주환원율 | (배당총액_Y + 순자사주매입_Y) / 지배주주순이익_Y. 순자사주매입 = 매입 − 처분. 5년 합계 비율도 표시 |
| 11 | 주주환원수익률 | (배당총액_Y + 순자사주매입_Y) / 현재 시가총액(보통주+우선주) |
| 12 | PER, PBR, PER 비교 | PER = 현재 보통주 종가 / (EPS_Y × g_Y). PBR = 현재 시가총액 / 지배주주지분_Y. 과거 PER_t = 결산일 원종가 / 원 EPS_t(같은 시점 기준이라 보정 불필요), EPS ≤ 0인 해 제외. 5년 평균 PER 대비 현재 PER 비율 표시 |
| 13 | (미국) 주식보상비용 ÷ 자사주 매입액 | 한국은 칸만, 값 없음 |

## 11. 필터·점수·설정

### 11.1 기본 설정 (`default_config.yaml`)

```yaml
years: 10
dart:
  daily_budget: 15000
  min_interval_sec: 0.2
criteria:                       # 각 기준 enabled로 on/off
  dps_decline_years_max:      {enabled: true, value: 1}
  earnings_cagr_min:          {enabled: true, value: 0.05}   # 지배주주순이익·EPS 둘 다
  share_count_change_5y_max:  {enabled: true, value: 0.0}
  roe_avg_5y_min:             {enabled: true, value: 0.10}
  payout_ratio_range:         {enabled: true, value: [0.20, 0.60]}   # 최근 연도 기준
  return_to_fcf_5y_max:       {enabled: true, value: 1.0}            # 금융업 미적용
  min_market_cap:             {enabled: false, value: null}          # 원
uncomputable_policy: fail       # CAGR·비율 계산 불가 시 fail | skip
max_missing_years: 1
eps_vs_income_gap_flag: 0.03
split_detection_band: [0.67, 1.5]
net_debt:
  include_lease: false
financial_sector:
  sector_name_keywords: [은행, 보험, 증권, 금융]   # ⚠️ prod 값으로 확정
  industry_code_prefixes: ["64", "65", "66"]       # ⚠️ 형식 확정 필요
  exclude_industry_codes: ["64992"]                 # 지주회사
financial_criteria: {}          # 금융업 전용 기준 자리
scoring:
  weights:                      # 통과 종목끼리 백분위 × 가중치
    dps_cagr: 0.2
    eps_cagr: 0.2
    roe_avg_5y: 0.2
    shareholder_yield: 0.2
    share_count_change_5y: 0.1  # 낮을수록 좋음
    per_vs_5y_avg: 0.1          # 낮을수록 좋음
```

### 11.2 판정

- 각 기준: 통과 / 탈락 / 미적용(꺼짐·금융업 예외) / 데이터 부족.
- 분류: 데이터 부족 기준이 하나라도 있으면 **데이터 부족**, 아니면 탈락 기준이 하나라도 있으면 **탈락**, 전부 통과·미적용이면 **통과**.
- 탈락 사유 문자열: 탈락 기준을 순서대로 `; `로 연결 (예: `DPS 감소 3회; ROE 7.8%; 주식수 +4.2%`).
- 점수: 통과 종목끼리 지표별 백분위 순위(`rank(pct=True)`, 방향 반영) × 가중치 합. 값이 없는 지표는 빼고 나머지 가중치를 재정규화. 0~100점.

## 12. 출력

- `results.xlsx` (기본 경로 `--output`, `.gitignore`에 추가)
  - **통과**: 종목코드, 종목명, 업종, 시가총액, 전 지표, 종합점수 (점수 내림차순)
  - **전체**: 전 종목 + 기준별 통과/탈락/미적용/데이터부족 + 분류 + 탈락 사유
  - **데이터 부족·플래그**: 데이터 부족 종목과 플래그가 있는 종목, 부족한 항목·플래그 목록
  - **연도별 원자료**: 통과 종목(샘플 실행 `--tickers` 시에는 지정 종목 전부)의 연도별 원값·보정값(EPS, DPS, 주식수, FCF, 지배주주순이익 등) + 연결/별도 + 매칭 계정 + 접수번호(`rcept_no`) → 사업보고서 직접 대조용
- 콘솔 요약: 전체 종목 수, 분류별 수, 기준별 탈락 수, 최종 통과 수. `--tickers` 실행 시 종목별 원자료 표도 출력.
- `--charts`: 통과 종목별 EPS·DPS·주식수 10년 추이 PNG(matplotlib, 기존 의존성) → `<output 디렉터리>/charts/`.

## 13. CLI

```bash
# 수집 (DB 쓰기 — prod는 서버에서, 사용자 승인 후)
uv run python scripts/collect_dart_financials.py --years 10 [--tickers 005930,033780] [--budget 15000] [--refresh] [--normalize-only]

# 스크리닝 (DB 읽기 전용)
uv run python scripts/screen.py --market kr --years 10 --config src/service/shareholder_screener/default_config.yaml \
    [--tickers ...] [--as-of-year 2025] [--output results.xlsx] [--charts]
```

`screen.py`는 수집을 하지 않는다(쓰기와 읽기 분리). 지침의 "다시 실행하면 새 데이터만 받는다"는 수집 스크립트와 주간 job이 담당한다.

## 14. 테스트

CLAUDE.md 전략적 TDD(테스트 코드 ≤ 구현 2배, Integration 지향)에 맞춘다.
- `adjust`: 50:1 분할(삼성 2018형) 보정, 0.3주 무상증자(밴드 안·주식수 일치) 보정, 유상증자형(밴드 안·주식수 불일치) 미보정, 수정주가 없음 → g=1+플래그, 분할 비율 불일치 플래그.
- `metrics`: 적자 시작연도 CAGR 계산 불가, 내부 결측 1년 건너뛰기, 결측 2년 → 데이터 부족, ROE 평균지분, ΣFCF ≤ 0.
- `criteria`/`scoring`: 3분류 우선순위, 사유 문자열, 금융업 미적용, 가중치 재정규화.
- `normalizer`: 삼성 2024 응답 축약 픽스처(공개 데이터)로 계정 매칭·부호·단위, 합성 변형(OFS 전용, 비표준 계정명, 배당 라벨 변형).
- `collector`: 가짜 HTTP로 캐시 skip, `013` 캐시, `020` 즉시 중단, 키 오류 즉시 실패, 예산 소진 중단.
- 통합: SQLite에 2~3종목 시드 → `screen` → 엑셀 4시트 행 수·분류 확인 (백필 스크립트 테스트 `tests/scripts/test_backfill_scripts.py` 패턴).

## 15. 운영 순서 (각 DB 쓰기 단계마다 사용자 승인)

1. 구현 + 테스트 통과, 커밋은 사용자 허락 후.
2. 태그 배포 → `deploy.sh`가 prod에 마이그레이션 적용 (새 테이블 2개만 추가, 기존 테이블 무변경).
3. **샘플 5종목 수집**(서버, 약 200회 호출) → `screen.py --tickers`로 원자료 출력 → 사업보고서와 대조. 후보: 005930 삼성전자(2018 50:1 분할·연결), 105560 KB금융(금융업 예외), 033780 KT&G(고배당·자사주), 035720 카카오(2021 5:1 분할·적자 연도), KOSDAQ 별도재무제표 전용 1종(구현 시 선정).
4. 샘플에서 확인할 ⚠️ 항목 정리·매핑 보정 → `--normalize-only`로 재정규화.
5. 전체 백필(서버 nohup, 약 6일, 하루 예산 1.5만) → 전체 스크리닝.

## 16. 위험 요소

| 위험 | 영향 | 대응 |
|---|---|---|
| DART 한도 미확인(기간·초당) | 키 차단, 기존 DART job 실패 | 일 예산·호출 간격·`020` 즉시 중단, 기존 job 몫 남김 |
| 계정명·라벨 회사별 편차 | 지표 결측·오매칭 | ID 우선 + 이름 정규식, 매칭 계정 기록, 미매칭 플래그, 원본 보존으로 재정규화 |
| 네이버 수정주가의 유상증자 반영 | 희석이 숨겨짐 | 작은 계수 변화는 주식수 비율과 일치할 때만 반영(§9.1), 샘플 검증 |
| 원본 JSONB 용량 | 서버 디스크 | SCE 제외, Postgres TOAST 압축. 샘플 5종목으로 `pg_column_size` 측정 후 전체 규모 추정 ⚠️ |
| 백필 6일 | 결과 늦어짐 | 시가총액 순 처리로 1일차부터 상위 종목 사용 가능 |
| KRX 로그인 실패 | 시가총액 없음 | `ensure_krx_login()` → 즉시 오류 (조용히 비우지 않음) |

## 17. 내가 정한 것 (사용자 확인 권장)

- 연도별 자기 사업보고서 당기값 사용(3년 간격 호출 절감 미사용) → 백필 약 6일.
- 원본 저장 위치 = genie DB JSONB (파일 캐시 아님).
- 스크리닝 스크립트는 읽기 전용, 수집은 별도 스크립트 + 주 1회 job.
- 기본 EPS(희석 아님), 배당성향 5년은 합계 비율, CAGR 계산 불가는 기본 탈락.
- 배당 보고서가 있는데 `-`이면 무배당(0), 보고서 자체가 없으면 결측(§8).
- 분할·무상증자 보정은 수정주가 계수 변화를 발행주식수 비율로 교차확인해 판정(§9.1).
- 순차입금에서 리스부채 기본 제외.
- 지주회사는 금융업 예외에서 제외, 스팩 제외, 리츠 포함+플래그.
- 점수 기본 가중치(§11.1).
- 설정 파일 위치 `src/service/shareholder_screener/default_config.yaml`(`config/`는 비밀값 서브모듈이라 쓰지 않음), 문서는 `docs/shareholder-screener.md`.

## 18. 미확인 (⚠️) 항목 — 구현 첫 단계·샘플 검증에서 확정

1. DART 호출 한도의 기간 단위·초당 제한.
2. `alotMatter` 행 라벨이 회사·연도마다 같은지.
3. 자기주식 처분, 유동성장기차입금/부채, 유동성사채의 `account_id`.
4. 비12월 결산사의 `bsns_year` 의미.
5. 네이버 수정주가가 유상증자 권리락을 반영하는지.
6. `tickers.industry_code`·`sector_*_name` 실제 값 형식(금융업 판별).
7. prod KR_STOCK 보통주 수(호출량 추정 근거).
8. 원본 JSONB 저장 용량.
