의사결정 기록

## 2026-12-31: 수정주가 출처 pykrx(네이버 fchart) → 네이버 siseJson 직접 호출

- **배경**: fchart가 3,000행 초과 요청을 403으로 거부해 재보정·단건 API·전종목 백필이 모두 실패(logs.md 2026-12-31).
- **결정**: 날짜 범위로 요청하는 siseJson으로 전 기간을 한 번에 받는다. 같은 네이버 수정주가라 겹치는 기간의 값이 같다. 새 의존성 없음.
- **기각**: `count=3000`으로 자르는 안 — 약 12년보다 오래된 `adj_*`가 분할 때 옛 기준으로 남아 섞인다.
- **효과**: 2014년 이전도 채워져 "~2014 이전 미보정"(2026-06-04) 한계가 풀린다. 단 이미 저장된 종목은 재보정 또는 분기 전종목 재백필(1·4·7·10월 1일 03:00)을 거쳐야 반영된다.

## 2026-12-28: 재무비율 출처 KIS → DART 캐시

- **배경**: KIS `finance/financial-ratio`(FHKST66430300)가 2026-11 중순부터 404. 경로·TR ID·파라미터는 공식 샘플과 같다. 손익계산서(2026-12-21)와 같은 KIS 측 장애.
- **수집 없음**: 재무비율 작업은 DART를 부르지 않고 `dart_raw_reports`(사업보고서 재무제표)와 `stock_annual_financials`(결산일·주식수)만 읽는다. 채우는 작업은 토 06:00 DART 재무 수집(재무제표·주식총수)과 월 19:00 손익계산서 동기화(재무제표)이고, 재무비율은 그 뒤 월 19:45.
- **기존 값 보존**: 손익계산서와 달리 덮어쓰지 않는다. 없는 행과 NULL인 칸만 채운다(KIS는 액면분할을 소급 반영한 EPS·BPS·SPS라 as-reported인 DART 값과 섞어 덮으면 과거 시계열이 달라진다). KIS가 자료 없음을 0으로 준 행 교체는 `scripts/replace_zero_financial_ratios.py`(기본 dry-run, 백업·복원)로만 한다.
- **정의**(300종목 2023~2025 표본으로 KIS 값에서 역산): ROE = 지배주주 순이익/평균 지배지분, 부채비율 = 부채총계/자본총계, 유보비율 = (자본잉여금+이익잉여금)/자본금, 증가율 = 같은 보고서의 당기/전기(이익은 적자가 끼면 0), EPS·SPS = 우선주·자사주 포함 평균 발행주식수 기준, BPS = 지배지분/(발행−자사주).
- **비우는 경우**: 자본잠식의 ROE·부채비율(KIS의 0은 우량으로 오해됨), 주식수가 1년 새 2% 넘게 변했거나 전년 주식수를 모르는 EPS·SPS(가중평균 주식수가 캐시에 없음), 자본잉여금 합계 계정이 없는 유보비율, 단일 매출 계정이 없는 금융사 매출 항목, 원화 외 통화 보고서.
- **범위**: 활성 보통주(우선주·스팩 제외)의 연간 결산만. 우선주는 KIS 때도 행이 없었다. 사용처가 12월 결산 행만 읽어 분기 행은 만들지 않는다.
- **알림**: 캐시가 비었거나 14일 넘게 갱신되지 않음, 직전 사업연도(6월부터 적용) 보유율 90% 미만, 계산 실패. 우선주·스팩은 보유율 분모에서 빠진다.

## 2026-12-26: 외부 API 실패 알림 기준

- **KRX 휴장일/장애 구분**: 펀더멘털·일봉 동기화가 빈 응답·전부 0 응답을 받으면 KIS 국내휴장일조회(CTCA0903R, `opnd_yn`)로 확인해 **영업일이면 알림, 휴장일이면 info 로그만**. KIS 확인도 실패하면 빈 응답만 알린다. KIS 권장(1일 1회)에 맞춰 이상 응답일 때만 호출하고 KST 날짜로 캐시한다. 휴장일 라이브러리는 임시공휴일을 업데이트해야 반영되고 의존성이 늘어 기각.
- **매분 시트 시세 갱신**: 환율·국제 금·국내 금·시트 쓰기별로 **연속 30회 실패 시 1번, 회복 시 1번** 알림. 국제 금은 거의 매일 약 10분 NaN(야후 롤오버)이라 매번 알리면 소음.
- **미국 일봉**: 조회가 비었고 DB의 마지막 일봉이 **7일 이상** 지난 종목은 프로세스당 1번 알림(재시작 시 다시 알림). 전 종목이 비면 외부 장애로 보고 바로 알림.

## 2026-12-25: 종목 동기화 대량 비활성화 차단 한도

- **결정**: 자산 유형(KR_STOCK/KR_ETF)별로 한 번에 사라진 활성 종목이 **max(20건, 활성의 10%)**를 넘으면 DB를 바꾸지 않고 동기화 전체를 실패시킨다(Slack 알림). 잘린 KRX 응답과 실제 상폐를 구분하기 위함 — 평소 상폐는 하루 몇 건.
- **대안**: 비활성화만 건너뛰고 나머지를 반영하는 안은 조용히 넘어가기 쉬워 기각. 하루 늦는 대신 다음 실행에서 다시 시도한다.

## 2026-12-21: 손익계산서 출처 KIS → DART 정기보고서

