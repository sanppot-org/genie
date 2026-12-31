# 버그/이슈 해결 기록

최신순 상단. 원인·해결·주의사항 3줄 요약.

## 2026-12-31: 분할 감지 수정주가 재보정이 후보 전 종목 실패 (네이버 3,000행 제한)

- **원인**: pykrx `get_market_ohlcv_by_date(adjusted=True)`는 `fchart.stock.naver.com/sise.nhn`에 `count`(시작일부터의 달력일 수, 1990년이면 약 13,500)를 보낸다. 이 주소가 3,001 이상이면 403 + 빈 본문을 주는데(12-30까지는 성공), pykrx가 빈 DataFrame으로 숨겨 "빈 응답"으로만 보였다.
- **해결**: 시작·종료일로 요청하는 `api.finance.naver.com/siseJson.naver`를 직접 호출. 겹치는 기간은 6종목 15,736행의 시·고·저·종가·거래량이 전부 같고, 2014년 이전도 수정주가로 준다. 4xx는 `NaverBlockedError`(재시도 없음), 5xx·429·해석 불가는 `NaverChartError`로 빈 응답과 구분해 로그에 남긴다.
- **주의**: ① 비공식 주소라 예고 없이 바뀔 수 있다. 전종목 연속 호출(약 2,800콜)은 새 주소로 시험하지 않았다. ② 1990-01~02는 원주가라 1990-03-02부터 요청한다. ③ 거래정지일은 예전처럼 건너뛰어 `adj_*`가 비고 원주가로 표시된다 — 2014년 이전 구간에도 같은 틈이 생긴다.

## 2026-12-28: 재무비율 동기화가 KIS 404로 전부 실패 → DART 캐시로 전환

- **원인**: KIS `finance/financial-ratio`가 본문 없는 404(12-14 639/639, 12-21 641/641, 12-28 연속 20회로 중단). 경로·TR ID·파라미터가 공식 샘플과 같아 우리 요청 문제가 아니다.
- **해결**: 이미 받아 둔 DART 사업보고서 캐시로 계산해 없는 행과 빈 칸만 채운다(DART 호출 0). KIS 재무비율 클라이언트·모델 삭제. 정의·예외는 SOT/decisions.md 2026-12-28.
- **주의**: ① 토 06:00 DART 재무 수집이 멈추면 재무비율도 멈춘다(14일 넘으면 알림). ② 기존 KIS 행의 자본잠식 부채비율은 여전히 0이라 "부채비율 < N" 조건을 통과할 수 있다. ③ DART 값은 액면분할을 소급 반영하지 않아 분할 전후 EPS·BPS·SPS가 이어지지 않는다.

## 2026-12-26: 업비트 주문 POST가 네트워크 오류 시 재전송돼 중복 주문될 수 있음

- **원인**: `make_api_request`가 메서드 구분 없이 ConnectionError/Timeout을 최대 3회 시도. 응답만 유실된 주문도 다시 보냈다. timeout도 없어 응답이 안 오면 무한 대기.
- **해결**: GET만 재시도하고 그 외 메서드는 1회만 전송. 기본 timeout `(5, 30)`초(KIS와 동일).
- **주의**: 주문 POST가 타임아웃으로 실패하면 **접수 여부를 알 수 없다** — 알림을 받으면 업비트 주문 내역을 직접 확인한다. 전략 캐시에도 포지션이 남지 않아, 확인 없이 재시작하면 다시 매수할 수 있다.

## 2026-12-25: 신규 상장·상폐 ETF가 앱 재시작 전까지 종목 동기화에 반영되지 않음

- **원인**: `stock.get_etf_ticker_list`가 읽는 pykrx `EtxTicker`가 싱글톤이라 첫 조회 결과를 프로세스 수명 동안 재사용. 첫 조회가 빈/비정상 응답이면 빈 DataFrame이 캐시돼 재시작 전까지 동기화 전체가 `KeyError: '시장'`으로 실패하는 문제도 있었다(둘 다 실제 pykrx 경로로 재현).
- **해결**: 같은 KRX 목록(`ETF_전종목기본종목`)을 매번 직접 조회(불필요하던 ETN·ELW 조회 제거). 빈/비정상 응답은 `EmptyPykrxResponseError`로 재시도. 자산 유형별로 활성 종목의 max(20건, 10%)를 넘게 사라지면 `MassDeactivationError`로 DB 변경 없이 중단 + Slack 알림(KOSPI/KOSDAQ 한쪽만 빈 경우도 해당).
- **주의**: ① 실제로 한도를 넘는 상폐가 쌓이면(예: 오래 방치한 로컬 DB) 동기화가 계속 중단된다 — `_MAX_DEACTIVATE_*`를 임시로 올려 1회 실행. ② 주식 종목명(`StockTicker`)도 싱글톤이라 **기존 주식의 사명 변경은 재시작 후 반영** — 미수정.

