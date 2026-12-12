"""주주환원 지표 계산 (spec §9.2, §9.3, §10).

비율은 소수(0.10 = 10%)로 반올림 없이 둔다. 결측은 MISSING(데이터 부족), 적자·0·자본잠식 등 값은 있으나
식이 성립하지 않으면 UNCOMPUTABLE(note = 짧은 한국어 사유)로 구분한다.
"""

from collections.abc import Callable, Mapping
import re
from statistics import fmean

from src.providers.dart_financial_client import DART_MIN_YEAR
from src.service.shareholder_screener.config import ScreenerConfig
from src.service.shareholder_screener.models import (
    METRIC_KEYS,
    AdjustedYear,
    CompanyData,
    MarketSnapshot,
    MetricSet,
    MetricStatus,
    MetricValue,
)

__all__ = ["METRIC_KEYS", "cagr", "compute_metrics", "count_declines", "resolve_latest_year"]

_SHORT_WINDOW = 5  # 5년 지표: 끝점 Y−5·Y, 합계·평균 Y−4..Y
_DECLINE_TOLERANCE = 0.005  # 분할 보정값(원값 × g)은 수정주가 반올림 노이즈가 섞여 0.5% 미만 하락은 감소로 세지 않는다
_FLAG_YEAR = re.compile(r"\((\d{4})\)$")

_Getter = Callable[[AdjustedYear], float | None]


def _ok(value: float) -> MetricValue:
    return MetricValue(value, MetricStatus.OK)


def _missing(note: str | None = None) -> MetricValue:
    return MetricValue(None, MetricStatus.MISSING, note)


def _uncomputable(note: str) -> MetricValue:
    return MetricValue(None, MetricStatus.UNCOMPUTABLE, note)


def _nonpositive_note(*values: float) -> str:
    return "적자" if any(v < 0 for v in values) else "0"