- **배경**: 2026-11 중순부터 KIS `finance/income-statement`(FHKST66430200)가 OPSQ0001로 전면 거부(요청은 공식 샘플과 동일, 다른 사용자도 같은 증상). 소유자가 DART 전환 결정.
- **수집**: 기존 DART 재무 원본 캐시(`dart_raw_reports`, PK에 reprt_code 포함 → 마이그레이션 없음)에 분기(11013)·반기(11012)·3분기(11014)·사업(11011) **재무제표만** 캐시. `DartFinancialCollector.collect_statements`가 (보고서 → 회사) 최신순으로 돌아 예산이 모자라도 최근 결산기부터 찬다. 기간 말 후 150일 이내 보고서만 미제출(013)을 매주 재확인.
- **형식 유지**: 기존 `stock_income_statements`(억원, QUARTER=회계연도 누적, 4분기=사업보고서 값) 그대로 — 화면·스크리너 무변경. 겹치는 결산기는 DART 값으로 **덮어쓴다**. 연결 우선, 없으면 별도.
- **매핑**: 매출액·매출원가·매출총이익·영업이익·당기순이익(지배+비지배 총액). **경상이익(op_prfi) 자리에는 법인세비용차감전순이익** — K-IFRS에 경상이익 없음. 금융사(은행·보험)는 단일 매출 계정이 없어 매출·매출원가·매출총이익이 NULL.
- **결산년월**: `stock_annual_financials.stlm_dt`(결산기준일)로 결산월·연도 차이 계산, 없으면 12월 결산. 분기는 결산월에서 9·6·3개월 앞.
- **스케줄·예산**: 월 19:00 잡 그대로(내부만 교체), 회당 3,000콜. 대상은 활성 보통주(우선주·스팩 제외). KIS 손익계산서 클라이언트·모델·sync 삭제. 백필은 `scripts/backfill_income_statements.py --from-year 2015`(미실행).

## 2026-12-16: KIS 한도 초과 GET 재전송·기본 10건/초, sync 전부 실패 알림

- **배경**: 12-12 공용 제한기(15건/초) 도입 후 운영에서 EGW00201이 호출의 약 8% 발생, 재시도 없는 배당 연속조회가 3일 연속 실패. 같은 앱키를 쓰는 프로세스는 genie 하나뿐이라 실제 한도가 15건/초보다 낮다고 본다(공식 수치는 여전히 미확인).
- **재전송**: `HantuBaseAPI._request`가 **GET**만 EGW00201(HTTP 500으로 옴) 응답이면 1·2·3초 쉬고 같은 요청을 다시 보낸다(최대 3회). 연속조회는 실패한 페이지부터 이어간다. **POST(주문·토큰)는 재전송하지 않는다.** 200 응답은 본문을 파싱하지 않아 정상 경로 비용이 없다. provider의 tenacity 재시도는 바깥 안전망으로 유지.
- **기본 한도**: `KIS_RATE_LIMIT_PER_SEC` 기본 15 → **10건/초**. 재전송이 남는 초과를 흡수하므로 더 낮추지 않는다.
- **전부 실패 알림**: 종목별 실패를 삼키는 sync(손익계산서·재무비율·소각결정·자사주 공시·자사주)는 예외 없이 끝나도 **시도한 호출이 전부 실패하면** Slack 알림(`tasks._alert_if_all_failed`). 일부 실패는 기존대로 로그만 — 종목 단위 실패(자료 없는 종목 등)까지 알리면 잦아져 무시되기 쉽다.

## 2026-12-12: 주주환원 스크리너 (DART 원본 캐시 + 전용 모듈)

### 배경
KOSPI·KOSDAQ 전체에서 "배당을 꾸준히 늘리고, 이익이 성장하고, 주식수를 늘리지 않고, FCF 안에서 환원하는" 종목을 기계적으로 고르고 탈락 사유를 보여 주는 1차 필터가 필요. genie에 없던 현금흐름·지배주주 값·연도별 DPS/배당총액을 DART에서 받아 정규화한다. 사용 문서: `docs/shareholder-screener.md`, 설계: `docs/superpowers/specs/2026-12-12-shareholder-return-screener-design.md`.

### 핵심 결정
- **구조(§1)**: genie 통합, 한국 우선(미국은 인터페이스만), 전용 모듈 + DART 원본 JSONB 캐시(`dart_raw_reports`) + 정규화 테이블(`stock_annual_financials`) + 엑셀 출력. 기존 조건 필터(`rule_screener`) 확장은 검증 후 지표만 등록하기로 보류, 정규화값만 저장하는 안은 매핑 수정마다 재수집이 필요해 기각.
- **연도별 자기 보고서(§7.2)**: 각 연도 사업보고서의 당기값(as-reported)만 사용. 후년 보고서의 전기값은 분할이 소급 재작성돼 있어 결산일 분할 계수와 이중 보정되므로 쓰지 않는다. 대가로 호출이 회사당 33~44회(백필 약 6~8일).
- **무배당 0 vs 결측(§8)**: 배당 보고서가 있고 DPS `-`이면 0, 보고서 자체가 없으면 NULL + `배당사항 없음`. 무배당을 결측으로 두면 감소가 숨는다.
- **주식수 교차확인 보정(§9.1)**: 수정주가 계수 변화가 밴드(0.67~1.5) 밖이면 분할·병합으로 반영, 밴드 안이면 발행주식수 비율과 ±10% 일치할 때만(무상증자) 반영. 유상증자 희석은 보정하지 않고 주식수 변화율에 드러낸다.
- **구현 중 확정한 규칙**:
  - `stockTotqySttus`: 000 보고서에서 `tesstk_co` `-`는 자기주식수 0, `istc_totqy` `-`는 결측 + 플래그.
  - 자기주식 현금흐름 계정은 "의" 유무 무관 매칭(`자기주식의?취득/처분`).
  - 감소 횟수(DPS·EPS)는 `cur < prev − |prev|×0.5%`일 때만 집계(분할 보정 반올림 노이즈 흡수).
  - 윈도우 끝점(Y−N, Y) 결측 또는 유효 비교 0개면 감소 횟수·5년 ROE는 데이터 부족. 내부 결측만 `max_missing_years`까지 허용.
  - 최신 연도 Y = as_of 이하에서 재무제표가 있는 마지막 해(배당·주식수만 있는 행 건너뜀), Y ≠ as_of이면 `최신연도 결측(as_of)`. fs_div 변경 시 `연결/별도 전환(YYYY)`.
  - 보정계수 = 결산일 이전 10일 이내 마지막 거래일의 adj_close/close. 시가총액 = 보통주+매핑 우선주 주식수, 최근 영업일(7일 소급). KRX 실패 시 시장 지표 결측 + `시세 없음`.
  - 금융업은 키워드·산업코드 접두로 판별하되 KSIC 64992(지주회사) 제외, 리츠 포함 + 플래그, 스팩·우선주 제외.
  - 주간 job: 토 06:00, 예산 3,000회, 최신 연도만. 유니버스 조회는 짧은 별도 세션이고 DART 호출 중 트랜잭션을 열어 두지 않는다.
  - `screen.py --tickers`에서 결과에 없는 코드는 stderr 경고, 콘솔 원자료는 쉼표 포함 전체 값.