## 2026-12-24: 신규 상장 종목명이 "Empty DataFrame\nColumns: []\nIndex: []"로 저장

- **원인**: pykrx `StockTicker`(종목명 조회)는 싱글톤이라 **앱 시작 후 상장된 종목을 모른다** → `get()`이 None → `s["종목"]` TypeError를 `dataframe_empty_handler`가 삼키고 빈 DataFrame 반환 → `_coerce_name`이 `str()`로 저장. 종목 목록은 매번 새로 조회해 티커만 정상 추가됐다(0159M0·0158J0). 로그의 "--- Logging error ---"는 같은 핸들러의 잘못된 `logging.info(args, kwargs)` 호출 탓.
- **해결**: 문자열이 아닌 이름은 빈 값으로 정규화하고, 빈 이름은 시세 목록 응답(`get_market_ticker_and_name`)의 종목명으로 보완. 그래도 없으면 기존 이름 유지(신규는 종목코드) + WARNING.
- **주의**: ① 잘못 저장된 row는 다음 동기화의 이름 변경 경로로 교정된다. ② 재시작 전까지 pykrx의 "--- Logging error ---"는 계속 찍힌다(무해). ③ ETF 목록(`EtxTicker`)도 싱글톤이라 **신규 ETF 추가·상폐 반영은 앱 재시작 후에야** 된다 — 미수정.

## 2026-12-21: 손익계산서 동기화가 KIS OPSQ0001로 전종목 헛호출(5,544회) 후 "완료"로 끝남

- **원인**: 코드 아닌 KIS 측 거부. 로컬에서 같은 앱키로 재현 — 현재가는 정상, `finance/income-statement`(FHKST66430200)·`balance-sheet`는 `OPSQ0001 호출 전처리 오류`, `financial-ratio`·`profit-ratio`·`growth-ratio`는 HTTP 404. 파라미터 대/소문자·시장코드(J/UN)·`tr_cont`·Content-Type·연간/분기·종목을 바꿔도 동일, URL·tr_id·파라미터는 KIS 공식 샘플(open-trading-api master)과 일치. 다른 사용자 공개 저장소도 2026-11-21부터 같은 증상으로 DART로 우회.
- **해결**: 손익계산서·재무비율 sync가 호출 **연속 20회 실패** 시 외부 API 장애로 보고 중단(`aborted`) — 전종목 헛호출 방지, 그 전 성공분은 커밋. 중단/전부 실패 시 요약 로그를 ERROR로, Slack 알림에 "연속 실패로 중단" 추가.
- **주의**: 복구는 KIS 문의 또는 DART 전환(별도 작업). 자료 없는 종목처럼 띄엄띄엄 실패하는 경우는 성공 시 카운터가 리셋돼 중단되지 않는다.

## 2026-12-16: 스케줄 task를 수동 실행했더니 "완료" 로그만 찍히고 DB에 커밋되지 않음

