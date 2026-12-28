"""재무비율(ROE·성장률·부채비율 등) DART 백필 — 없는 행과 빈 칸만 채운다. 이미 있는 값은 바꾸지 않는다.

사용:
    uv run python scripts/backfill_financial_ratios.py --dry-run              # 채울 건수만 확인
    uv run python scripts/backfill_financial_ratios.py --from-year 2015
    uv run python scripts/backfill_financial_ratios.py --tickers 005930,000660

DART를 호출하지 않고 캐시(`dart_raw_reports`, `stock_annual_financials`)만 읽는다. 멱등이라 재실행해도 안전하다.
DB 대상은 ENV_PROFILE로 결정된다 — prod 주의. KIS가 0으로 준 행 교체는 scripts/replace_zero_financial_ratios.py.
종료 코드: 문제가 있으면 1.
"""

import argparse
from datetime import datetime
import logging
import sys

from src.constants import KST
from src.container import ApplicationContainer
from src.providers.dart_financial_client import DART_MIN_YEAR

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fill missing stock_financial_ratios from cached DART annual reports.")
    parser.add_argument("--from-year", type=int, default=DART_MIN_YEAR, help=f"시작 사업연도 (기본 {DART_MIN_YEAR})")
    parser.add_argument("--to-year", type=int, default=None, help="끝 사업연도 (기본 올해)")
    parser.add_argument("--tickers", default=None, help="쉼표 구분 종목코드 (기본: 활성 보통주 전체)")
    parser.add_argument("--dry-run", action="store_true", help="저장하지 않고 건수만 출력")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    container = ApplicationContainer()
    logger.info("대상 DB: %s", container.database().engine.url.render_as_string(hide_password=True))
    to_year = args.to_year or datetime.now(KST).year
    stock_codes = [c.strip() for c in args.tickers.split(",") if c.strip()] if args.tickers else None
    result = container.financial_ratio_sync_service().sync(
        years=list(range(args.from_year, to_year + 1)), stock_codes=stock_codes, dry_run=args.dry_run,
    )
    sys.exit(1 if result.broken else 0)


if __name__ == "__main__":
    main()