- **최종 리뷰 수정**:
  - 재무제표 수집은 연도마다 CFS 우선, CFS가 `013`일 때만 그 해 OFS(§8 우선). 설계 §7.2의 "마지막 성공 fs_div 먼저" 휴리스틱은 한 번 OFS로 폴백하면 이후 연도·실행에서 CFS로 돌아오지 않아 폐기. 회사당 33~44회.
  - 주식수 변화 기준은 `x ≤ 기준 + 0.1%`면 통과(분할 보정 반올림 노이즈, DPS 0.5%와 같은 근거). 사유 표기는 그대로.
  - 수집기: 연속 20회 호출 실패 시 `errors`로 중단(성공 시 초기화), 예산은 실패 호출도 센다. 주간 job은 `errors` 중단과 수집·정규화 실패 건수 > 0도 Slack 알림. 최신 연도 `013` 재확인은 6일 이상, `fetched_at`은 호출 시각.
  - Y−N < 2015면 플래그 `창 시작 {Y−N} < 2015 (DART 제공 범위 밖)`. `screen.py`는 전 종목 시세 결측이면 stderr 경고(§16 "조용히 비우지 않음").

### 알려진 한계 / 확인 필요
DART 2015년 이후만 제공, 일 한도 미확인, 계정명 편차, 비12월 결산 연도 키, 금융업·리츠 처리, 미국 미구현. prod 샘플 실행에서 확정할 것: `industry_code` 형식·금융업 키워드, 배당 라벨 변형, EPS 동률 시 우선주 행 선택 여부, DART 일 한도, 결산월 변경 단기 사업연도의 `bsns_year`, 0.5% 허용오차의 충분성.

---

## 2026-12-12: 주주환원 스크리너 샘플 검증 후속

- **KIS 업종 기반 금융업 판별(D)**: prod `tickers.industry_code`는 KSIC가 아닌 KIS 6자리라 64/65/66 접두가 무의미하고, "기타 금융업"은 지주사 공용. `sector_mid_name` 정확 일치(금융업·금융) 또는 `industry_name` 키워드(은행·보험·증권·금융지원)로 판별.
- **CF 자사주 `-` = 0(A5)**: 사업보고서 현금흐름표의 자사주 매입·처분 행 `-`는 거래 없음이라 결측이 아니라 0(플래그 없음). 이 두 필드만 해당, 다른 CF 항목의 `-`는 결측 유지.
- **분할 비율 1/n 스냅(C)**: 수정주가 노이즈(예 0.20023)가 보정 주식수를 +0.1% 어긋나게 해 주식수 증가로 오탈락. 적용 비율이 1/n·n의 ±1% 안이면 정확한 값으로 맞춤.

## 2026-12-12: KIS 공용 속도 제한기·공유 Session (호출 효율 개선 2차)

- **속도 제한**: 모든 KIS 호출(토큰 발급·주문 포함)은 `HantuBaseAPI._request`에서 **앱키별 공유 `RateLimiter`**를 거친다. 국내/해외 인스턴스는 같은 앱키라 한도를 나눠 쓴다. 버스트 없는 균등 간격(KIS 초 집계 방식 미상). 기본값 **실전 15건/초**(커뮤니티 기준 약 20건/초 대비 여유 — 2026-12-16 운영 실측으로 10건/초로 하향, 위 항목 참고), **모의 1건/초**(자료마다 1~5건) — 공식 수치 미확인, `KIS_RATE_LIMIT_PER_SEC`/`V_KIS_RATE_LIMIT_PER_SEC`로 조정. 서비스·API 클래스에 KIS용 sleep을 새로 넣지 않는다.
- **EGW00201**: `_validate_response`가 `KisRateLimitError`(`src/hantu/exceptions.py`, RequestException 하위 아님 — 주문 경로 except 동작 불변)로 구분. provider의 tenacity 재시도는 안전망으로 유지.
- **Session**: 프로세스 공유 `requests.Session` 1개, 자동 재시도 어댑터 없음(주문 POST 중복 방지).
- **보류**: 프로세스 간 공유(파일 락/Redis) — 백필 스크립트는 별도 프로세스라 제한기도 따로다. 서버 sync와 겹쳐 돌릴 땐 `KIS_RATE_LIMIT_PER_SEC`를 낮춰 실행한다.

