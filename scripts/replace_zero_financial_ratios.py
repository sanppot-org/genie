"""KIS가 자료 없음을 0으로 준 재무비율 행(ROE·부채비율·EPS·BPS 모두 0)을 DART 값으로 교체.

사용:
    uv run python scripts/replace_zero_financial_ratios.py                                    # dry-run: 바뀔 건수·표본만 출력
    uv run python scripts/replace_zero_financial_ratios.py --apply --backup zero_ratios.jsonl  # 바꾸기 전 값을 파일로 남기고 교체
    uv run python scripts/replace_zero_financial_ratios.py --restore zero_ratios.jsonl         # dry-run: 되돌릴 건수만 출력
    uv run python scripts/replace_zero_financial_ratios.py --restore zero_ratios.jsonl --apply # 되돌리기

DART로 실제 값이 계산되는 행만 바꾸고 나머지는 그대로 둔다. DART를 호출하지 않는다.
DB 대상은 ENV_PROFILE로 결정된다 — prod 주의.
"""

import argparse
from datetime import datetime
from pathlib import Path

from src.constants import KST
from src.container import ApplicationContainer
from src.providers.dart_financial_client import DART_MIN_YEAR
from src.service.zero_financial_ratio_repair import ZeroFinancialRatioRepair

_SAMPLE = 10


def main() -> None:
    parser = argparse.ArgumentParser(description="Replace all-zero KIS financial ratio rows with DART values.")
    parser.add_argument("--apply", action="store_true", help="실제로 저장 (없으면 dry-run)")
    parser.add_argument("--backup", type=Path, default=None, help="바꾸기 전 값을 남길 새 파일 (--apply 교체에 필수)")
    parser.add_argument("--restore", type=Path, default=None, help="이 백업 파일로 되돌린다")
    args = parser.parse_args()
    if args.apply and args.restore is None and args.backup is None:
        parser.error("--apply에는 --backup <파일>이 필요합니다")

    database = ApplicationContainer().database()
    repair = ZeroFinancialRatioRepair(database)
    mode = "적용" if args.apply else "dry-run"
    print(f"[{mode}] 대상 DB: {database.engine.url.render_as_string(hide_password=True)}")

    if args.restore is not None:
        restored, total = repair.restore(args.restore, dry_run=not args.apply)
        print(f"[{mode}] 되돌림 {restored}/{total}행 (나머지는 교체 뒤 값이 달라져 건드리지 않음)")
        return

    plan = repair.plan(list(range(DART_MIN_YEAR, datetime.now(KST).year + 1)))
    print(f"[{mode}] 모두 0인 행 {plan.zero_rows}건 중 교체 {len(plan.changes)}건, 그대로 {plan.zero_rows - len(plan.changes)}건")
    for change in plan.changes[:_SAMPLE]:
        print(f"  {change.ticker} {change.stac_yymm}: {change.after}")
    if args.apply:
        print(f"[적용] {repair.apply(plan.changes, args.backup)}행 교체, 백업: {args.backup}")


if __name__ == "__main__":
    main()
