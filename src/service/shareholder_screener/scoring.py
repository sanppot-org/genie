"""통과 종목 가중 백분위 점수 (spec §11.3)."""

from collections.abc import Mapping, Sequence
import math

import pandas as pd

from src.service.shareholder_screener.models import MetricSet, MetricStatus

LOWER_IS_BETTER: frozenset[str] = frozenset({"share_count_change_5y", "per_vs_5y_avg"})


def score(passed: Sequence[tuple[str, MetricSet]], weights: Mapping[str, float]) -> dict[str, float | None]:
    """지표별 백분위(OK 값만) × 가중치를, 종목별로 OK인 지표 가중치 합으로 재정규화해 0~100으로 돌려준다.

    OK 가중 지표가 하나도 없는 종목은 None.
    """
    pct: dict[str, pd.Series] = {}
    for key in weights:
        vals = {
            code: mv.value
            for code, ms in passed
            if (mv := ms.get(key)) is not None and mv.status is MetricStatus.OK and mv.value is not None and math.isfinite(mv.value)
        }
        pct[key] = pd.Series(vals, dtype=float).rank(pct=True, ascending=key not in LOWER_IS_BETTER)

    result: dict[str, float | None] = {}
    for code, _ in passed:
        num = den = 0.0
        for key, w in weights.items():
            if code in pct[key].index:
                num += w * float(pct[key][code])
                den += w
        result[code] = num / den * 100 if den > 0 else None
    return result