## 2026-12-12: 종목 동기화 KIS 업종 백필 정책 (재확인 30일·실행당 200건)

- **재확인 주기**: KR_STOCK 중 `sector_large_code`가 NULL인 row는 `kis_checked_at`이 없거나 **30일** 지난 경우에만 KIS 재조회. 응답이 오면 섹터가 비어도 시각을 기록하고, 예외(재시도 소진)면 기록하지 않는다. 7일 대안은 하루 약 180회라 기각, 신규 상장 섹터 지연(최대 30일)은 감수.
- **실행당 상한**: `sync_pykrx`는 단일 트랜잭션이라 KIS 호출을 **200건**으로 제한(신규 → 미조회 → 오래된 순), 호출 간격 0.1초. 첫 백필은 약 7일 분산되고 이후 재확인일도 흩어진다. 남은 대상은 다음 실행이 이어받는다.
- 트랜잭션 밖 분리(청크 커밋)는 하지 않음 — 상한으로 점유 시간이 기존(약 32초) 이하라 구조 변경 대비 이득이 작다.

## 2026-12-12: KIS 호출 효율 개선 1차 (토큰 캐시·금 시세 장중·체결대조 중복 제거)

- **토큰**: `HantuBaseAPI`가 토큰을 **토큰 경로별 메모리 캐시 + 경로별 락**으로 관리. 국내/해외 인스턴스가 같은 경로면 공유. 파일은 **프로세스 간 공유용**(수동 스크립트 등)으로 유지, 쓰기는 임시파일→`os.replace` 원자 교체. 프로세스 간 파일 락(`fcntl.flock`)은 운영 서버가 uvicorn 단일 프로세스라 **보류**(서버+스크립트 동시 만료 감지 시만 경합).
- **국내 금 시세**: `update_data`(1분 주기)의 KIS 조회를 **평일 09:00~15:40 KST**로 제한. 장외엔 시트 국내 금 셀·시각이 마지막 장중 값(종가)에 머무는 것이 의도된 동작. 공휴일 캘린더는 미도입(평일 공휴일 호출은 감수).
- **무한매수 체결대조**: `inquire_ccnl`(symbol="%")을 **거래소별 1회**, **DB 트랜잭션 밖**에서 호출. `NASD` 1회로 미국 3거래소 통합 조회는 KIS 명세 미확인으로 보류. `place_daily_orders`는 주문↔원장 기록 원자성 때문에 세션 안 호출 유지.

## 2026-06-10: 배당절차 개선 fiscal_year 보정 (placeholder 앵커)

### 배경
스크리닝 연속배당인상 streak이 KG케미칼(001390)에서 0 — 실제 FY2023 120→FY2024 130→FY2025 150 연속인상. 배당절차 개선(2023~)으로 12월 결산 종목이 배당기준일을 결산일(12/31)→익년 봄으로 이전하면서, 봄 실배당이 `fiscal_year=record_date.year`로 +1 오귀속(2025→2026)되어 cutoff_year 공백 → `_calc_streak` recency 앵커 실패. prod 동일 패턴 117종목.

### 검증 (KIS live 응답 + prod 감사)
- KIS `ksdinfo_dividend` 응답에 회계연도/배당귀속연월 필드 **부재** 확인(필드 12개 전수). 모델의 `divi_aplc_yymm`은 유령(25,791건 전부 fiscal_year==record_date.year, 예외 0). DART `alotMatter`도 특별배당·회계연도 구조화 필드 없음.
- KIS는 배당절차 개선 종목에 `(N-1)-12-31 dps=0 결산` 폐지 placeholder + 봄 실배당 record를 함께 응답. placeholder 유무로 제도변경형 vs 상시봄형 변별됨(라이브 실증: 003670/417200/264660 placeholder有, 289080 SV인베스트먼트 placeholder無→미보정).

### 핵심 결정
- **fiscal_year 보정(sync 단계)**: 봄(1~6월) 결산배당이고 같은 배치에 `(record_year-1)-12-31 dps=0 결산` placeholder가 있으면 `fiscal_year=record_year-1`. placeholder 없으면 미보정(상시봄형·신규상장 오탐 차단). placeholder는 적재 제외 유지(앵커 전용 — `_calc_streak` 집계 오염 방지). 단순 -1 휴리스틱(가드 없음)은 기각.
- **sync 윈도우 확장**: 일일 job `from_date=min(today-30d,(today.year-1)-12-01)` — 봄 record와 짝 placeholder 동시 수집 보장. 배당 저빈도·멱등 UPSERT라 비용 무시.
- **죽은 코드 제거**: `divi_aplc_yymm`(모델 필드+resolution 우선순위)·`_parse_fiscal_year`. KIS 미제공 확정이고, 향후 봄 기준연월(202604)이 채워지면 보정 무력화하는 재발 지뢰라 제거(codex 지적).
- **`_calc_streak`·`is_quarterly`·`_dedup_by_event` 무변경**: fiscal_year만 바뀌고, 후자는 record_date/kind 기반이라 무영향(확인 완료).

### 교차검증
codex(gpt-5.3) 2라운드: 1R 4건 지적(기존 row 미복구·placeholder 광범·divi_aplc_yymm 지뢰·백필 테스트 부재) → 전부 반영, 2R에서 잔여 `dps<=0`→`dps!=0` 1건 정정. OMC architect/code-reviewer 코드 검증(harness 출력 미반환, 정합성은 직접 확인). ruff·mypy 클린, pytest 932 통과(신규 6: 제도변경/상시봄/혼합/분기/Dec30/재동기화).

