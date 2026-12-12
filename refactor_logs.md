# 리팩토링 기록

최신순 상단. 각 항목 3줄 요약 원칙(AS-IS/TO-BE, 삭제 라인 수, 성능/안전 지표).

## 2026-12-12: KIS 호출 효율 개선 1차 (토큰 캐시·금 시세 장중·체결대조 중복 제거)

- **AS-IS**: ① `_get_token`이 요청마다 토큰 파일 읽기+파싱, 국내/해외 싱글톤이 락 없이 같은 파일 공유 → 동시 만료 시 중복 발급(8스레드 동시 호출 시 `tokenP` 8회, KIS 1분 1회 제한 위반)·토큰 원문 INFO 로그. ② `update_data`가 국내 금 시세를 24시간 매분 조회(1,440회/일). ③ `reconcile_fills`가 종목마다 동일한 전종목 체결조회를 DB 세션 안에서 반복.
- **TO-BE**: ① 경로별 메모리 캐시+락, 파일은 원자 교체·프로세스 간 공유용 → 동시 호출 시 발급 1회, 평시 디스크 I/O 0, 토큰 로그 제거. ② KIS 조회를 평일 09:00~15:40 KST로 제한 → 주당 10,080회 → 약 2,000회(약 80%↓). ③ 거래소별 1회·트랜잭션 밖 조회(대상 선정 헬퍼 `_pending_targets` 추출).
- **삭제 라인 수**: src 54줄 삭제(+109). 검증: ruff/mypy 통과, pytest 신규 4건 통과·기존 실패 집합 불변(환경 config 미구성분).

## 2026-05-30: buyback/treasury sync 커밋 패턴 통일 + 죽은 코드 제거

- **AS-IS**: `BuybackSyncService`/`TreasuryStockSyncService`가 주입 repo의 세션에 `bulk_upsert`만 하고 커밋을 `@db_scoped`(스케줄러 런타임)에만 의존 → **standalone 백필 스크립트에선 커밋 주체 없음 → 롤백**(로그 upserted=N, 실제 0행). 또 전종목 DART 호출 동안 단일 트랜잭션 점유(idle-in-transaction 위험).
- **TO-BE**: 두 서비스를 `IncomeStatementSyncService` 패턴으로 통일 — `Database` 주입 + 짧은 `session_scope`로 티커 로드 + DART 호출은 트랜잭션 밖 + `session_scope`로 커밋. standalone/스케줄러 모두 정상 커밋(로컬 검증: buyback 28행·treasury 4행 영속).
- **죽은 코드 제거(D)**: `BuybackService.is_regular_buyback`(소비처 0 + 매입만 카운트해 "매입·소각" 스펙 불일치) → `ScreeningService` bulk 판정(매입 OR 소각)으로 대체. `src/service/buyback_service.py`(36줄) + `tests/service/test_buyback_service.py`(84줄) **삭제 = 120줄**.
- 검증: ruff/mypy 통과, pytest 826 passed.
