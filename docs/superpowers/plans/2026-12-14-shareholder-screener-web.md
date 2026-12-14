# 주주환원 스크리너 웹 페이지 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 주주환원 스크리너 결과(통과·탈락·데이터 부족)를 웹 페이지 `/screening/shareholder-return`에서 본다.

**Architecture:** FastAPI `GET /api/screening/shareholder-return`이 기존 `ShareholderScreenerService`를 기본 설정으로 실행한다. 결과는 KST 날짜 단위로 메모리에 캐시하고, Lock으로 첫 계산을 한 번만 한다. Next.js 페이지는 전체 행을 1회 받아 탭·검색·정렬을 클라이언트에서 한다.

**Tech Stack:** FastAPI, dependency_injector, Pydantic. Next.js 16, React 19, TanStack Query, Tailwind v4, shadcn/ui.

**Spec:** `docs/superpowers/specs/2026-12-14-shareholder-screener-web-design.md`

## Global Constraints

- 계산은 CLI와 동일해야 한다. `load_config(None)`, `default_as_of_year(today_kst)`, `years = cfg.years`, `universe = None`, `KrDataProvider(database, pykrx_ticker_client, cfg)`.
- 새 외부 라이브러리는 추가하지 않는다(백엔드·프론트 모두).
- 코드 수정 후 백엔드는 `uv run ruff check src/ tests/` → `uv run mypy src/` → `uv run pytest tests/` 순으로 돌린다. 프론트는 `pnpm --dir web lint`와 `pnpm --dir web build`를 돌린다.
- 테스트 코드는 구현 코드의 2배 이하.
- 커밋은 이 브랜치에만 한다(Conventional Commit, 한국어 요약). 마지막 줄은 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. push·DB·서버 작업은 금지.
- 금액·비율 표시는 `web/lib/utils.ts`의 `formatNumber`/`formatPercent`를 재사용한다.

## Review Focus

- 계산 중 예외(KRX 로그인 실패 등)가 캐시에 남으면 그날 하루 종일 오류가 난다 → 예외는 캐시하지 않는다.
- 시세 조회 실패 시 `market_cap`이 모두 null이어도 응답은 정상이어야 한다(`snapshot_date: null`). 프론트는 "-"로 표시한다.
- NaN·inf 지표 값이 JSON 직렬화를 깨뜨리면 안 된다 → 상태가 OK가 아니거나 유한수가 아니면 null.
- 첫 요청이 수십 초 걸려도 프론트가 타임아웃·재시도 폭주를 일으키면 안 된다 → `retry: false` 또는 1회, `staleTime`을 길게.
- 같은 날 동시 요청 2개가 계산을 두 번 하면 안 된다 → Lock.

---

### Task 1: 백엔드 — 캐시 서비스 + API

**Files:**
- Modify: `src/service/shareholder_screener/models.py` (`ScreenResult`에 `snapshot_date: date | None = None` 추가)
- Modify: `src/service/shareholder_screener/service.py` (`screen`이 snapshots 중 첫 `as_of`를 `snapshot_date`로 채운다)
- Create: `src/service/shareholder_screener/cached.py`
- Modify: `src/container.py` (provider·service Singleton, 라우트 모듈 wiring 확인)
- Modify: `src/api/schemas.py`, `src/api/routes/screening.py`
- Test: `tests/service/shareholder_screener/test_cached.py`, `tests/api/test_shareholder_screening_api.py`

**Interfaces:**
- Produces: `class CachedShareholderScreener` (`cached.py`)
  - `__init__(self, service_factory: Callable[[], ShareholderScreenerService], years: int, today: Callable[[], date] = <KST 오늘>)`
  - `get(self) -> ScreenResult`: 오늘(KST) 결과가 캐시에 있으면 반환한다. 없으면 Lock 안에서 다시 확인한 뒤 `screen(None, default_as_of_year(today), years)`로 계산해 저장한다. 예외는 그대로 전파하고 저장하지 않는다.
- Produces: 응답 스키마(`schemas.py`)
  - `ShareholderScreeningRow`: `code: str`, `name: str`, `sector: str | None`, `classification: Literal["통과","탈락","데이터 부족"]`, `score: float | None`, `market_cap: float | None`, `reason: str`, `is_financial: bool`, `metrics: dict[str, float | None]`
  - `ShareholderScreeningResponse`: `as_of_year: int`, `years: int`, `computed_at: datetime`, `snapshot_date: date | None`, `counts: dict[str, int]`(키 "통과", "탈락", "데이터 부족"), `rows: list[ShareholderScreeningRow]`
- Produces: `GET /api/screening/shareholder-return` → `GenieResponse[ShareholderScreeningResponse]`. 행 정렬: 통과(점수 내림차순) → 탈락 → 데이터 부족, 같은 그룹 안에서는 종목코드 오름차순. `metrics`는 `METRIC_KEYS` 전부를 담고, `status != OK`이거나 유한수가 아니면 null.
- Container: `shareholder_screener = providers.Singleton(CachedShareholderScreener, ...)`. 테스트에서 `container.shareholder_screener.override(...)`로 바꿔 끼울 수 있어야 한다. `computed_at`은 캐시가 계산한 시각을 쓴다(`CachedShareholderScreener`가 함께 보관하고, `get()`이 `(ScreenResult, datetime)`을 반환해도 된다. 반환형은 구현자가 정하되 위 응답 필드를 채울 수 있어야 한다).