### 후속 (실행 완료 2026-06-10)
prod 광역 재동기화(from=2023-12-01, 사용자 1회 한정 승인하에 실행) → received 35,460/upserted 4,428. KG케미칼 fiscal_year 2025 보정·연속 복원 확인. 117종목 중 **114 보정, 3 잔존**.

### 알려진 한계 — placeholder 미발급 (잔존 3)
KIS가 `(N-1)-12-31 dps=0` placeholder를 모든 제도변경 종목/연도에 주지 않음. 농심(placeholder 전무)·삼천리(2025 누락) 미보정, SV인베스트먼트(상시 3월 결산)는 미보정 정당. 강화안("과거 Dec 결산 이력 보유" 판별)은 **결산월 변경(12월→3월) 종목 오보정 + 이력조건 시점 의존성** 리스크로 codex 교차검증서 기각, **현재 placeholder 규칙 수용**(사용자 결정). DART 결산월 교차가 확실 차단책이나 효용 대비 보류 — 구조적 재발 가능, 추후 재검토.

## 2026-06-04: 배당이력·BPS 액면분할 보정 (2e 후속)

### 배경
prod 실데이터 검증에서 2e(EPS·DPS 보정) 적용 후에도 분할 절벽이 남는 2곳 발견: ① 배당이력 차트(`stock_dividends`, 별도 소스 — 2e 미적용), ② BPS(주당순자산, `stock_fundamentals`). 삼성 FY2018 분기배당 17,700(분할 전)→354(분할 후), BPS 1,156,530(2017)→28,126(2018).

### 핵심 결정
- **배당이력**: `DividendService.get_history`가 캔들 주입받아 각 배당 `record_date` 시점 `factor=adj_close/close`로 DPS 환산(네이버 수정주가가 오늘 주식수로 back-adjust돼 있어 record_date factor가 곧 오늘 좌표계 보정). 반환 타입을 ORM `StockDividend`→`DividendHistoryPoint` 프로즌 dataclass(record_date/kind/dps/fiscal_year)로 변경(라우트는 `from_attributes`라 무변경). 캔들/adj_close 미존재·close≤0이면 factor=1.
- **BPS**: 2e와 동일 factor를 `_adjust_per_share_for_split`에서 곱함(eps·dps·bps 동일 factor → PBR=price/bps 비율 보존). 단 **데이터 계층만 보정** — 사용자 결정으로 API/프론트 미노출(`IncomeStatementPointData.bps`만 채움). 가드도 `bps is None` 포함하도록 확장.
- **스코어링**: `is_quarterly`는 kind만 검사라 무관. `_calc_streak`(연속배당인상)는 원본 DPS 연합산 비교라 **분할연도 판정 왜곡 잠재 버그**(FY2018 raw합 < FY2017 raw합) 존재.
  - 단건 `consecutive_dividend_increase_years`는 record_date factor로 DPS 환산 후 비교(보정 적용). `_calc_streak`는 StockDividend·DividendHistoryPoint 공용(fiscal_year·dps만 읽음, `_StreakRow` Union).
  - **screening 전종목 `_bulk`는 보정 미적용(의도)**: 교차검증(architect+code-reviewer)에서 bulk 보정안(분할후보 `find_split_candidate_ticker_ids` + 종목별 캔들 로드)이 **prod에서 캔들 11M행 전구간 윈도우 스캔으로 제한시간 초과**함을 실측 확인(배당 25,790건/2,003종목). screening마다 수초 회귀 → 되돌림. 분할은 드물어 영향 종목 소수 → 알려진 한계로 문서화. 효율적 보정(배당 record 지점 factor를 LATERAL 1쿼리)은 비용 대비 효용 낮아 보류.

### 검토
prod 읽기전용 재현: 배당 14건 전부 record_date factor 적용 정합(2018-03 17,700×0.02=354), BPS 1,156,530×0.02=23,130. 전체 922 passed(신규 3: 배당 분할/폴백, BPS 보정), ruff·mypy 클린.

### 알려진 한계 (2026-06-04): ~2014 이전 미보정 → 2026-12-31 출처 교체로 해소(재백필 후)
네이버 수정주가 일봉이 종목별 대체로 2014년(삼성 2014 중반)부터만 제공 → 그 이전 `adj_close` NULL이라 ① 차트 주가는 `price=adjusted`도 원주가 폴백, ② 재무 EPS·DPS·BPS도 factor 미적용(원본 유지) → 2013↔2014 경계 분할 절벽 잔존(삼성 2013 EPS 154,020·주가 1,372,000 원본; 2014 EPS 3,957·주가 26,540 보정). 해결안(가장 이른 adj factor f₀ 과거 역추정, 미커버 구간 분할은 원주가 밴드로 가드)은 사용자 판단으로 **보류**(효용 대비 복잡도·근사 오차 가능). 더 긴 수정주가 소스(FinanceDataReader 등) 전환은 별도 검토 대상. v1.34.0 배포 후 prod API 직접 검증으로 확인(`/api/candles?price=adjusted`·`/api/financials`·`/api/fundamentals`).

## 2026-06-03: 수정주가(adjusted) 차트 — 액면분할 절벽 제거 (Phase 1)

### 배경
삼성전자(005930) 장기 차트가 2018-05 50:1 액면분할로 265만원→5.3만원 절벽. 원인: 수집이 `get_market_ohlcv(market="ALL")` 일별 전종목 스냅샷 누적 → DB에 **원주가(분할 미보정)** 저장. 로그 스케일은 해결책 아님(분할은 비율변화가 아닌 레벨 점프).