- **원인**: `ApplicationContainer()` 생성 시 wiring이 `src.scheduled_tasks.tasks`의 모듈 속성을 주입 래퍼로 바꿔치기한다. 이 래퍼는 `@db_scoped` **바깥**에서 의존성을 해석하므로, 서비스·리포지토리가 스코프 토큰 없이 만들어져 레거시 `get_session()`을 잡는다 → `@db_scoped`는 커밋할 세션이 없고 레거시 세션은 커밋 없이 버려진다. 컨테이너 생성 **후** `tasks.sync_kr_stock_dividends()`를 부른 일회성 스크립트에서 발생(`upserted=1727` 로그, 실제 변경 0 — 행 `xmin`으로 확인). 로컬 재현: 주입 시점 스코프 토큰이 wiring 후 참조는 `None`, wiring 전 참조는 설정됨.
- **해결**: 수동 실행은 컨테이너 생성 **전에** task 함수 참조를 잡아 둔다(`job = tasks.sync_kr_stock_dividends` → `ApplicationContainer()` → `configure_db_scoped(container.database)` → `job()`). 운영 스케줄러는 `schedules.py`가 app.py의 컨테이너 생성 전에 `from ... import`로 원본을 잡아 영향 없음(12-11 배당·12-16 일봉 커밋 확인). 코드 수정 없음.
- **주의**: ① 수동 실행 후에는 로그가 아니라 DB로 반영을 확인한다(행 수, 또는 `age(xmin)`이 방금 쓴 다른 테이블보다 작은지). ② `upsert`(`on_conflict_do_update`)는 `updated_at`을 갱신하지 않아 `updated_at`만으로는 커밋 여부를 알 수 없다. ③ 같은 계열 함정: `scripts/backfill_*.py`도 서비스를 `@db_scoped` 안에서 만들어야 커밋된다(2026-12-11 항목).

## 2026-12-16: 배당 동기화가 EGW00201로 매일 실패(Slack) + KIS 재무 API 전수 실패가 무알림으로 묻힘

- **원인**: ① **배당(12-14~16 17:05, 회귀)**: 12-12 `v1.49.18`에서 연속조회 페이지 사이 `sleep(0.1)`을 없애고 공용 제한기(15건/초)에 맡겼는데, 15건/초도 EGW00201이 호출의 약 8% 발생(12-14 손익계산서 498회, 종목 sync 56회 재시도). 배당 연속조회는 재시도가 없어 약 106페이지째 한 번의 EGW00201로 job 전체 실패. 서버에서 KIS를 부르는 프로세스는 genie 하나뿐. ② **재무 API(무관, 기존 장애)**: KIS `finance/*`가 통째로 거부됨 — 손익계산서·대차대조표 `OPSQ0001 호출 전처리 오류`(HTTP 200), 재무비율·수익성비율 HTTP 404(본문 없음). 같은 앱키로 주식기본조회·추정실적은 정상. URL·tr_id·파라미터는 KIS 공식 샘플과 동일. 새 연결(`requests.get`)로 직접 불러도 같아 공유 Session 탓이 아님(12-16 서버에서 조회 API로 확인). DB상 손익계산서·재무비율 신규 행이 **2026-11-09 이후 0건**(3분기 202609 전무)이고 11월에도 앱은 동작(배당 행 11-10~11-17 생성) → **11월 중순부터 약 한 달째 실패**로 추정. 두 job은 종목별 실패를 삼키고 "완료"로 끝나 알림이 없었다(12-14: 5,542/5,542, 639/639 실패).
- **해결**: ① `_request`가 GET의 EGW00201 응답을 1·2·3초 쉬고 같은 요청으로 재전송(POST 제외) → 연속조회가 실패한 페이지부터 이어감. ② 기본 한도 15 → 10건/초. ③ sync가 예외 없이 끝나도 시도 호출이 전부 실패하면 Slack 알림(손익계산서·재무비율·소각결정·자사주 공시·자사주).
- **주의**: ① 재무 API는 코드로 못 고침 — KIS 공지·문의 확인 필요. 복구 전까지 월요일 19:00·19:45에 "전부 실패" 알림이 온다(의도). ② 배당은 매번 2025-12-01부터 다시 받으므로 다음 정상 실행에서 누락분이 채워진다. ③ EGW00201은 HTTP 500으로 온다(12-11 로그 실측) — 재전송 판별이 이 전제에 기댄다.

## 2026-12-12: 구글 시트 금·환율 갱신(`update_data`)이 평일 14:00~14:09 KST마다 실패 + Trades 시트 거래 시각 고정

