"""DART 재무 수집 + 정규화 스크립트 (스크리너용 연간 재무, 10년치 권장).

사용:
    uv run python scripts/collect_dart_financials.py --years 10
    uv run python scripts/collect_dart_financials.py --tickers 005930,033780 --years 10 --as-of-year 2025
    uv run python scripts/collect_dart_financials.py --normalize-only

대상 = 활성 KR_STOCK 보통주(우선주·스팩 제외), 최근 영업일 시가총액 내림차순(조회 실패 시 종목코드순).
캐시(`dart_raw_reports`)된 키는 호출하지 않아 한도 초과·중단 후 재실행하면 이어서 수집한다.
종료 코드: 한도초과(quota)·점검(maintenance)·연속 실패(errors) 중단 또는 실패 호출이 있으면 1, 아니면 0.
DB 대상은 ENV_PROFILE로 결정된다 — 로컬 docker만 채우려면 `ENV_PROFILE=local` 명시.
"""

import argparse
from datetime import date, datetime, timedelta
import logging
import sys

from src.constants import KST, AssetType
from src.container import ApplicationContainer
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, PykrxTickerClient
from src.scheduled_tasks.scope import configure_db_scoped, db_scoped
from src.service.dart_financial_collector import CollectResult, default_as_of_year, screening_universe
from src.service.dart_financial_normalizer import NormalizeResult

logger = logging.getLogger(__name__)

_MARKET_CAP_LOOKBACK_DAYS = 7


def _order_by_market_cap(stock_codes: list[str], ticker_client: PykrxTickerClient, today: date) -> list[str]:
    """최근 영업일(오늘~7일 전) 시가총액 내림차순. 조회 실패 시 WARNING 후 종목코드순. 시총 없는 종목은 뒤(코드순)."""
    for back in range(_MARKET_CAP_LOOKBACK_DAYS + 1):
        base_date = today - timedelta(days=back)
        try:
            rows = ticker_client.fetch_market_cap(base_date)
        except EmptyPykrxResponseError:
            continue
        except Exception as e:  # 시총은 정렬 최적화일 뿐 — KrxAuthError·네트워크·파싱 오류로 수집을 막지 않는다
            logger.warning("시가총액 조회 실패(%s: %s) — 종목코드순으로 진행", type(e).__name__, e)
            return sorted(stock_codes)
        cap = {r.ticker: r.market_cap for r in rows}
        logger.info("시가총액 기준일 %s (%d종목)", base_date, len(rows))
        return sorted(stock_codes, key=lambda c: (-cap.get(c, float("-inf")), c))
    logger.warning("최근 %d일 시가총액 응답이 모두 비어 있음 — 종목코드순으로 진행", _MARKET_CAP_LOOKBACK_DAYS)
    return sorted(stock_codes)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect DART financials and normalize them into stock_annual_financials.")
    parser.add_argument("--years", type=int, default=10, help="as_of_year 포함 직전 N년 (기본 10 → N+1개 연도)")
    parser.add_argument("--as-of-year", type=int, default=None, help="최신 사업연도 (기본: 오늘 기준 default_as_of_year)")
    parser.add_argument("--tickers", default=None, help="쉼표 구분 종목코드. 지정 시 이 코드만(순서 유지)")
    parser.add_argument("--budget", type=int, default=15000, help="일일 DART 호출 예산")
    parser.add_argument("--refresh", action="store_true", help="캐시 무시하고 재조회")
    parser.add_argument("--normalize-only", action="store_true", help="수집 없이 저장된 원본만 정규화")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    container = ApplicationContainer()
    # 리포지토리·서비스 쓰기는 진입점 경계(@db_scoped)에서 커밋된다.
    configure_db_scoped(container.database)
    today = datetime.now(KST).date()
    as_of_year = args.as_of_year if args.as_of_year is not None else default_as_of_year(today)
    years = list(range(as_of_year - args.years, as_of_year + 1))

    @db_scoped
    def load_universe() -> list[str]:
        return screening_universe(container.ticker_repository().find_by_asset_type(AssetType.KR_STOCK))

    if args.tickers:
        stock_codes = [c.strip() for c in args.tickers.split(",") if c.strip()]
    else:
        stock_codes = _order_by_market_cap(load_universe(), container.pykrx_ticker_client(), today)
    logger.info("대상 %d종목, 연도 %d~%d, 예산 %d", len(stock_codes), years[0], years[-1], args.budget)

    collected: CollectResult | None = None
    if not args.normalize_only:
        collected = container.dart_financial_collector().collect(stock_codes, years, args.budget, refresh=args.refresh)
        print(collected)
    normalized: NormalizeResult = container.dart_financial_normalizer().normalize(stock_codes)
    print(normalized)

    failed = (collected is not None and (collected.stopped_reason in ("quota", "maintenance", "errors") or collected.failed > 0)) or normalized.failed > 0
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
