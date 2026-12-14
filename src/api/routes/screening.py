"""KR 주식 스크리닝 API — 8개 지표 점수 합산 랭킹 (65점 만점)."""
# ruff: noqa: B008

from dataclasses import asdict
from datetime import datetime
import math
from typing import Literal

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.schemas import (
    FilterCondition,
    FilterScreeningRequest,
    FilterScreeningResponse,
    FilterScreeningRowResponse,
    GenieResponse,
    ScreeningResponse,
    ScreeningRowResponse,
    ScreeningScoreBreakdown,
    ShareholderScreeningResponse,
    ShareholderScreeningRow,
)
from src.container import ApplicationContainer
from src.service.rule_screener import Comparator, Condition, Predicate, RuleScreeningResult, RuleScreeningService
from src.service.screening_service import ScreeningFilters, ScreeningResult, ScreeningService
from src.service.shareholder_screener.cached import CachedShareholderScreener
from src.service.shareholder_screener.models import METRIC_KEYS, CompanyResult, MetricStatus, ScreenResult

router = APIRouter(tags=["screening"])

ScreeningSortBy = Literal[
    "total_score", "per", "pbr", "dividend_yield",
    "quarterly_dividend", "consecutive_years", "ticker",
    "regular_buyback", "annual_cancel_ratio", "treasury_holding",
]
ScreeningSortOrder = Literal["asc", "desc"]

_MAX_SCORE = 65


@router.get("/screening/kr-stock", response_model=GenieResponse[ScreeningResponse])
@inject
def get_kr_stock_screening(
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        sort_by: ScreeningSortBy = Query(default="total_score"),
        order: ScreeningSortOrder = Query(default="desc"),
        per_min: float | None = Query(default=None, ge=0),
        per_max: float | None = Query(default=None, ge=0),
        pbr_min: float | None = Query(default=None, ge=0),
        pbr_max: float | None = Query(default=None, ge=0),
        dividend_yield_min: float | None = Query(default=None, ge=0),
        quarterly_only: bool = Query(default=False),
        consecutive_years_min: int | None = Query(default=None, ge=0),
        q: str | None = Query(default=None, max_length=50),
        service: ScreeningService = Depends(Provide[ApplicationContainer.screening_service]),
) -> GenieResponse[ScreeningResponse]:
    """전체 KR_STOCK을 8개 지표 점수 합산해(65점 만점) sort_by/order 기준으로 정렬.

    기본은 total_score DESC, ticker ASC. NULL 값은 정렬 방향과 무관하게 항상 맨 뒤.
    `stock_fundamentals` 최신 일자를 사용한다. 데이터 없으면 빈 결과.
    필터(`per_min`/`per_max`/`pbr_min`/`pbr_max`/`dividend_yield_min`) 활성 시
    해당 컬럼 NULL 종목은 자동 제외. `q`는 ticker / name substring 검색(대소문자 무시).
    """
    filters = ScreeningFilters(
        per_min=per_min, per_max=per_max,
        pbr_min=pbr_min, pbr_max=pbr_max,
        dividend_yield_min=dividend_yield_min,
        quarterly_only=quarterly_only,
        consecutive_years_min=consecutive_years_min,
        q=q,
    )
    result = service.score_kr_stocks(
        limit=limit, offset=offset,
        sort_by=sort_by, order=order, filters=filters,
    )
    return GenieResponse(data=_to_response(result))


def _to_condition(c: FilterCondition) -> Condition:
    pred = Predicate(cmp=Comparator(c.predicate.cmp), value=c.predicate.value) if c.predicate else None
    return Condition(
        metric=c.metric,
        op=c.op,
        cmp=Comparator(c.cmp) if c.cmp is not None else None,
        value=c.value,
        window=c.window,
        min_count=c.min_count,
        predicate=pred,
    )


