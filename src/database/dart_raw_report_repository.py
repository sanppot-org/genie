"""DartRawReport Repository (복합 PK·id 없음 → BaseRepository 미사용)."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from src.database.models import DartRawReport
from src.providers.dart_financial_client import ENDPOINT_FINANCIALS, REPRT_ANNUAL

_PK_COLUMNS = ["corp_code", "endpoint", "bsns_year", "reprt_code", "fs_div"]
_UPDATE_COLUMNS = ("stock_code", "status", "payload", "fetched_at")


class DartRawReportRepository:
    """DART 원본 응답 캐시 리포지토리."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def find_keys(self, corp_code: str) -> dict[tuple[str, int, str, str], tuple[str, datetime]]:
        """corp_code의 캐시 키 (endpoint, bsns_year, reprt_code, fs_div) → (status, fetched_at)."""
        rows = self.session.execute(
            select(
                DartRawReport.endpoint, DartRawReport.bsns_year, DartRawReport.reprt_code, DartRawReport.fs_div,
                DartRawReport.status, DartRawReport.fetched_at,
            ).where(DartRawReport.corp_code == corp_code)
        ).all()
        return {(r.endpoint, r.bsns_year, r.reprt_code, r.fs_div): (r.status, r.fetched_at) for r in rows}

    def find_financials(self, corp_code: str, years: list[int] | None = None) -> list[DartRawReport]:
        """corp_code의 재무제표(fnlttSinglAcntAll) 원본 — 전 보고서 코드. years 지정 시 해당 사업연도만."""
        stmt = select(DartRawReport).where(DartRawReport.corp_code == corp_code, DartRawReport.endpoint == ENDPOINT_FINANCIALS)
        if years is not None:
            stmt = stmt.where(DartRawReport.bsns_year.in_(years))
        return list(self.session.scalars(stmt.order_by(DartRawReport.bsns_year, DartRawReport.reprt_code, DartRawReport.fs_div)))

    def find_by_corp(self, corp_code: str) -> list[DartRawReport]:
        """corp_code의 원본 응답 전체 (endpoint, bsns_year, fs_div 정렬)."""
        return list(
            self.session.scalars(
                select(DartRawReport)
                .where(DartRawReport.corp_code == corp_code)
                .order_by(DartRawReport.endpoint, DartRawReport.bsns_year, DartRawReport.fs_div)
            )
        )

    def find_corp_stock_pairs(self) -> list[tuple[str, str]]:
        """원본이 있는 (corp_code, stock_code) 쌍 전체 (정규화 대상 회사 목록)."""
        rows = self.session.execute(
            select(DartRawReport.corp_code, DartRawReport.stock_code).distinct().order_by(DartRawReport.corp_code, DartRawReport.stock_code)
        ).all()
        return [(r.corp_code, r.stock_code) for r in rows]

    def find_annual_statement_keys(self, years: list[int]) -> dict[tuple[str, int], tuple[str, str]]:
        """정상(000) 사업보고서 재무제표의 (stock_code, bsns_year) → (corp_code, fs_div). 연결(CFS) 우선. payload는 읽지 않는다."""
        rows = self.session.execute(
            select(DartRawReport.stock_code, DartRawReport.bsns_year, DartRawReport.corp_code, DartRawReport.fs_div)
            .where(
                DartRawReport.endpoint == ENDPOINT_FINANCIALS, DartRawReport.reprt_code == REPRT_ANNUAL,
                DartRawReport.status == "000", DartRawReport.bsns_year.in_(years),
            )
            .order_by(DartRawReport.fs_div.desc())  # OFS → CFS 순으로 덮어써 CFS가 남는다
        ).all()
        return {(r.stock_code, r.bsns_year): (r.corp_code, r.fs_div) for r in rows}

    def find_annual_statement(self, corp_code: str, bsns_year: int, fs_div: str) -> list[dict]:
        """사업보고서 재무제표 원본 행. 없으면 빈 리스트."""
        report = self.session.get(DartRawReport, (corp_code, ENDPOINT_FINANCIALS, bsns_year, REPRT_ANNUAL, fs_div))
        return [] if report is None else report.payload

    def last_annual_statement_fetch(self) -> datetime | None:
        """사업보고서 재무제표를 마지막으로 조회한 시각(미제출 013 재확인 포함). 한 번도 없으면 None."""
        return self.session.scalar(
            select(func.max(DartRawReport.fetched_at)).where(DartRawReport.endpoint == ENDPOINT_FINANCIALS, DartRawReport.reprt_code == REPRT_ANNUAL)
        )

    def upsert(self, report: DartRawReport) -> None:
        """5개 PK 기준 단건 UPSERT. status/payload/fetched_at/stock_code 갱신."""
        stmt = insert(DartRawReport).values(
            **{col: getattr(report, col) for col in (*_PK_COLUMNS, *_UPDATE_COLUMNS)}
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=_PK_COLUMNS,
            set_={col: getattr(stmt.excluded, col) for col in _UPDATE_COLUMNS},
        )
        self.session.execute(stmt)

    def count_fetched_since(self, since: datetime) -> int:
        """since 이후 호출된 응답 수 (일일 API 예산 집계용)."""
        return self.session.scalar(select(func.count()).select_from(DartRawReport).where(DartRawReport.fetched_at >= since)) or 0