- **원인**: ① FDR `GC=F`(국제 금)가 NaN을 반환 → `batch_update` JSON 직렬화에서 `ValueError: Out of range float values are not JSON compliant: nan` → **batch 전체 유실**(정상이던 환율·국내 금도 미반영). FDR은 야후 v8 chart 응답의 `null`을 그대로 DataFrame에 넣고(`FinanceDataReader/yahoo/data.py`), yfinance는 `history(keepna=False)`가 NaN 행을 버려 KRW=X는 안전. prod(arm) 로그 12-10·12-11 05:00~05:09 UTC에 매분 10회씩, 토요일(12-12)은 0회. 같은 시각 GC=F 마지막 일봉이 재작성되는 것을 직접 관측(Close·Volume 변경) — 평일 롤오버 중 `null`로 추정(NaN 행 자체는 미관측). ② `TradeRecord.timestamp`가 `Field(default=datetime.now(KST))`라 **모듈 import 시각으로 고정**(2025-10-19 `1a58d58`부터) — Trades 시트의 모든 거래 시각이 앱 시작 시각.
- **해결**: ① `price_data_collector._finite()`로 세 소스 값이 NaN/inf면 해당 소스를 실패 처리 → 그 셀만 스킵(옛 값·옛 시각 유지), 나머지는 정상 갱신. ② `default_factory=lambda: datetime.now(KST)`.
- **주의**: ① 롤오버 동안(평일 약 10분) 국제 금 셀은 갱신되지 않는다 — 의도된 동작. ② Trades 시트의 과거 거래 시각은 코드로 복구되지 않음(현재 잔고 0이라 신규 피해 없음). ③ FDR을 다른 곳에서 쓸 때도 마지막 행 NaN 가능성을 염두에 둘 것.

## 2026-12-12: 종목 동기화 KIS 업종 백필이 매일 1,273회 헛호출 → 수동 실행 시 EGW00201(초당 거래건수 초과)

- **원인**: `TickerSyncService.sync_pykrx`가 "둘 다 존재" 분기에서 `sector_large_code IS NULL`이면 매번 KIS `search_stock_info`를 호출. KIS가 섹터를 비워 주는 종목은 영원히 NULL이라 **active KR_STOCK 2,770개 중 1,273개를 매일 재호출**(해당 row `updated_at`이 2026-05-21에 정체 = 실제 변경 0). 루프에 호출 간격이 없고 `KisCompanyClient`는 EGW00201을 `except Exception → None`으로 삼켜 재시도도 없었다. 2026-12-11 19:38~39 수동 `POST /api/tickers/sync/kr-stock`에서 2건(413630·053300) 발생, 16:42 예약 실행은 무오류. 매매 영향 없음.
- **해결**: ① `tickers.kis_checked_at` 추가(alembic `020_ticker_kis_checked_at`, nullable ADD COLUMN). 응답을 받으면 섹터가 비어도 기록하고 30일간 재호출 안 함, 예외(재시도 소진)면 미기록 → 다음 실행에서 재시도. ② 실행당 KIS 호출 상한 200건(신규 → 미조회 → 오래된 순) + 호출 간격 0.1초(≤10/s). ③ `KisCompanyClient`가 EGW00201을 `KisRateLimitError`로 바꿔 재시도(재무비율 클라이언트와 동일 패턴). 기대: 첫 백필 약 7일 분산 후 일 호출 수 건(신규 상장 + 30일 재확인분).
- **주의**: ① 마이그레이션은 태그 배포 시 `deploy.sh`가 prod에 적용 — 배포 전 승인 필요. ② 상장 초기에 KIS가 섹터를 늦게 채우는 종목은 최대 30일 늦게 반영된다. ③ 리포트 수치(약 32초에 1,273회 ≈ 40/s 무오류)는 "실전 20/s" 가정과 맞지 않음 — 수동 실행 시 다른 KIS 호출과 겹쳤을 가능성. 실제 한도 확인은 미완. ④ 호출 간격은 서비스 로컬 sleep — 공용 rate limiter 도입 시 그쪽으로 통합.

## 2026-12-11: KRX 계정 비밀번호 만료로 pykrx 전면 실패 → 일봉·펀더멘털이 휴장일로 위장돼 무알림 skip