- [ ] **Step 1: 캐시 테스트 작성** — `test_cached.py`
  - `test_same_day_computes_once`: fake service 팩토리의 호출 수를 센다. 같은 날 `get()`을 2회 호출하면 `screen`은 1회만 불린다.
  - `test_new_day_recomputes`: `today`를 바꾸면 `screen`을 다시 부르고, `as_of_year`는 `default_as_of_year(새 날짜)`다.
  - `test_exception_not_cached`: 첫 호출에서 예외가 나면 그대로 전파되고, 다음 호출에서 다시 계산한다.
- [ ] **Step 2: 실패 확인** — `uv run pytest tests/service/shareholder_screener/test_cached.py -v`는 ImportError로 실패해야 한다.
- [ ] **Step 3: `cached.py` 구현**, `ScreenResult.snapshot_date` 추가, 서비스에서 채우기.
- [ ] **Step 4: API 테스트 작성** — `test_shareholder_screening_api.py`
  - fake `ScreenResult`(통과 1, 탈락 1, 데이터 부족 1)를 반환하는 override를 쓴다. `GET /api/screening/shareholder-return`가 200이고, `counts == {"통과":1,"탈락":1,"데이터 부족":1}`, 첫 행이 통과 종목이며, NaN 지표는 null, 비-OK 지표도 null인지 확인한다.
  - 캐시 `get()`이 예외를 던지면 5xx로 응답하는지 확인한다(기존 exception handler 규약을 따른다).
- [ ] **Step 5: 스키마·라우트·container 구현** 후 `uv run pytest tests/api/test_shareholder_screening_api.py tests/service/shareholder_screener -v`가 PASS해야 한다.
- [ ] **Step 6: 전체 검증** — ruff, mypy, pytest 전체 PASS.
- [ ] **Step 7: Commit** `feat(screener): 주주환원 스크리닝 결과 API(KST 일 단위 메모리 캐시)`

### Task 2: 프론트엔드 — 페이지 + 메뉴 + 문서

**Files:**
- Modify: `web/lib/types.ts` (Task 1 응답과 같은 이름의 TS 타입 `ShareholderScreeningRow`, `ShareholderScreeningResponse`)
- Create: `web/lib/use-shareholder-screening.ts`
- Create: `web/app/screening/shareholder-return/page.tsx`
- Modify: `web/components/site-header.tsx` ("필터" 다음에 "주주환원" → `/screening/shareholder-return`)
- Modify: `docs/shareholder-screener.md` (웹 페이지 절 추가: 경로, 캐시 동작, 첫 요청 지연)

**Interfaces:**
- Consumes: `GET /api/screening/shareholder-return` (Task 1)
- Hook: `useShareholderScreening()` → `useQuery({ queryKey: ["shareholder-screening"], queryFn: apiGet(...).then(r => r.data), staleTime: 30분, retry: 1, refetchOnWindowFocus: false })`

- [ ] **Step 1: 타입·훅 작성** (기존 `use-screening.ts` 패턴).
- [ ] **Step 2: 페이지 작성**
  - 헤더 줄: "주주환원 스크리너", 기준 사업연도 `as_of_year`, 시세 기준일 `snapshot_date ?? "없음"`, 계산 시각.
  - 로딩: "스크리닝 계산 중… (첫 계산은 수십 초 걸릴 수 있습니다)". 오류: 메시지와 다시 시도 버튼(`refetch`).
  - 탭 버튼 3개: `통과 {counts.통과}` / `탈락 {n}` / `데이터 부족 {n}`, 기본은 통과. 탭은 기존 페이지의 Button variant 패턴을 따른다.
  - 검색 Input: 종목명·코드 substring(대소문자 무시), 탭과 함께 적용.
  - 통과 탭 열: 순위(점수 정렬 기준 1..n), 종목(이름 + 코드 작은 글씨 + 금융업이면 "금융" 배지), 점수(`formatNumber(score, 1)`), DPS CAGR(`dps_cagr`), EPS CAGR(`eps_cagr`), ROE 5년(`roe_avg_5y`), 환원율 5년(`shareholder_return_ratio_5y`), PER/5년평균(`per_vs_5y_avg`, 숫자 2자리), 시가총액(억 원, 1조 이상이면 조 1자리).
    - 퍼센트는 `formatPercent(v, 1)`. 소수 비율이 들어오므로 `formatPercent`의 입력 단위를 확인하고 맞춘다.
    - 열 머리를 클릭하면 정렬이 바뀌고(점수 기본 내림차순), null은 항상 맨 뒤로 간다.
  - 탈락·데이터 부족 탭 열: 종목, 업종(`sector`), 시가총액, 사유(`reason`, 줄바꿈 허용).
- [ ] **Step 3: 헤더 링크 추가 + 문서 절 추가.**
- [ ] **Step 4: 검증** — `pnpm --dir web lint`와 `pnpm --dir web build` 통과.
- [ ] **Step 5: Commit** `feat(web): 주주환원 스크리너 결과 페이지`