### 핵심 결정
- **데이터 소스**: pykrx `get_market_ohlcv_by_date(ticker, adjusted=True)` = **네이버 금융**(원주가 KRX와 출처 다름). **KRX 인증 불필요**. 종목별·구간별 호출(bulk ALL은 수정주가 미지원). 네이버 일봉은 **~2014년부터** 제공.
- **모델**: 원주가(`open~close`, KRX) **불변 보존**, 수정주가는 **별도 컬럼** `adj_open/high/low/close/adj_volume`(alembic 017, nullable ADD COLUMN=잠금 최소). 분할 이벤트 테이블/쿼리타임 보정(안 C)은 Phase 2.
- **백필**: `AdjustedCandleBackfillService` — 기존 (ticker_id, date) row의 `adj_*`만 UPDATE(원주가 미존재 과거는 fabricate 안 함). 거래정지(OHLV·거래량 0) row 스킵. 수동 API `POST /candles/kr-stock/backfill-adjusted?ticker=`.
- **조회**: API/서비스 `price=raw|adjusted` 파라미터. **기본 raw**(Public API 하위호환), 프론트가 명시적으로 adjusted 요청. adjusted는 row를 `AggregatedCandle`로 치환(adj NULL이면 원주가 폴백) → resample/스키마/프론트 무변경.
- **부수 버그 수정**: `income_statement_service._enrich_with_price`가 결산주가를 원종가로 매칭 → 분할 전 원종가가 PER/주가 추세에 혼입되던 왜곡. `adj_close` 우선으로 수정.
- **분리 불필요 근거**: `stock_daily_candles`는 표시 전용(소비처=차트 API + 재무표). 백테스트는 `CandleDaily`, 자동매매 전략은 Upbit 데이터 사용 → 이 테이블 미참조. 매매/표시 물리분리 불필요(원주가 보존만으로 충분).

### 검토
codex + architect 교차검증(로그스케일 기각·B안 합의), pykrx 데이터 레벨 검증(연봉 2014~2024 연속·0값 3건), 로컬 Postgres E2E(017 마이그레이션 → 005930 백필 830/830 → raw=adj 0불일치). 백엔드 899 + 신규 테스트, mypy/ruff/프론트 lint·build 통과.

### Phase 2a (완료, 2026-06-03): 전종목 백필 배치
codex + architect 교차검증 반영.
- **단일 `AdjustedCandleSyncService`(Database 주입)로 통합** — 기존 단건 `AdjustedCandleBackfillService` 흡수·삭제. 단건 `backfill_one`(API/스크립트 --ticker) + 배치 `sync`(스크립트) 공통 `_process_ticker`. 청크 경계=1종목(종목별 UPDATE 모델이라 종목 묶음 무의미), 종목당 독립 session_scope 커밋, 네이버 호출은 트랜잭션 밖 → 중단 후 재개·멱등.
- **`date.in_(수천)` 제거**: `update_adjusted_from_rows(rows, mapping)`로 find_by_ticker 1회 로드 + 메모리 매칭(IN 플래닝/재조회 비용 제거).
- **throttle_sec=0.3**: 네이버 비공식 endpoint 연속 ~2,800콜 차단 회피(최우선 운영 리스크).
- **only_stale**: `ticker_ids_with_adjusted()` 1쿼리 집계로 skip(재개용, "신규 분할 재보정 감지 아님" — 2b 담당).
- **부분 보정 가시성**: result에 `existing`/`partial`(updated<existing) + WARN 로깅 → 2014 이전 네이버 미커버 구간 모니터링.
- 오프라인 스크립트 `scripts/backfill_adjusted_candles.py`(--ticker/--only-stale/--throttle-sec, 독립 프로세스). 검증: backend 902 passed, dev E2E(배치 sync 005930 830행, partial 0).

### Phase 2b (완료, 2026-06-03): 분할 감지 자동 재보정
codex + architect 교차검증 반영.
- **별도 cron task `readjust_kr_stock_splits`**(일봉 sync 16:58 직후 **17:10** 평일) — 일봉 task에 인라인 금지(책임/실패알림 격리, 기존 sync task 골격 복제). `@db_scoped @inject` + service만 호출.
- **감지**: `find_split_candidate_ticker_ids(since)` — raw 종가가 직전 거래일 대비 밴드 밖(`<0.6` or `>1.7`, KR ±30% 초과 = 분할·병합·권리락·감자) 종목. LAG 윈도우 + buffer(since-10일)로 경계일 prev 보존, division 없이 곱셈 비교. **raw 기준**(adj는 back-adjust돼 절벽 제거됨→감지 불가). `stock_daily_candles`는 일반 테이블(하이퍼테이블 아님), 일일 1회·소범위라 date 인덱스 없이 seq-scan 허용.
- **재보정**: `readjust_recent_splits(lookback_days=10)` = 감지(자체 session_scope) → `sync(ticker_codes=[후보])` 재사용(전체 adj overwrite — 네이버 back-adjusted라 분할 시 과거 전체 변동). lookback=실행 누락 방어 마진. 거짓양성은 멱등 재백필이라 무해, 거짓음성은 안전망.
- **신규일 adj 별도 처리 없음**: 비분할 종목 신규일은 adj NULL→raw 폴백(계수1=정확). 일봉 bulk_upsert는 adj_* 미갱신(보존 확인).
- **세션 정합**: `Database.session_scope()`는 `self.SessionLocal()` 새 세션이라 `@db_scoped` request-scope 토큰과 독립 → task가 자체 session_scope 서비스 호출해도 안전(2a와 동형).
- 검증: backend 906 passed, mypy/ruff, dev PG E2E(윈도우 감지쿼리 동작, 005930 후보0=분할없음 정확).