@router.post("/screening/filter", response_model=GenieResponse[FilterScreeningResponse])
@inject
def post_filter_screening(
        request: FilterScreeningRequest,
        service: RuleScreeningService = Depends(Provide[ApplicationContainer.rule_screening_service]),
) -> GenieResponse[FilterScreeningResponse]:
    """동적 조건(AND) 리스트로 KR_STOCK 필터링.

    조건/지표/연산 오류는 400, 스키마(타입/범위) 오류는 422.
    """
    try:
        result = service.screen(
            conditions=[_to_condition(c) for c in request.conditions],
            sort_by=request.sort_by,
            order=request.order,
            limit=request.limit,
            offset=request.offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return GenieResponse(data=_to_filter_response(result))


def _to_filter_response(result: RuleScreeningResult) -> FilterScreeningResponse:
    return FilterScreeningResponse(
        total=result.total,
        limit=result.limit,
        offset=result.offset,
        rows=[
            FilterScreeningRowResponse(
                ticker=r.ticker, name=r.name, total_score=r.total_score, metrics=r.metrics,
            )
            for r in result.rows
        ],
    )


def _to_response(result: ScreeningResult) -> ScreeningResponse:
    return ScreeningResponse(
        target_date=result.target_date,
        total=result.total,
        limit=result.limit,
        offset=result.offset,
        max_score=_MAX_SCORE,
        rows=[
            ScreeningRowResponse(
                ticker=r.ticker,
                name=r.name,
                per=r.per,
                pbr=r.pbr,
                roe=r.roe,
                dividend_yield=r.dividend_yield,
                quarterly_dividend=r.quarterly_dividend,
                consecutive_increase_years=r.consecutive_increase_years,
                regular_buyback=r.regular_buyback,
                annual_cancel_ratio=r.annual_cancel_ratio,
                treasury_ratio=r.treasury_ratio,
                scores=ScreeningScoreBreakdown(**asdict(r.scores)),
                total_score=r.total_score,
            )
            for r in result.rows
        ],
    )


_CLASSIFICATION_ORDER = {"통과": 0, "탈락": 1, "데이터 부족": 2}


@router.get("/screening/shareholder-return", response_model=GenieResponse[ShareholderScreeningResponse])
@inject
def get_shareholder_return_screening(
        screener: CachedShareholderScreener = Depends(Provide[ApplicationContainer.shareholder_screener]),
) -> GenieResponse[ShareholderScreeningResponse]:
    """주주환원 스크리너 결과(KST 일 단위 캐시). 통과(점수 내림차순) → 탈락 → 데이터 부족, 같은 그룹은 종목코드순."""
    result, computed_at = screener.get()
    return GenieResponse(data=_to_shareholder_response(result, computed_at))


def _to_shareholder_row(r: CompanyResult) -> ShareholderScreeningRow:
    metrics: dict[str, float | None] = {}
    for key in METRIC_KEYS:
        m = r.metrics.get(key)
        metrics[key] = m.value if m is not None and m.status == MetricStatus.OK and m.value is not None and math.isfinite(m.value) else None
    return ShareholderScreeningRow(
        code=r.company.code, name=r.company.name, sector=r.company.sector, classification=r.classification,
        score=r.score if r.score is not None and math.isfinite(r.score) else None,
        market_cap=r.market_cap if r.market_cap is not None and math.isfinite(r.market_cap) else None,
        reason=r.reason_text, is_financial=r.company.is_financial, metrics=metrics,
    )


def _to_shareholder_response(result: ScreenResult, computed_at: datetime) -> ShareholderScreeningResponse:
    rows = sorted(result.rows, key=lambda r: (_CLASSIFICATION_ORDER[r.classification], -(r.score or 0.0), r.company.code))
    counts = {name: sum(1 for r in rows if r.classification == name) for name in _CLASSIFICATION_ORDER}
    return ShareholderScreeningResponse(
        as_of_year=result.as_of_year, years=result.years, computed_at=computed_at, snapshot_date=result.snapshot_date,
        counts=counts, rows=[_to_shareholder_row(r) for r in rows],
    )
