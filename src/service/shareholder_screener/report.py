"""스크리닝 결과 출력 — results.xlsx 4시트, 콘솔 요약, 종목별 추이 차트 (spec §12)."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd

from src.service.shareholder_screener.criteria import CRITERIA_LABELS
from src.service.shareholder_screener.models import CRITERIA_ORDER, METRIC_KEYS, CompanyResult, MetricStatus, ScreenResult

SHEETS = ("통과", "전체", "데이터 부족·플래그", "연도별 원자료")

# 통과 시트 지표 열 이름 (spec §10 지표명). 미국 전용 sbc_to_buyback은 열을 만들지 않는다
METRIC_HEADERS: dict[str, str] = {
    "dps_decline_count": "DPS 감소 횟수",
    "dps_cagr": "DPS CAGR",
    "net_income_cagr": "지배주주순이익 CAGR",
    "eps_cagr": "EPS CAGR",
    "eps_decline_count": "EPS 감소 횟수",
    "share_count_change_5y": "주식수 변화율(5년)",
    "float_share_change_5y": "유통주식수 변화율(5년)",
    "roe_avg_5y": "ROE 평균(5년)",
    "payout_ratio": "배당성향",
    "payout_ratio_5y": "배당성향(5년)",
    "fcf": "FCF",
    "return_to_fcf_5y": "환원/FCF(5년)",
    "net_debt_change_5y": "순차입금 변화(5년)",
    "net_debt_change_to_equity": "순차입금 변화/자본",
    "shareholder_return_ratio": "주주환원율",
    "shareholder_return_ratio_5y": "주주환원율(5년)",
    "shareholder_yield": "주주환원수익률",
    "per": "PER",
    "pbr": "PBR",
    "per_5y_avg": "PER 5년 평균",
    "per_vs_5y_avg": "PER/5년평균",
}

_PASS_METRIC_KEYS = tuple(k for k in METRIC_KEYS if k != "sbc_to_buyback")
_PASS_COLUMNS = ["종목코드", "종목명", "업종", "시가총액", *(METRIC_HEADERS[k] for k in _PASS_METRIC_KEYS), "종합점수"]
_ALL_COLUMNS = ["종목코드", "종목명", "업종", "분류", *(CRITERIA_LABELS[k] for k in CRITERIA_ORDER), "탈락 사유"]
_FLAG_COLUMNS = ["종목코드", "종목명", "분류", "부족 항목", "플래그"]
_RAW_COLUMNS = [
    "연도", "결산일", "연결/별도", "지배주주순이익", "EPS(원값)", "EPS(보정)", "DPS(원값)", "DPS(보정)", "발행주식수(원값)", "발행주식수(보정)", "자기주식수",
    "영업CF", "CAPEX", "FCF", "자사주 매입", "자사주 처분", "배당총액", "순차입금", "보정계수 g", "매칭 계정", "접수번호", "플래그",
]


def _metric_value(row: CompanyResult, key: str) -> float | None:
    mv = row.metrics.get(key)
    return mv.value if mv is not None and mv.status is MetricStatus.OK else None


def _passed_table(rows: list[CompanyResult]) -> pd.DataFrame:
    passed = sorted((r for r in rows if r.classification == "통과"), key=lambda r: (r.score is None, -(r.score or 0.0), r.company.code))
    data = [
        [r.company.code, r.company.name, r.company.sector, r.market_cap, *(_metric_value(r, k) for k in _PASS_METRIC_KEYS), r.score] for r in passed
    ]
    return pd.DataFrame(data, columns=_PASS_COLUMNS)


def _all_table(rows: list[CompanyResult]) -> pd.DataFrame:
    data = [
        [r.company.code, r.company.name, r.company.sector, r.classification, *(r.outcomes[k].status if k in r.outcomes else None for k in CRITERIA_ORDER), r.reason_text]
        for r in rows
    ]
    return pd.DataFrame(data, columns=_ALL_COLUMNS)


def _flag_table(rows: list[CompanyResult]) -> pd.DataFrame:
    data = [
        [r.company.code, r.company.name, r.classification, r.reason_text if r.classification == "데이터 부족" else "", "; ".join(r.flags)]
        for r in rows
        if r.classification == "데이터 부족" or r.flags
    ]
    return pd.DataFrame(data, columns=_FLAG_COLUMNS)


def raw_table(row: CompanyResult) -> pd.DataFrame:
    """연도별 원값·보정값·매칭 계정·플래그 (종목코드 제외). 연도 오름차순."""
    out: list[list[Any]] = []
    for rec in sorted(row.company.records, key=lambda r: r.fiscal_year):
        adj = row.adjusted.get(rec.fiscal_year)
        fcf = None if rec.operating_cf is None or rec.capex is None else rec.operating_cf - rec.capex
        accounts = "; ".join(f"{k}={v}" for k, v in sorted(rec.source_accounts.items()) if k != "rcept_no")
        out.append(
            [
                rec.fiscal_year, None if rec.stlm_dt is None else rec.stlm_dt.isoformat(), rec.fs_div, rec.controlling_net_income,
                rec.eps, None if adj is None else adj.eps, rec.dps, None if adj is None else adj.dps,
                rec.issued_shares, None if adj is None else adj.issued_shares, rec.treasury_shares,
                rec.operating_cf, rec.capex, fcf, rec.buyback_amount, rec.treasury_disposal_amount, rec.total_cash_dividends, rec.net_debt,
                None if adj is None else adj.g, accounts, rec.source_accounts.get("rcept_no"), "; ".join(rec.flags),
            ]
        )
    return pd.DataFrame(out, columns=_RAW_COLUMNS)


_DECIMAL_COLUMNS = {"EPS(원값)": "{:,.2f}", "EPS(보정)": "{:,.2f}", "DPS(원값)": "{:,.2f}", "DPS(보정)": "{:,.2f}", "보정계수 g": "{:.6g}"}
_PLAIN_COLUMNS = {"연도", "결산일", "연결/별도", "매칭 계정", "접수번호", "플래그"}


def format_raw_table(table: pd.DataFrame) -> str:
    """콘솔 대조용 문자열 — 금액·주식수는 쉼표 원값(과학표기 없음), 결측은 '-'."""

    def fmt(template: str, v: object) -> str:
        return "-" if v is None or pd.isna(v) else template.format(v)  # type: ignore[call-overload]

    text = table.copy().astype(object)
    for c in table.columns:
        if c not in _PLAIN_COLUMNS:
            text[c] = [fmt(_DECIMAL_COLUMNS.get(c, "{:,.0f}"), v) for v in table[c]]
    return text.to_string(index=False)


def _raw_sheet(rows: list[CompanyResult], raw_codes: set[str] | None) -> pd.DataFrame:
    targets = [r for r in rows if (r.company.code in raw_codes if raw_codes is not None else r.classification == "통과")]
    frames = [raw_table(r).assign(종목코드=r.company.code) for r in targets]
    columns = ["종목코드", *_RAW_COLUMNS]
    if not frames:
        return pd.DataFrame(columns=columns)
    return pd.concat(frames, ignore_index=True)[columns]


def write_excel(result: ScreenResult, path: Path, raw_codes: set[str] | None = None) -> None:
    rows = sorted(result.rows, key=lambda r: r.company.code)
    tables = (_passed_table(rows), _all_table(rows), _flag_table(rows), _raw_sheet(rows, raw_codes))
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, table in zip(SHEETS, tables, strict=True):
            table.to_excel(writer, sheet_name=name, index=False)


def summary_lines(result: ScreenResult) -> list[str]:
    rows = result.rows
    count: Callable[[str], int] = lambda c: sum(1 for r in rows if r.classification == c)  # noqa: E731
    lines = [f"전체 종목: {len(rows)}", f"통과: {count('통과')} / 탈락: {count('탈락')} / 데이터 부족: {count('데이터 부족')}"]
    for key in CRITERIA_ORDER:
        failed = sum(1 for r in rows if key in r.outcomes and r.outcomes[key].status == "탈락")
        lines.append(f"{CRITERIA_LABELS[key]} 기준 탈락: {failed}")
    lines.append(f"최종 통과: {count('통과')}")
    return lines


def write_charts(result: ScreenResult, out_dir: Path) -> list[Path]:
    """통과 종목별 EPS·DPS·발행주식수(보정값) 추이 PNG."""
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415

    out_dir.mkdir(parents=True, exist_ok=True)
    series: tuple[tuple[str, Callable[[Any], float | None]], ...] = (
        ("EPS (adjusted)", lambda a: a.eps),
        ("DPS (adjusted)", lambda a: a.dps),
        ("Issued shares (adjusted)", lambda a: a.issued_shares),
    )
    paths: list[Path] = []
    for row in sorted(result.rows, key=lambda r: r.company.code):
        if row.classification != "통과":
            continue
        years = sorted(row.adjusted)
        fig, axes = plt.subplots(3, 1, figsize=(8, 8), sharex=True)
        try:
            for ax, (title, getter) in zip(axes, series, strict=True):
                ax.plot(years, [float("nan") if (v := getter(row.adjusted[y])) is None else v for y in years], marker="o")
                ax.set_title(title)
                ax.grid(alpha=0.3)
            fig.suptitle(row.company.code)
            fig.tight_layout()
            path = out_dir / f"{row.company.code}.png"
            fig.savefig(path)
            paths.append(path)
        finally:
            plt.close(fig)
    return paths