- **원인**: KRX 로그인이 `CD010`(패스워드 변경 필요)으로 실패. pykrx는 이를 예외 없이 print만 하고 세션을 None으로 둔 채 데이터 요청을 보내고, 비정상 응답은 pykrx `dataframe_empty_handler`가 빈 DataFrame으로 삼킨다 → 클라이언트가 `EmptyPykrxResponseError`로 3회 재시도(10~60s 대기) → 종목 동기화만 "possible KRX outage"로 오해 소지 있는 Slack 알림, **일봉·펀더멘털 태스크는 `EmptyPykrxResponseError`를 휴장일로 보고 info 로그만 남겨 조용히 skip**. prod(arm) 로그로 확인(`패스워드 변경 필요` → `일봉/펀더멘털 동기화 skip ... possible KRX outage`). DB 실측 **2026-11-20부터 3주간 무알림 누락**(일봉 11-20~12-10 15거래일, 펀더멘털 11-20~12-11 16거래일 0건).
- **해결**: `ensure_krx_login()`(pykrx `get_auth_session()` 선확인)을 KRX 조회 3곳(`PykrxTickerClient.fetch_all`, 펀더멘털·일봉 `fetch_by_date`) 맨 앞에 추가. 세션 None → 신규 `KrxAuthError`(Empty 계열 아님) → 재시도 없이 즉시 실패 → 세 태스크 모두 기존 `except Exception` 분기로 Slack 알림. 로그인 응답 파싱 실패(ValueError)만 `EmptyPykrxResponseError`로 정규화해 기존 장애 재시도 경로 유지. 실 KRX 검증: 정상 로그인 시 3종 조회 OK / 자격 증명 부재 시 3종 모두 0.0s에 `KrxAuthError`.
- **주의**: ① 같은 `.env`(08-21 이후 무변경)로 수 시간 뒤 로그인이 성공 — KRX 사이트에서 변경 연기 등으로 플래그가 풀린 것으로 보이며, **주기적으로 재발**한다. ② **prod 백필 완료(2026-12-11, v1.49.15 배포 후)**: 종목 동기화 1회(신규 56·비활성 23) → `POST /api/candles/sync/kr-stock?date=` 15거래일(일 2,656~2,662행) → `POST /api/fundamentals/sync/kr-stock?date=` 16거래일(일 2,723~2,725행) → `readjust_recent_splits(lookback_days=23)` 7종목 14,179행. DB 날짜별 건수가 전후 거래일과 같은 수준이고 후보 종목의 공백 구간 `adj_close`가 채워진 것까지 확인. ⑤ **`scripts/backfill_*.py`는 2026-05-21(`a1da05d`, 커밋을 `@db_scoped`/HTTP 미들웨어 경계로 이동) 이후 커밋을 하지 않는다** — 스코프 밖이라 레거시 `get_session()`으로 실행만 하고 종료 시 롤백되는데 로그는 `OK upserted=N`으로 찍힌다. 이번에도 스크립트 백필은 0행이었고 API로 다시 실행했다. **영향 범위는 주입 리포지토리를 쓰는 3개**(`backfill_daily_candles`·`backfill_fundamentals`·`backfill_dividends`)뿐이고, 나머지 7개는 `database.session_scope()` 기반 서비스라 스스로 커밋한다. **수정**: 3개 스크립트가 `configure_db_scoped(container.database)` 후 단위(일자/1년 청크)마다 `@db_scoped` 함수 *안에서* 서비스를 생성 — 리포 세션은 생성 시점에 정해지므로 호출만 감싸면 안 된다. 회귀 테스트 `tests/scripts/test_backfill_scripts.py`가 실제 `main()`을 파일 SQLite로 돌려 커밋 여부를 확인(수정 전 0≠2로 재현). ③ 틀린 비밀번호로 반복 로그인 테스트 금지(계정 잠금 위험) — 검증은 `KRX_ID=""`로 로그인 시도 자체를 막아서 한다. ④ `fetch_adjusted_by_ticker`는 네이버 소스라 KRX 인증 무관, 미적용.

## 2026-08-02: 장기 거래정지 후 재개 종목의 분할·감자 감지 누락 → 수정주가가 5배 틀린 값으로 잔존

