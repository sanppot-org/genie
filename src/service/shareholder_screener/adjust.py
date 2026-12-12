"""액면분할·병합·무상증자 보정 (spec §9.1)."""

from src.service.shareholder_screener.models import AdjustedYear, CompanyData

_NOISE = 0.01
_UNCERTAIN = 0.1
_SNAP_TOLERANCE = 0.01


def _snap_ratio(r: float) -> float:
    """수정주가 노이즈로 어긋난 분할·병합 비율을 1/n 또는 n으로 맞춘다(허용오차 1%)."""
    if r <= 0:
        return r
    if r < 1:
        n = round(1 / r)
        return 1 / n if n >= 2 and abs(r * n - 1) <= _SNAP_TOLERANCE else r
    n = round(r)
    return float(n) if n >= 2 and abs(r / n - 1) <= _SNAP_TOLERANCE else r


def adjust(company: CompanyData, band: tuple[float, float], share_tolerance: float = 0.10) -> tuple[dict[int, AdjustedYear], list[str]]:
    """연도별 보정 계수 g를 구해 EPS·DPS(× g)와 주식수(÷ g)를 보정한다. 플래그는 연도 오름차순."""
    records = sorted(company.records, key=lambda r: r.fiscal_year)
    g_next = 1.0
    f_next = 1.0  # 비교 기준 계수 (오늘 = 1.0)
    shares_next: float | None = None  # 기준 지점 주식수 (오늘이면 None)
    gs: dict[int, float] = {}
    flags: list[str] = []

    for rec in reversed(records):
        y = rec.fiscal_year
        f = company.price_factors.get(y)
        if f is None:
            gs[y] = g_next
            flags.append(f"분할 보정 불가({y})")
            continue

        r = f / f_next
        big = r < band[0] or r > band[1]
        small = not big and abs(r - 1) > _NOISE
        shares_i = rec.issued_shares
        s = shares_next / shares_i if shares_next is not None and shares_i else None
        match = s is not None and abs(s * r - 1) <= share_tolerance

        apply = False
        if big:
            apply = True
            if s is not None and not match:
                flags.append(f"분할 비율 불일치({y})")
        elif small:
            if match:
                apply = True
            elif s is not None and (r < 1 - _UNCERTAIN or r > 1 + _UNCERTAIN):
                flags.append(f"보정 판정 불확실({y})")

        g = g_next * (_snap_ratio(r) if apply else 1.0)
        gs[y] = g
        g_next, f_next, shares_next = g, f, shares_i

    adjusted = {
        rec.fiscal_year: AdjustedYear(
            record=rec,
            g=gs[rec.fiscal_year],
            eps=None if rec.eps is None else rec.eps * gs[rec.fiscal_year],
            dps=None if rec.dps is None else rec.dps * gs[rec.fiscal_year],
            issued_shares=None if rec.issued_shares is None else rec.issued_shares / gs[rec.fiscal_year],
            treasury_shares=None if rec.treasury_shares is None else rec.treasury_shares / gs[rec.fiscal_year],
        )
        for rec in records
    }
    return adjusted, flags[::-1]