### 안전망 (앱 스케줄러, 분기) — 2026-06-04 결정 변경
전종목 재백필 안전망을 **OS cron → 앱 스케줄러 인라인**으로 변경(사용자 결정). 근거:
git 단일 소스(schedules.py)·OS crontab 관리 불필요·타 sync 잡과 일관. 원래의 "장시간 executor 점유" 우려는 이 경우 실질적이지 않음 — ① 분기 1회 **03:00**(트레이딩 7~21시·타 sync 16~19시대와 무충돌), ② ThreadPoolExecutor(max_workers=5)에서 1워커만 점유(여분 4), ③ **종목당 독립 session_scope 커밋이라 커넥션을 churn**(1.5h 점유 아님)이므로 [[project_db_session_leak]] 풀 고갈 패턴과 무관.
- task `resync_all_adjusted_candles`(@db_scoped, `sync(only_stale=False)` 전수 overwrite), cron `month=1,4,7,10 day=1 03:00`.
- `ScheduleConfig`에 옵셔널 `misfire_grace_time` 추가 → 분기 잡은 **3600초**(03:00 재시작/부하로 인한 분기 누락 방지; job_defaults 60초로는 부족).
- 오프라인 스크립트 `scripts/backfill_adjusted_candles.py`는 수동/초기 백필용으로 유지.

### Phase 2d (완료, 2026-06-04): prod 배포 + 전종목 백필
v1.31.0 배포(017 마이그레이션 적용), 앱 서버(150.230.252.125, ecrick-app)에서 전종목 백필 — `targets=2772 failed=0 tickers_updated=2764 rows=6.34M partial=1601`(partial=2014 이전 네이버 미커버). 005930 2018 분할 경계 adj_close 연속 검증. v1.32.0 분기 안전망 배포. 인프라: DB host=140.245.67.107(arm-db), app host=150.230.252.125(키 oci-app.key). 백필은 app 서버에서 실행해야 함(local→prod WAN은 종목당 수천행 왕복으로 17h, app 내부망은 ~1.5h).

### Phase 2e (완료, 2026-06-04): 펀더멘털(EPS·DPS) 수정주가 보정
codex + architect 교차검증 반영.
- **문제**: 재무요약 EPS·DPS가 stock_fundamentals(pykrx) 각 날짜 주식수 기준이라 2018 50:1 분할에서 2017→2018 ~1/50 절벽(주가만 보정됐고 주당지표는 미보정).
- **해법**: `_adjust_per_share_for_split(points, funds, candles)` 신규 — 조회시점 계산(컬럼 추가 X). 분할계수=adj_close/close를 **fundamental 스냅샷 날짜의 캔들**에서 산출(period_end 별도 bisect 아님 — 분할 경계에서 fund날짜≠가격날짜면 엉뚱한 factor 곱해질 위험). eps·dps에 **동일 factor** 적용(배당성향·유보 비율 보존).
- **범위**: eps·dps만(point에 bps 없음). 절대금액(매출·영업이익·순이익)·per(저장 비율)·div(비율) 불변. 가드 `close>0 & adj_close not None else factor=1`(2014 이전 원값). 추정행은 보정 안 함(이후 append, base_eps factor≈1).
- **프론트 무변경**: PER=p.per 저장값, 배당성향=dps/eps, 유보=eps-dps 모두 factor에 정합. **dividend-chart는 별도 소스(StockDividend record_date)라 영향 없음**(2e 범위 밖, 배당이력 차트 절벽은 후속 과제로 남김).
- 검증: backend 919 passed, mypy/ruff, **prod 데이터 read-only 검증**(005930 EPS 2,526→3,159→5,997→6,461 연속). 미배포(커밋/배포 대기).
- 전제 기록: **adj_close는 액면분할·무상증자 등 주식수 변동 보정용이며 현금배당 total-return factor가 아님.**

### 미착수
프론트 수정주가/원주가·로그 스케일 토글. 배당이력 차트(dividend-chart) DPS 분할 보정. adj_volume은 네이버 소스라 KRX 원거래량과 차이(종가는 정확 일치, 표시 영향 경미).

## 2026-05-30: 자사주 소각 수집 + 스크리너 자사주 점수(3지표)

### 핵심 결정
- **출처**: 자사주 소각은 **KIS에 전무**(전체문서 엑셀까지 확인) → **DART 전용**. DART에 소각 구조화 JSON API 없음(OpenDartReader `event()` 미지원) → `list()`로 "주식소각결정" 공시 식별 → `document()` 원문 **정규식 파싱**(레이블 일정: 소각주식수·소각예정금액·소각예정일·이사회결의일). 삼성 005930 실측 검증.
- **스키마**: 신규 `stock_cancellation_events`(PK `(ticker_id, rcept_no)`, 보통주/종류주 분리 보존, `cancel_date`/`cancel_amount`/`acquisition_method`). 기존 `stock_buyback_events`에 `event_type="CANCELLATION"`으로 **합치지 않음**(period_start 의미오염·종류주 손실 회피). architect/codex 합의.
- **sync 안전**: `CancellationSyncService`는 손익계산서 패턴(Database 주입 + 청크 독립 `session_scope` + DART 호출은 트랜잭션 밖). backfill 1회 + 주1회 cron(월 19:30).
- **백필 커밋 버그 수정**: 기존 `BuybackSyncService`/`TreasuryStockSyncService`가 주입 repo만 쓰고 커밋 주체가 `@db_scoped`(스케줄러)에만 의존 → **standalone 백필 스크립트에서 커밋 안 됨**(로그는 upserted=N, 실제 0행). 두 서비스를 손익/소각과 동일한 `Database` 주입 + 내부 `session_scope` 패턴으로 통일(부수효과: 전종목 DART 호출 중 트랜잭션 점유 안티패턴도 제거).
- **스크리너 점수(45→65점)**: 점수표 자사주 3지표(매입·소각 7 / 연간 소각비율 8 / 보유비율 5)를 `ScreeningService`에 추가. 별도 시스템 X — 기존 score 파이프라인 확장(repo bulk 메서드 3개 직접 주입, `fundamental_repository` 주입과 일관).
  - **결측 vs 진짜 0(가장 중요)**: ③ "없음→5점"은 **자기주식 0주(데이터 존재)**. treasury row 자체가 없는 종목(미백필)은 **0점+raw None(N/A)** — 5점 오인 절대 금지. ② issued 미상도 0점+N/A.
  - ② "연간"=**직전 12개월 rolling, resolution_date 기준**(cancel_date는 nullable·무인덱스). ① 매입은 취득**결정** 공시(intent)로 근사, DISPOSAL 제외.
  - 신규 컬럼은 **표시+정렬만**(필터는 결측정책 충돌·UX 혼란으로 2차). 응답에 `max_score` 추가.
