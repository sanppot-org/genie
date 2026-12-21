"""손익계산서(매출·영업이익·순이익) DART 백필 스크립트.

사용:
    # 2015년~올해 전 보고서(분기·반기·사업) 수집 + 정규화. 예산이 모자라면 같은 명령을 다음 날 재실행하면 이어서 채운다.
    uv run python scripts/backfill_income_statements.py --from-year 2015 --budget 15000

    # 일부 종목만
    uv run python scripts/backfill_income_statements.py --from-year 2020 --tickers 005930,000660

최신 보고서부터 (보고서 → 회사) 순으로 수집하고 캐시(`dart_raw_reports`)된 키는 호출하지 않는다.
DART 일일 한도(키당 약 20,000콜)는 같은 키를 쓰는 다른 수집(토 06:00 DART 재무, 월 19:00 손익계산서)과 나눠 쓴다.
DB 대상은 ENV_PROFILE로 결정된다 — prod 주의. 앱 스케줄러를 점유하지 않도록 독립 프로세스로 실행한다.
종료 코드: 한도초과·점검·연속 실패 중단 또는 실패 건이 있으면 1, 아니면 0.
"""

import argparse
from datetime import datetime
import logging
import sys

from src.constants import KST
from src.container import ApplicationContainer
from src.providers.dart_financial_client import DART_MIN_YEAR
from src.scheduled_tasks.scope import configure_db_scoped
from src.service.income_statement_sync_service import IncomeStatementSyncService

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill stock_income_statements from DART periodic reports.")
    parser.add_argument("--from-year", type=int, default=DART_MIN_YEAR, help=f"시작 사업연도 (기본 {DART_MIN_YEAR})")
    parser.add_argument("--to-year", type=int, default=None, help="끝 사업연도 (기본 올해)")
    parser.add_argument("--tickers", default=None, help="쉼표 구분 종목코드 (기본: 활성 보통주 전체)")
    parser.add_argument("--budget", type=int, default=15_000, help="일일 DART 호출 예산")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    container = ApplicationContainer()
    configure_db_scoped(container.database)
    to_year = args.to_year or datetime.now(KST).year
    service = IncomeStatementSyncService(
        database=container.database(),
        collector=container.dart_financial_collector(),
        client=container.dart_financial_client(),
        daily_budget=args.budget,
    )
    stock_codes = [c.strip() for c in args.tickers.split(",") if c.strip()] if args.tickers else None
    result = service.sync(years=list(range(args.from_year, to_year + 1)), stock_codes=stock_codes)
    logger.info("백필 완료: %s", result)
    sys.exit(1 if result.broken else 0)


if __name__ == "__main__":
    main()