- **원인**: `find_split_candidate_ticker_ids`가 직전 종가를 **윈도우 내 `LAG`** 로 구하고 스캔 범위를 `scan_from = since - 10일`(= `readjust_recent_splits`의 `lookback_days=10`과 합쳐 총 20일)로 잘랐다. 거래정지가 20일보다 길면 정지 이전 행이 스캔 밖으로 나가 재개 첫 행이 파티션 첫 행이 되고 `prev_close = NULL` → 급변이 후보에서 조용히 탈락. 버퍼 10일은 공휴일 연휴만 가정한 값이나 거래정지는 수 주~수 개월. prod 실측: 미래산업(025560) 21일 정지 후 1:5 감자로 재개했는데 미감지 → DB `adj_close` 60,300 vs 네이버 현재 12,060(**배율 0.200, 정확히 5배 오차**). 동일 패턴 KR모터스·티웨이홀딩스·디젠스·지슨 확인(공백 21~26일), 2026-04-01 이후만 **178종목/181건** 누락. NULL이 아니라 *틀린 값*이라 `price=adjusted` 차트·백테스트에 없던 절벽이 생긴다.
- **해결**: `LAG` → **거리 무관 상관 서브쿼리**(`prv.ticker_id = cur.ticker_id AND prv.date < cur.date ORDER BY prv.date DESC LIMIT 1`)로 교체하고 `scan_from` 버퍼 제거. `ix_stock_daily_candles_ticker_id_date` 역방향 인덱스 스캔으로 행당 1회 조회 → 스캔은 `since` 이후 행 수에만 비례. `prev_close > 0` 이 NULL(첫 거래일)도 걸러내므로 중복 `IS NOT NULL` 제거(참조 1회 = 서브쿼리 재평가 1회라 서브플랜 4→3). prod EXPLAIN ANALYZE: 566ms, 후보 4→**19종목**(2026-07-21 이후 윈도우).
- **주의**: ① 감지 밴드(`0.6`/`1.7`)는 그대로 — 이번 수정은 비교 *대상*을 못 찾던 문제이지 임계값 문제가 아니다. ② **이미 오염된 종목의 데이터는 코드 수정으로 복구되지 않는다** — `sync(ticker_codes=...)` 1회 재보정 필요(prod 쓰기 승인 대상, 미실행). ③ 분기 안전망(`resync_all_adjusted_candles`, 1/4/7/10월 1일)이 결국 덮지만 최대 3개월 오염이 남는다. ④ `partial_tickers` 경고는 Slack 미전송이라 부분 보정 실패가 조용히 묻힌다(미수정).
- **참고 — 최근 구간 `adj_close` NULL은 정상**: `adj_*`는 분기 안전망과 분할 감지만 채우고 일일 KR 캔들 동기화는 건드리지 않는다. 분할 없는 종목은 factor가 1.0이라(삼성전자 2019·2022·2025 확인) NULL → 원주가 폴백으로 값이 맞다.

## 2026-06-11: 자회사 주식소각결정 공시가 모회사로 오귀속 (스크리너 소각비율 부풀림) — codex·OMC 교차검증

- **원인**: `DartCompanyClient.fetch_cancellation_events`의 자회사 배제 필터(`row_stock_code != stock_code`)가 무력. DART `list.json`은 `corp_code`로 서버 필터되어 모든 row의 stock_code가 조회 대상(=공시 제출자) 코드 → 비교가 절대 성립 안 함. 모회사가 자회사(주로 비상장) 소각을 대신 공시한 "주식소각결정(자회사의 주요경영사항)"은 제출자=모회사라 stock_code도 모회사 → 키워드·stock_code 필터 둘 다 통과해 자회사 소각이 모회사 `annual_cancel_ratio`(8점)·`regular_buyback`(7점)을 부풀림. prod 실측 892건 중 **36건(21종목)** 오귀속, 35건은 소각수량까지 보유.
- **해결**: 무력한 stock_code 비교를 제거하고 `report_nm`에 `_SUBSIDIARY_DISCLOSURE_MARKER="자회사의 주요경영사항"`(괄호 없는 부분문자열) 포함 시 배제로 교체. document() 원문 fetch 전에 배제. 회귀 테스트 추가(stock_code 동일한 자회사 row 배제 + document 미호출 검증, `__new__`로 OpenDartReader 생성자 우회).
- **데이터 정리 완료(2026-06-11)**: 코드 수정은 미래 적재만 차단하므로 기존 적재분을 일회성 삭제. 트랜잭션+가드(>50건 시 롤백)로 `DELETE … WHERE report_nm LIKE '%(자회사의 주요경영사항)%'` 실행 — **prod(140.245.67.107) 36건 삭제(892→856), 잔존 0 독립 확인**. local docker는 전체 3건·자회사 0건이라 대상 없음. 점수는 실시간 계산이라 다음 조회부터 21종목 자동 정정.
- **주의**: ① 배제 패턴은 정상 자기 공시("주식소각결정"/"[기재정정]주식소각결정")엔 없는 "주요경영사항" 공시 계열 전용이라 false-positive 없음. ② 다른 자회사 공시명 변형이 생기면 마커 누락 가능 — prod `report_nm` 분포 재확인으로 가드.