def _add(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a + b


def _sub(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def _ratio(num: float | None, den: float | None, note: str | None = None) -> MetricValue:
    """num / den. 분모 ≤ 0이면 계산 불가(note 미지정 시 '적자'/'0')."""
    if num is None or den is None:
        return _missing()
    if den <= 0:
        return _uncomputable(note or _nonpositive_note(den))
    return _ok(num / den)


def _change(start: float | None, end: float | None) -> MetricValue:
    """end / start − 1."""
    return _ratio(_sub(end, start), start, "분모 ≤ 0")


def _sum_ratio(pairs: list[tuple[float | None, float | None]], max_missing: int, note: str) -> MetricValue:
    """Σnum / Σden. 한쪽이라도 결측인 연도는 분자·분모에서 함께 빼고, 그런 연도가 max_missing 초과면 데이터 부족."""
    valid = [(n, d) for n, d in pairs if n is not None and d is not None]
    if not valid or len(pairs) - len(valid) > max_missing:
        return _missing()
    den = sum(d for _, d in valid)
    if den <= 0:
        return _uncomputable(note)
    return _ok(sum(n for n, _ in valid) / den)


def _quotient(a: MetricValue, b: MetricValue) -> MetricValue:
    """두 지표의 비. 결측이 계산 불가보다 우선한다."""
    for status in (MetricStatus.MISSING, MetricStatus.UNCOMPUTABLE):
        for mv in (a, b):
            if mv.status is status:
                return MetricValue(None, status, mv.note)
    assert a.value is not None and b.value is not None
    return _ok(a.value / b.value)


def resolve_latest_year(adjusted: Mapping[int, AdjustedYear], as_of_year: int) -> tuple[int | None, list[str]]:
    """as_of_year 이하에서 재무제표가 있는(fs_div not None) 마지막 연도. 배당·주식수만 있는 행은 건너뛴다.
    as_of_year와 다르면(없으면 None) 플래그 `최신연도 결측(as_of_year)`."""
    latest = max((y for y, a in adjusted.items() if y <= as_of_year and a.record.fs_div is not None), default=None)
    return latest, [] if latest == as_of_year else [f"최신연도 결측({as_of_year})"]


def cagr(start: float | None, end: float | None, periods: int) -> MetricValue:
    if start is None or end is None:
        return _missing()
    if start <= 0 or end <= 0:
        return _uncomputable(_nonpositive_note(start, end))
    return _ok((end / start) ** (1 / periods) - 1)


def count_declines(series: Mapping[int, float | None], start: int, end: int, max_missing: int) -> MetricValue:
    """start+1..end에서 전년보다 |전년| × 0.5% 넘게 작은 해의 수. 결측 연도 양옆은 비교하지 않는다.
    끝점(start·end) 결측, 내부(start, end) 결측 연도 > max_missing, 유효 비교 0개면 데이터 부족(spec §9.2·§9.3)."""
    if series.get(start) is None or series.get(end) is None:
        return _missing()
    if sum(1 for t in range(start + 1, end) if series.get(t) is None) > max_missing:
        return _missing()
    compared = declines = 0
    for t in range(start + 1, end + 1):
        cur, prev = series.get(t), series.get(t - 1)
        if cur is None or prev is None:
            continue
        compared += 1
        if cur < prev - abs(prev) * _DECLINE_TOLERANCE:  # prev ≥ 0이면 prev × (1 − tol)
            declines += 1
    return _ok(declines) if compared else _missing()


def _fiscal_month_changes(adjusted: Mapping[int, AdjustedYear], first: int, last: int) -> list[int]:
    """first..last 중 결산월이 직전 결산일 보유 연도(창 밖 포함)와 다른 연도 — 기간이 12개월이 아닐 수 있다."""
    changed: list[int] = []
    prev_month: int | None = None
    for t in sorted(y for y in adjusted if y <= last):
        stlm_dt = adjusted[t].record.stlm_dt
        if stlm_dt is None:
            continue
        if prev_month is not None and stlm_dt.month != prev_month and t >= first:
            changed.append(t)
        prev_month = stlm_dt.month
    return changed


def _fs_div_switches(adjusted: Mapping[int, AdjustedYear], first: int, last: int) -> list[int]:
    """first..last 안에서 fs_div가 직전 값 보유 연도와 다른 연도(spec §8 `연결/별도 전환`)."""
    switches: list[int] = []
    prev: str | None = None
    for t in range(first, last + 1):
        fs_div = adjusted[t].record.fs_div if t in adjusted else None
        if fs_div is None:
            continue
        if prev is not None and fs_div != prev:
            switches.append(t)
        prev = fs_div
    return switches


def _ordered_flags(flags: list[str]) -> list[str]:
    """중복 제거 후 연도 있는 플래그를 연도순(같은 연도는 발생 순)으로 앞에, 연도 없는 플래그는 발생 순으로 뒤에."""

    def key(flag: str) -> tuple[bool, int]:
        match = _FLAG_YEAR.search(flag)
        return (match is None, int(match.group(1)) if match else 0)

    return sorted(dict.fromkeys(flags), key=key)


def compute_metrics(
    company: CompanyData,
    adjusted: Mapping[int, AdjustedYear],
    snapshot: MarketSnapshot | None,
    as_of_year: int,
    years: int,
    cfg: ScreenerConfig,
) -> tuple[int | None, MetricSet, list[str]]:
    """회사 하나의 METRIC_KEYS 전 지표. 반환 플래그는 지표 계산이 만든 것만(기록·보정 플래그는 호출 측이 합친다)."""
    y, flags = resolve_latest_year(adjusted, as_of_year)
    if y is None:
        return None, {k: _missing() for k in METRIC_KEYS}, flags

    def at(t: int, get: _Getter) -> float | None:
        return get(adjusted[t]) if t in adjusted else None

    def window(first: int, get: _Getter) -> list[float | None]:
        return [at(t, get) for t in range(first, y + 1)]

    def dividends(a: AdjustedYear) -> float | None:
        return a.record.total_cash_dividends

    def net_income(a: AdjustedYear) -> float | None:
        return a.record.controlling_net_income

    def equity(a: AdjustedYear) -> float | None:
        return a.record.controlling_equity

    def net_buyback(a: AdjustedYear) -> float | None:  # 순자사주매입 = 매입 − 처분
        return _sub(a.record.buyback_amount, a.record.treasury_disposal_amount)

    def shareholder_return(a: AdjustedYear) -> float | None:  # 배당총액 + 순자사주매입
        return _add(dividends(a), net_buyback(a))

    def fcf(a: AdjustedYear) -> float | None:
        return _sub(a.record.operating_cf, a.record.capex)

    def float_shares(a: AdjustedYear) -> float | None:
        return _sub(a.issued_shares, a.treasury_shares)

    max_missing = cfg.max_missing_years
    m: MetricSet = {}

    # 1~3. N년 지표 (Y−N..Y). 결산월 변경 연도는 CAGR 끝점·감소 비교에서 결측 취급
    start = y - years
    if start < DART_MIN_YEAR:  # 최신연도 폴백 등으로 창이 DART 제공 범위를 벗어나면 N년 지표가 데이터 부족이 되는 원인을 드러낸다
        flags.append(f"창 시작 {start} < {DART_MIN_YEAR} (DART 제공 범위 밖)")
    month_changes = _fiscal_month_changes(adjusted, start, y)
    flags += [f"결산월 변경({t})" for t in month_changes]
    flags += [f"연결/별도 전환({t})" for t in _fs_div_switches(adjusted, start, y)]

    def series(get: _Getter) -> dict[int, float | None]:
        return {t: None if t in month_changes else at(t, get) for t in range(start, y + 1)}

    for prefix, get in (("dps", lambda a: a.dps), ("eps", lambda a: a.eps), ("net_income", net_income)):
        s = series(get)
        m[f"{prefix}_cagr"] = cagr(s[start], s[y], years)
        if prefix != "net_income":
            m[f"{prefix}_decline_count"] = count_declines(s, start, y, max_missing)
    for key in ("dps_cagr", "net_income_cagr", "eps_cagr"):
        if m[key].status is MetricStatus.UNCOMPUTABLE:
            flags.append(f"CAGR 계산 불가({m[key].note})")
    eps_cagr, ni_cagr = m["eps_cagr"], m["net_income_cagr"]
    if eps_cagr.value is not None and ni_cagr.value is not None and eps_cagr.value - ni_cagr.value > cfg.eps_vs_income_gap_flag:
        flags.append("자사주 효과 위주 성장")

    # 4. 주식수 변화율 (Y−5 → Y, 보정 주식수)
    base = y - _SHORT_WINDOW
    m["share_count_change_5y"] = _change(at(base, lambda a: a.issued_shares), at(y, lambda a: a.issued_shares))
    m["float_share_change_5y"] = _change(at(base, float_shares), at(y, float_shares))

    # 5. ROE 5년 평균: Y−4..Y 각 연도 NI_t / ((지분_t + 지분_{t−1}) / 2).
    # 끝점(지분 Y−5·Y, 순이익 Y) 결측은 데이터 부족. 내부 Y−4..Y−1 결측은 '연도' 수로 max_missing까지 건너뜀(지분 1년 결측 → 2개 해)
    roe_endpoint_missing = at(base, equity) is None or at(y, equity) is None or at(y, net_income) is None
    roe_interior_missing = sum(1 for t in range(base + 1, y) if at(t, equity) is None or at(t, net_income) is None)
    roe_pairs = [(at(t, net_income), _add(at(t, equity), at(t - 1, equity))) for t in range(base + 1, y + 1)]
    roe_valid = [(ni, eq_sum / 2) for ni, eq_sum in roe_pairs if ni is not None and eq_sum is not None]
    if roe_endpoint_missing or roe_interior_missing > max_missing or not roe_valid:
        m["roe_avg_5y"] = _missing()
    elif any(avg_eq <= 0 for _, avg_eq in roe_valid):
        m["roe_avg_5y"] = _uncomputable("자본잠식")
    else:
        m["roe_avg_5y"] = _ok(fmean(ni / avg_eq for ni, avg_eq in roe_valid))

    # 6. 배당성향 (최근, 5년 합계 비율)
    m["payout_ratio"] = _ratio(at(y, dividends), at(y, net_income))
    m["payout_ratio_5y"] = _sum_ratio(list(zip(window(base + 1, dividends), window(base + 1, net_income), strict=True)), max_missing, "순이익 합 ≤ 0")

    # 7~8. FCF, 환원/FCF (Σ(배당총액 + 자사주 매입액) / ΣFCF)
    fcf_y = at(y, fcf)
    m["fcf"] = _missing() if fcf_y is None else _ok(fcf_y)
    gross_return = window(base + 1, lambda a: _add(dividends(a), a.record.buyback_amount))
    m["return_to_fcf_5y"] = _sum_ratio(list(zip(gross_return, window(base + 1, fcf), strict=True)), max_missing, "FCF 합 ≤ 0")

    # 9. 순차입금 변화 (표시 전용). 리스부채는 수집하지 않으므로 include_lease면 계산하지 않는다
    if cfg.net_debt.include_lease:
        m["net_debt_change_5y"] = m["net_debt_change_to_equity"] = _missing("리스부채 미수집")
    else:
        nd_change = _sub(at(y, lambda a: a.record.net_debt), at(base, lambda a: a.record.net_debt))
        m["net_debt_change_5y"] = _missing() if nd_change is None else _ok(nd_change)
        m["net_debt_change_to_equity"] = _ratio(nd_change, at(y, equity), "자본잠식")

    # 10. 주주환원율 (최근, 5년 합계 비율)
    m["shareholder_return_ratio"] = _ratio(at(y, shareholder_return), at(y, net_income))
    m["shareholder_return_ratio_5y"] = _sum_ratio(
        list(zip(window(base + 1, shareholder_return), window(base + 1, net_income), strict=True)), max_missing, "순이익 합 ≤ 0"
    )

    # 11~12. 시장 지표. PER = 현재 종가 / (원 EPS_Y × g_Y), 과거 PER_t = 결산일 원종가 / 원 EPS_t (EPS > 0인 해만)
    past_pers: list[float] = []
    has_past = False
    for t in range(base + 1, y + 1):
        rec = adjusted[t].record if t in adjusted else None
        if rec is None or rec.fy_close is None or rec.eps is None or rec.fy_close <= 0:
            continue
        has_past = True
        if rec.eps > 0:
            past_pers.append(rec.fy_close / rec.eps)
    m["per_5y_avg"] = _ok(fmean(past_pers)) if past_pers else _missing("적자" if has_past else None)

    latest = adjusted[y]
    if snapshot is None:
        m["shareholder_yield"] = m["per"] = m["pbr"] = _missing()
    else:
        m["shareholder_yield"] = _ratio(shareholder_return(latest), snapshot.market_cap)
        m["per"] = _ratio(snapshot.close, None if latest.record.eps is None else latest.record.eps * latest.g)
        m["pbr"] = _ratio(snapshot.market_cap, equity(latest), "자본잠식")
    m["per_vs_5y_avg"] = _quotient(m["per"], m["per_5y_avg"])

    # 13. (미국) 주식보상비용 ÷ 자사주 매입액
    m["sbc_to_buyback"] = _missing("미국 전용")

    return y, {k: m[k] for k in METRIC_KEYS}, _ordered_flags(flags)