- **죽은 코드 제거(D)**: `BuybackService.is_regular_buyback`(소비처 없음 + 매입만 카운트해 "매입·소각" 스펙 불일치) → bulk 판정으로 대체, `buyback_service.py`/테스트 삭제.

### 검토
architect/critic + codex 교차검증 2회(소각 수집 설계, 스크리너 점수 설계). 로컬 Postgres 실데이터 엔드투엔드 검증(삼성 7/3/4, SK 7/8/2, `DISTINCT ON` 최신연도 선택 정상).

## 2026-05-29: KIS 손익계산서(매출·영업이익·순이익) 수집 + 상세화면 표시

### 핵심 결정
- **데이터 소스**: KIS `income-statement`(FHKST66430200). 실측으로 단위=**억원**, tr_cont 불필요(단일 호출 전체 이력), 미제공 필드는 **"99.99" sentinel**→None, 분기는 **연단위 누적합산** 확인(삼성 005930 공시값 대조 통과).
- **스키마**: `stock_income_statements`(자연 복합 PK `(ticker_id, period_type, stac_yymm)`, 금액 `Numeric(20,2)` 억원, 분기 원본 누적 저장). 단일분기 환산은 **조회 시점 파생**(저장 X) — 알고리즘 변경 시 재백필 불필요.
- **수집 전략**: eager — 수집 로직 → 백필 1회(`scripts/backfill_income_statements.py`, 독립 프로세스) → 주1회 cron(월 19:00). 증분 가드는 **분기·연간 둘 다 최신일 때만** skip.
- **세션 안전(중요)**: sync 서비스가 **청크(200건)마다 독립 `Database.session_scope()`를 소유**하고 KIS 호출 루프는 **DB 트랜잭션 밖**에서 수행 → prod idle-in-transaction/QueuePool 누수 회피. buyback/treasury(주입 repo 단일 트랜잭션) 패턴과 **의도적으로 다름**(되돌리지 말 것).
- **에러 정책**: provider는 API 오류(429/5xx, rt_cd≠0)를 **전파**(빈 응답과 구분) → sync가 `api_calls_failed`로 집계. 빈 리스트는 '정상이나 데이터 없음'만 의미.
- **연간 표시**: KIS 연간 시리즈 선두에 미마감 분기 행(예: 202603)이 섞여 옴 → 조회 시 **결산월(최빈월) 행만 채택**.
- **executor**: 전용 executor 미추가. 백필을 오프라인 스크립트로 분리하면 정상 cron은 기존 default executor(5워커)+staggered로 1분 트레이딩 잡 보호 충분.

### 검토
3자 설계 검토(architect/critic/codex) + 독립 code-reviewer 반영. HIGH(429/5xx swallow) 수정 완료.

## 2026-02-21: 테스트 코드 정리 기준 수립

### 배경
테스트 코드에서 중복, 레이어 혼합, 프레임워크 보장 기능 재검증, 극소 파일 등의 문제가 발견되어 정리를 수행함.

### 삭제/축소 판단 기준

1. **Conftest 중복 제거**: 동일한 DB fixture가 `database/conftest.py`와 `service/conftest.py`에 복사되어 있으면 `tests/conftest.py`(루트)로 통합한다.
2. **레이어 혼합 금지**: API 테스트 파일에 리포지토리 레벨 테스트가 섞여 있으면 제거한다. 각 레이어는 자기 테스트 파일에서만 검증한다.
3. **프레임워크 보장 테스트 제거**: Pydantic enum 값 검증, 모델 생성자 호출 후 동일값 assert, 필수 필드 누락 ValidationError 등 프레임워크가 이미 보장하는 기능은 테스트하지 않는다.
   - **유지 대상**: alias 직렬화, API 응답 파싱, 비즈니스 기본값 등 커스텀 로직이 포함된 경우
4. **극소 파일 병합/삭제**: 테스트 1~2개만 있는 파일은 관련 파일에 병합하거나, 다른 테스트에서 암묵적으로 검증되면 삭제한다.

### 결과
- 삭제된 파일 4개: `database/conftest.py`, `test_hantu_stock_price.py`, `test_ticker.py`, `test_database.py`, `test_constants.py`
- 축소된 파일 4개: `test_ticker_api.py`, `test_chart.py`, `test_hantu_order.py`, `test_price.py`
- 생성된 파일 1개: `tests/conftest.py`
- 총 약 490줄 삭제, 588개 테스트 전체 통과 확인
