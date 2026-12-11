"""일봉 일자 범위 백필 스크립트.

사용:
    uv run python scripts/backfill_daily_candles.py --start 20240101 --end 20240131

휴장일(KrxClosedDayError/EmptyPykrxResponseError)은 skip + log. 다른 에러는 해당
일자만 실패로 처리하고 다음 일자 계속 진행. 운영 task와 달리 Slack 알림 없음
(수동 실행 가정). 일자 단위로 커밋하며, 실패한 일자만 롤백된다.

ENV_PROFILE에 따라 적재 대상 DB가 결정됨. 로컬 docker만 채우려면 `ENV_PROFILE=local` 명시.
"""

import argparse
from collections.abc import Iterator
from datetime import date, datetime, timedelta
import logging

from src.container import ApplicationContainer
from src.providers.pykrx_fundamental_client import KrxClosedDayError
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError
from src.scheduled_tasks.scope import configure_db_scoped, db_scoped
from src.service.daily_candle_sync_service import DailyCandleSyncResult

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill stock_daily_candles over a date range.")
    parser.add_argument("--start", required=True, help="YYYYMMDD")
    parser.add_argument("--end", required=True, help="YYYYMMDD")
    args = parser.parse_args()

    start = datetime.strptime(args.start, "%Y%m%d").date()
    end = datetime.strptime(args.end, "%Y%m%d").date()
    if start > end:
        raise SystemExit("--start must be <= --end")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    container = ApplicationContainer()
    # 리포지토리는 커밋을 진입점 경계에 맡긴다 — 스케줄러 task처럼 단위마다 @db_scoped 안에서
    # 서비스를 만들어야 커밋된다 (스코프 밖에서 만든 서비스는 레거시 세션을 잡아 종료 시 롤백).
    configure_db_scoped(container.database)

    @db_scoped
    def sync_one(d: date) -> DailyCandleSyncResult:
        return container.daily_candle_sync_service().sync(d)

    succeeded = skipped = failed = 0
    for d in _date_range(start, end):
        if d.weekday() >= 5:  # Sat/Sun
            skipped += 1
            continue
        try:
            result = sync_one(d)
            logger.info(
                "OK   %s upserted=%d skipped_unmapped=%d skipped_no_trade=%d",
                d, result.upserted, result.skipped_unmapped, result.skipped_no_trade,
            )
            succeeded += 1
        except (KrxClosedDayError, EmptyPykrxResponseError) as e:
            logger.info("SKIP %s (%s)", d, e)
            skipped += 1
        except Exception as e:
            logger.exception("FAIL %s: %s", d, e)
            failed += 1

    logger.info("백필 완료: succeeded=%d skipped=%d failed=%d", succeeded, skipped, failed)


def _date_range(start: date, end: date) -> Iterator[date]:
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


if __name__ == "__main__":
    main()
