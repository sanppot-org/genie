# 주주환원 스크리너 웹 페이지 — 설계 (short)

**날짜:** 2026-12-14 · **브랜치:** `feat/shareholder-screener`

## 의도
주주환원 스크리너(`scripts/screen.py`, CLI → 엑셀) 결과를 웹에서 본다. 목적은 **"어떤 종목이 통과했는지 훑어보기"**.

- 비목표: 종목 상세 드릴다운(연도별 추이·원자료), 기준값 조정 후 재실행, 결과 이력 저장.
- 안티골: CLI·엑셀과 다른 결과가 나오는 것. 같은 `ShareholderScreenerService`와 기본 설정을 그대로 쓴다.

## 접근 (사용자 선택: A)
- **A. 요청할 때 계산하고 메모리에 캐시** — 선택. 마이그레이션·작업 추가 없이 CLI와 동일한 계산을 쓴다. 단점은 재시작 후 첫 요청이 느린 것(수 초~10여 초)과 이력이 없는 것.
- B. 주간 작업으로 미리 계산해 DB에 저장 — 빠르고 이력이 남지만 테이블·마이그레이션·작업이 추가되어 코드가 2~3배. 이력이 필요해지면 이쪽으로 옮긴다.
- C. CLI 산출물(엑셀/JSON)을 웹에 올리기 — 수동 실행이 필요해 제외.

## 백엔드
- `GET /screening/shareholder-return` (기존 `src/api/routes/screening.py` 라우터)
  - 파라미터 없음. 기본 설정 `load_config(None)`, `as_of_year = default_as_of_year(오늘 KST)`, `years = cfg.years`, 전체 유니버스.
  - 응답 `GenieResponse[ShareholderScreeningResponse]`:
    - `as_of_year`, `years`, `computed_at`(계산 시각), `snapshot_date`(시가총액 기준일, 시세가 하나도 없으면 null)
    - `counts`: 통과 / 탈락 / 데이터 부족 수
    - `rows[]`: `code`, `name`, `sector`, `classification`, `score`(통과만), `market_cap`, `reason`(탈락 사유·부족 항목 = `reason_text`), `is_financial`, `metrics`(METRIC_KEYS → 값; 상태가 OK가 아니면 null)
- 캐시: 서비스 객체가 결과를 **KST 날짜 단위**로 메모리에 보관한다. 날짜가 바뀌면 다음 요청 때 다시 계산하므로, 매일 01:00 백필 정규화 결과가 다음 날 자동 반영된다. 동시에 첫 요청이 여러 개 들어오면 `threading.Lock`으로 한 번만 계산한다. 계산 중 예외가 나면 캐시하지 않고 오류를 응답한다.
- DI: `ApplicationContainer`에 스크리너용 provider/service(Singleton)를 추가한다. `KrDataProvider(database, pykrx_ticker_client, cfg)` 조립은 CLI와 같다.

## 프론트엔드
- 페이지 `web/app/screening/shareholder-return/page.tsx`. 헤더(`site-header.tsx`)에 "주주환원" 링크를 추가한다.
- TanStack Query로 API를 1회 조회한다. 계산이 오래 걸릴 수 있으므로 로딩 문구는 "스크리닝 계산 중(최대 수십 초)"으로 한다.
- 상단에 기준 사업연도, 시세 기준일, 계산 시각을 표시한다.
- 탭: [통과 N] [탈락 N] [데이터 부족 N]. 종목명·코드 검색은 클라이언트에서 처리한다(전체 약 2,600행을 한 번에 받음).
- 표 열:
  - 통과 탭: 순위, 종목, 점수, DPS CAGR, EPS CAGR, ROE 5년 평균, 주주환원율 5년, PER/5년평균, 시가총액. 기본 정렬은 점수 내림차순이고, 열 머리를 클릭하면 정렬이 바뀐다.
  - 탈락 탭·데이터 부족 탭: 종목, 업종, 시가총액, 사유.
- 금융업 종목에는 작은 배지를 붙인다(FCF 기준 미적용이라는 뜻).
- 스타일은 기존 `/screening` 표 컴포넌트(shadcn) 패턴을 따른다.

## 테스트
- 백엔드: API 통합 테스트 1개(provider를 fake로 바꿔 응답 형태와 counts 확인), 캐시 테스트 1개(같은 날짜면 1회 계산, 날짜가 바뀌면 재계산).
- 프론트: `pnpm --dir web lint` 및 `build`.

## 빌더에게 맡김 (내 판단으로 정함)
- 퍼센트·억/조 단위 표기 방식은 기존 `/screening` 페이지의 포맷터를 재사용한다.
- 응답이 커질 경우(약 1~2MB) GZip은 기존 미들웨어 설정을 따른다. 없으면 추가하지 않는다.
- 엑셀 다운로드 버튼은 넣지 않는다(비목표).