## 2026-06-10: 배당절차 개선으로 fiscal_year +1 오귀속 → 연속인상 streak=0 (KG케미칼) — codex 2R 교차검증

- **원인**: 배당절차 개선(2023~)으로 12월 결산 종목이 배당기준일을 결산일(12/31)→익년 봄(3~4월)으로 이전. KIS `ksdinfo_dividend`는 봄 실배당 record + `(N-1)-12-31 dps=0 결산` 폐지 placeholder를 함께 내려주는데, ① placeholder는 `dps<=0`이라 적재 제외되어 fiscal 2025 공백, ② 봄 record는 `fiscal_year=record_date.year`(=2026)로 오적재 → `_calc_streak` recency 앵커(`years_desc[0]!=cutoff_year`) 실패로 streak=0. KG케미칼 FY2023 120→FY2024 130→FY2025 150(record 20260415) 연속인상인데 0. prod 동일 패턴(fys⊇{2024,2026}∧2025∉) **117종목**(상승69/동결35/하락12).
- **해결**: sync에서 ticker별 `(N-1)-12-31 dps=0 결산` placeholder 연도를 앵커로 수집 → 봄(1~6월) 결산배당이고 짝 placeholder가 있으면 `fiscal_year=record_year-1` 보정(없으면 미보정 → 상시 봄결산형 오탐 차단). placeholder는 여전히 미적재(앵커 전용). 일일 sync 윈도우 `from_date=min(today-30d,(today.year-1)-12-01)`로 확장해 봄 record와 placeholder 동시 수집. UPSERT 키 `(ticker_id,record_date,kind)`·`set_`에 fiscal_year 포함 → 광역 재동기화로 in-place 보정. 죽은 `divi_aplc_yymm`/`_parse_fiscal_year`·모델 필드 제거(KIS live 미제공 확정: 25,791건 전부 fiscal_year==record_date.year).
- **주의**: ① KIS·DART 모두 특별배당 구분 필드 없음(특별배당은 결산 현금배당에 흡수). ② placeholder만 있고 봄 실배당 없으면 그 해 **무배당**(포스코퓨처엠 FY2024) — (A)는 봄 dps>0일 때만 보정해 무관. ③ **prod 광역 재동기화는 사용자 직접**(로컬 prod 백필 금지), older 봄 record까지 보정하려면 `from`을 2023-12 이상으로. ④ 교차검증은 read-only `codex exec`(또는 `/codex:review`)로, codex-rescue write 경로 금지.
- **prod 재동기화 결과(2026-06-10, from=2023-12-01)**: received 35,460 / upserted 4,428. KG케미칼 `2026-04-15` → fiscal_year 2025 보정 확인(120→130→150 연속 복원). 117종목 중 **114 보정, 3 잔존**.
- **알려진 한계 — placeholder 미발급 종목 미보정(잔존 3)**: KIS가 `(N-1)-12-31 dps=0` placeholder를 **모든 제도변경 종목/연도에 주지 않음**(라이브 확인). 농심(004370): placeholder 전무(구 Dec 실배당→봄 직행), FY2025 6000 미보정. 삼천리(004690): 2023·2024 placeholder는 있으나 2025 누락 → 2026 봄건 미보정. SV인베스트먼트(289080): 상시 3월 결산(Dec 이력 전무) → **미보정이 정당**(제도변경 아님). 강화안("과거 Dec 결산 이력 보유" 판별)은 **결산월 변경(12월→3월) 종목 오보정** + 이력조건 **시점 의존성**(재동기화 시점 따라 fiscal_year 달라짐) 리스크로 codex 교차검증서 단순 전환 기각, 사용자 결정으로 **현재(placeholder 규칙) 수용**. DART 결산월 교차가 유일한 확실 차단책이나 효용 대비 보류. 구조적 재발(제도변경 확산+placeholder 비일관) 가능 — 추후 DART 결산월 도입 시 재검토.

