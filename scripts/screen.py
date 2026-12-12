"""주주환원 우량주 스크리너 실행 스크립트 (읽기 전용 — DB 쓰기 없음).

사용:
    uv run python scripts/screen.py --market kr --years 10 --config <path> [--tickers 005930,000660] [--as-of-year 2025] [--output results.xlsx] [--charts]

DART 수집(`scripts/collect_dart_financials.py`)으로 적재된 stock_annual_financials를 읽어 판정한다.
시가총액은 pykrx(KRX 로그인 필요)로 조회하며, 실패하면 '시세 없음' 플래그로 계속 진행한다.
전 종목 시세가 비면 시장 지표가 모두 결측이므로 stderr로 경고한다(조용히 비우지 않음, spec §16).
`--tickers`를 주면 해당 종목의 연도별 원자료를 콘솔에도 출력한다 (사업보고서 대조용).
"""

import argparse
from datetime import date
import logging
from pathlib import Path
import sys

from src.container import ApplicationContainer
from src.service.dart_financial_collector import default_as_of_year
from src.service.shareholder_screener.config import load_config
from src.service.shareholder_screener.provider import KrDataProvider
from src.service.shareholder_screener.report import format_raw_table, raw_table, summary_lines, write_charts, write_excel
from src.service.shareholder_screener.service import ShareholderScreenerService

US_NOT_IMPLEMENTED = "미국 시장은 아직 구현되지 않았습니다 (DataProvider 자리만 존재)"
SNAPSHOT_MISSING_WARNING = "경고: 시세 데이터를 가져오지 못했습니다 — PER·PBR·주주환원수익률 등 시장 지표가 결측입니다"


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 합니다")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description="주주환원 우량주 스크리닝 → results.xlsx")
    parser.add_argument("--market", choices=["kr", "us"], default="kr")
    parser.add_argument("--years", type=_positive_int, default=10)
    parser.add_argument("--config", type=Path, default=None, help="설정 YAML (기본: 내장 기본 설정)")
    parser.add_argument("--tickers", default=None, help="쉼표로 구분한 종목코드 (미지정 시 전체 대상)")
    parser.add_argument("--as-of-year", type=int, default=None, help="기준 사업연도 (기본: 공시 마감 기준 최신 연도)")
    parser.add_argument("--output", type=Path, default=Path("results.xlsx"))
    parser.add_argument("--charts", action="store_true", help="통과 종목 추이 차트를 <output 폴더>/charts/ 에 저장")
    args = parser.parse_args()

    if args.market == "us":
        raise SystemExit(US_NOT_IMPLEMENTED)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    as_of_year = args.as_of_year if args.as_of_year is not None else default_as_of_year(date.today())
    universe = [t.strip() for t in args.tickers.split(",") if t.strip()] if args.tickers else None

    container = ApplicationContainer()
    provider = KrDataProvider(container.database(), container.pykrx_ticker_client(), cfg)
    result = ShareholderScreenerService(provider, cfg).screen(universe, as_of_year, args.years)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_excel(result, args.output, raw_codes=set(universe) if universe else None)
    if args.charts:
        write_charts(result, args.output.parent / "charts")

    for line in summary_lines(result):
        print(line)
    print(args.output)
    if result.rows and all(r.market_cap is None for r in result.rows):
        print(SNAPSHOT_MISSING_WARNING, file=sys.stderr)
    if universe:
        missing = sorted(set(universe) - {r.company.code for r in result.rows})
        if missing:
            print(f"경고: 결과에 없는 종목: {', '.join(missing)}", file=sys.stderr)
        for row in result.rows:
            print(f"\n== {row.company.code} {row.company.name} ==")
            print(format_raw_table(raw_table(row)))


if __name__ == "__main__":
    main()