## 2026-05-30: 스크리너 배당연속증가(`_calc_streak`) 정확성 결함 — codex·OMC critic 교차검증

- **누락 연도(gap)가 연속을 끊지 않음(HIGH)**: `dividend_service._calc_streak`이 정렬된 연도 **배열 인덱스**를 인접 비교해, 배당 중단 연도(dps<=0은 sync 미적재 → row 결측)가 있어도 그 양옆 연도를 "연속"으로 잘못 인정. 예: 2020·2021·2023만 있고 2022 중단 → streak=2(정답 0). → 비교 전 `years_desc[i] - years_desc[i+1] != 1`이면 break.
- **recency 앵커 부재(HIGH)**: cutoff는 미래/진행중 연도만 제거할 뿐, 최신 데이터 연도가 cutoff_year인지 미검사 → 수년 전 배당 끊긴 종목도 과거 행진으로 점수 획득. → `years_desc[0] != cutoff_year`면 0 반환. 분기배당(`is_quarterly_dividend_bulk`)·cutoff 5월 경계는 정상 확인.
- **주의(미수정·운영성)**: ① 과거 회계연도가 부분 백필되면 연간 dps 합 과소 → 허위 증감(전체 히스토리 백필 필요). ② `fiscal_year`는 KIS `divi_aplc_yymm`("배당기준연월", record 기준) — 12월 결산은 정상이나 비-12월 결산은 ±1 오귀속 가능. ③ KIS가 분기지급을 "중간"으로 주면 분기배당 미탐지. 회귀 테스트 추가(gap/stale), 충돌하던 기존 테스트는 명시적 `today`로 결정화.

## 2026-05-30: DART 자사주 소각 수집 — 파싱·결측·마이그레이션 이슈

- **소각 구조화 API 부재**: KIS에 자사주 소각 데이터 전무, DART에도 소각 전용 구조화 JSON 없음(OpenDartReader `event()` 미지원). → `list()`로 "주식소각결정" 공시 식별 후 `document()` 원문 정규식 파싱. 주의: 레이블(`소각할 주식의 종류와 수`/`소각예정금액`/`소각 예정일`/`이사회결의일`)은 일정하나 보장은 없음 → 파싱 실패는 raise 말고 WARN+skip, fixture(삼성 20250218800029) 회귀 테스트로 고정.
- **라벨 변형으로 파싱 실패(prod 백필 중 발견)**: 삼성 양식만으로 만든 정규식이 다수 종목 양식을 놓침. ① `이사회결의일(결정일)`(삼성) vs `이사회결의일`(다수, 괄호 없음) → resolution_date 정규식이 `(결정일)`을 필수로 봐 전체 파싱 실패. → `이사회결의일\s*(?:\(결정일\))?\s*(날짜)`로 선택적 처리. ② `발행주식 총수`(공백) vs `발행주식총수`(붙임)은 이미 `\s*`로 무관. 주의: 변형 양식(나무가 190510 등) 회귀 테스트 추가. 실패 문서 4건 재파싱 정상 확인 후 prod 백필 재개.
- **결측 vs 진짜 0(스크리너 점수)**: ③ 자사주 보유 "없음→5점"의 "없음"은 0주(데이터 존재)임. `stock_treasury_stocks` row 자체가 없는 미백필 종목을 5점 주면 최고점 오류 → row 없음=0점+N/A로 처리(결측≠0주). PER/PBR 결측=0 정책과 일치.
- **alembic 015 `id` 컬럼 버그**: `Identity(always=True)` + `nullable=True` 동시 선언 → Postgres `conflicting NULL/NOT NULL`. → `nullable=False`로 수정(014와 동일). 주의: Identity는 NOT NULL 함의.
- **DART 초기 backfill 레이트리밋**: (선행) KIS와 달리 DART 분당 1,000건 여유 있으나, 소각은 종목당 list+공시별 document라 호출량 큼 → 증분 가드 + 백필/스케줄러 분리.
