"""SQLAlchemy models for TimescaleDB."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.common.data_adapter import DataSource
from src.constants import AssetType


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""

    pass


class TimestampMixin:
    """생성/수정 일시 공통 믹스인"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CandleBase(Base):
    """캔들 데이터 공통 베이스 모델 (추상 클래스)

    Attributes:
        id: 자동 증가 ID (primary key 아님)
        ticker_id: 티커 (예: KRW-BTC)
        open: 시가
        high: 고가
        low: 저가
        close: 종가
        volume: 거래량

    Note:
        시간 필드는 각 서브클래스에서 정의합니다.
        - CandleMinute1: timestamp (UTC), local_time (거래소 현지 시간, naive)
        - CandleDaily: date (날짜만)
    """

    __abstract__ = True  # 추상 클래스로 설정 (테이블 생성 안 함)

    ticker_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)


class CandleMinute1(CandleBase, TimestampMixin):
    """1분봉 캔들 데이터 모델

    Attributes:
        utc_time: 캔들 시각 (UTC, timezone-aware)
        local_time: 캔들 시각 (거래소 현지 시간, naive)
    """

    __tablename__ = "candle_minute_1"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    utc_time: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    local_time: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)

    __table_args__ = (
        PrimaryKeyConstraint("local_time", "ticker_id"),
    )

    def __repr__(self) -> str:
        """문자열 표현"""
        return f"<CandleMinute1(ticker_id={self.ticker_id}, utc_time={self.utc_time}, close={self.close})>"


class CandleHour1(CandleBase):
    """1시간봉 캔들 데이터 모델 (MATERIALIZED VIEW - 읽기 전용)

    Attributes:
        local_time: 캔들 시각 (거래소 현지 시간, naive)
    """

    __tablename__ = "candle_hour_1"

    local_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("local_time", "ticker_id"),
    )

    def __repr__(self) -> str:
        """문자열 표현"""
        return f"<CandleHour1(ticker_id={self.ticker_id}, kst_time={self.local_time}, close={self.close})>"


class CandleDaily(CandleBase):
    """일봉 캔들 데이터 모델 (MATERIALIZED VIEW - 읽기 전용)

    Attributes:
        date: 캔들 날짜 (timezone 없음)
    """

    __tablename__ = "candle_daily"

    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    __table_args__ = (
        PrimaryKeyConstraint("date", "ticker_id"),
    )

    def __repr__(self) -> str:
        """문자열 표현"""
        return f"<CandleDaily(ticker_id={self.ticker_id}, date={self.date}, close={self.close})>"


def _default_name_from_ticker(context: object) -> str:
    """`name` 미지정 시 `ticker` 값을 그대로 사용."""
    name: str = context.get_current_parameters()["ticker"]  # type: ignore[attr-defined]
    return name


class Ticker(Base, TimestampMixin):
    """티커 마스터 테이블

    자산(암호화폐, 주식, ETF 등)의 티커 정보를 관리합니다.

    Attributes:
        id: 자동 증가 PK
        ticker: 티커 코드 (예: KRW-BTC, AAPL, 005930)
        asset_type: 자산 유형 (CRYPTO, STOCK, ETF)
        data_source: 데이터 소스 (UPBIT, BINANCE, HANTU)

    업종/섹터 컬럼 (KR_STOCK만 채워짐, ETF/암호화폐는 NULL):
        industry_code/_name: KSIC (한국표준산업분류)
        sector_(large|mid|small)_code/_name: KIS 지수업종 3단 분류 (증권업계 표준)
        kis_checked_at: KIS 마지막 조회 시각 — 응답이 비어 sector가 NULL인 종목의 재확인 주기 판단용
    """

    __tablename__ = "tickers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, default=_default_name_from_ticker)
    asset_type: Mapped[AssetType] = mapped_column(String(20), nullable=False, index=True)
    data_source: Mapped[DataSource] = mapped_column(Enum(DataSource, native_enum=False), nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true(), default=True)
    exchange: Mapped[str | None] = mapped_column(String(4), nullable=True, comment="해외 거래소코드(KIS EXCD: NAS/NYS/AMS), US_STOCK만 채워짐")
    industry_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    industry_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sector_large_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    sector_large_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    sector_mid_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    sector_mid_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    sector_small_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    sector_small_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    kis_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="KIS 업종/섹터 마지막 조회 시각(응답이 비어도 기록)")

    def __repr__(self) -> str:
        """문자열 표현"""
        return f"<Ticker(ticker={self.ticker}, asset_type={self.asset_type}, data_source={self.data_source})>"


class StockFundamental(Base, TimestampMixin):
    """일자별 종목 펀더멘털 (pykrx get_market_fundamental).

    KR_STOCK 대상. 동일 (date, ticker_id) 재호출 시 UPSERT.
    financial metric은 pykrx 빈 셀/적자 종목 대응을 위해 nullable.
    """

    __tablename__ = "stock_fundamentals"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_fundamentals_ticker_id"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False, comment="펀더멘털 기준 영업일")
    per: Mapped[float | None] = mapped_column(Float, nullable=True, comment="주가수익률 = 주가 / EPS, 적자면 None")
    eps: Mapped[float | None] = mapped_column(Float, nullable=True, comment="주당순이익 (Earnings Per Share)")
    bps: Mapped[float | None] = mapped_column(Float, nullable=True, comment="주당순자산가치 (Book-value Per Share)")
    pbr: Mapped[float | None] = mapped_column(Float, nullable=True, comment="주가순자산배수 = 주가 / BPS")
    div: Mapped[float | None] = mapped_column(Float, nullable=True, comment="배당수익률(%) = DPS / 주가")
    dps: Mapped[float | None] = mapped_column(Float, nullable=True, comment="주당배당금 (Dividend Per Share)")

    __table_args__ = (
        PrimaryKeyConstraint("date", "ticker_id"),
        Index("ix_stock_fundamentals_ticker_id_date", "ticker_id", "date"),
    )

    def __repr__(self) -> str:
        return f"<StockFundamental(ticker_id={self.ticker_id}, date={self.date}, per={self.per})>"


class StockDividend(Base, TimestampMixin):
    """KIS `ksdinfo_dividend` 기반 배당 이력.

    KR_STOCK 대상. 분기 배당 실시 여부 / 배당 연속 인상 연수 등 점수표 지표 산출용.
    동일 (ticker_id, record_date, kind) 재호출 시 UPSERT.
    """

    __tablename__ = "stock_dividends"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_dividends_ticker_id"), nullable=False
    )
    record_date: Mapped[date] = mapped_column(Date, nullable=False, comment="배당 기준일")
    pay_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="배당 지급일")
    dps: Mapped[float] = mapped_column(Float, nullable=False, comment="주당 배당금 (원, 단건)")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, comment="SETTLE: 결산, INTERIM: 중간/분기")
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False, comment="회계연도 (record_date 기준)")

    __table_args__ = (
        PrimaryKeyConstraint("ticker_id", "record_date", "kind"),
        Index("ix_stock_dividends_ticker_id_record_date", "ticker_id", "record_date"),
    )

    def __repr__(self) -> str:
        return f"<StockDividend(ticker_id={self.ticker_id}, record_date={self.record_date}, kind={self.kind}, dps={self.dps})>"


class StockTreasuryStock(Base, TimestampMixin):
    """DART `stockTotqySttus`(주식의 총수 현황) 기반 자사주 보유 비율 시계열.

    KR_STOCK 대상. 자사주 보유 비율 점수 산출용.
    정기보고서(사업/반기/Q1/Q3) 기준이라 결산일별 1 row.
    동일 (ticker_id, stlm_dt) 재호출 시 UPSERT(가장 최근 보고서로 덮어쓰기).
    """

    __tablename__ = "stock_treasury_stocks"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_treasury_stocks_ticker_id"), nullable=False
    )
    stlm_dt: Mapped[date] = mapped_column(Date, nullable=False, comment="결산일")
    reprt_code: Mapped[str] = mapped_column(String(5), nullable=False, comment="11011 사업/11012 반기/11013 Q1/11014 Q3")
    issued_shares: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="발행주식 총수 (보통주+우선주 합계)")
    treasury_shares: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="자기주식 수 (보통주+우선주 합계)")
    treasury_ratio: Mapped[float] = mapped_column(Float, nullable=False, comment="자사주 보유 비율(%) = treasury_shares / issued_shares * 100")
    rcept_no: Mapped[str | None] = mapped_column(String(14), nullable=True, comment="DART 접수번호")

    __table_args__ = (
        PrimaryKeyConstraint("ticker_id", "stlm_dt"),
        Index("ix_stock_treasury_stocks_ticker_id_stlm_dt", "ticker_id", "stlm_dt"),
    )

    def __repr__(self) -> str:
        return f"<StockTreasuryStock(ticker_id={self.ticker_id}, stlm_dt={self.stlm_dt}, ratio={self.treasury_ratio:.2f}%)>"


class StockBuybackEvent(Base, TimestampMixin):
    """DART 자기주식 취득·처분 결정 공시 이벤트.

    KR_STOCK 대상. 점수표 "정기적 자사주 매입·소각 (최소 연 1회 이상)" 판정용.
    PK는 (ticker_id, rcept_no) — DART 접수번호가 종목별 유일하므로 동일 공시 재호출은 UPSERT.
    """

    __tablename__ = "stock_buyback_events"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_buyback_events_ticker_id"), nullable=False
    )
    rcept_no: Mapped[str] = mapped_column(String(14), nullable=False, comment="DART 접수번호")
    event_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="ACQUISITION 취득결정 / DISPOSAL 처분결정")
    resolution_date: Mapped[date] = mapped_column(Date, nullable=False, comment="이사회 결의일 (aq_dd / dp_dd)")
    planned_shares: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="예정 보통주 수량")
    planned_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="예정 보통주 금액(원)")
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True, comment="취득/처분 예정 시작일")
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True, comment="취득/처분 예정 종료일")
    purpose: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="aq_pp / dp_pp 취득·처분 목적(자유 텍스트)")

    __table_args__ = (
        PrimaryKeyConstraint("ticker_id", "rcept_no"),
        Index("ix_stock_buyback_events_ticker_id_resolution_date", "ticker_id", "resolution_date"),
    )

    def __repr__(self) -> str:
        return f"<StockBuybackEvent(ticker_id={self.ticker_id}, type={self.event_type}, resolution_date={self.resolution_date})>"


class StockCancellationEvent(Base, TimestampMixin):
    """DART 주식소각결정 공시 이벤트 (자사주 소각).

    KR_STOCK 대상. 점수표 "자사주 소각" 판정용.
    PK는 (ticker_id, rcept_no) — DART 접수번호가 종목별 유일하므로 동일 공시 재호출은 UPSERT.
    """

    __tablename__ = "stock_cancellation_events"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_cancellation_events_ticker_id"), nullable=False
    )
    rcept_no: Mapped[str] = mapped_column(String(14), nullable=False, comment="DART 접수번호")
    report_nm: Mapped[str] = mapped_column(String(128), nullable=False, comment="공시명([기재정정]/(자회사) 판별·정정추적)")
    resolution_date: Mapped[date] = mapped_column(Date, nullable=False, comment="이사회결의일(결정일)")
    cancel_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="소각 예정일")
    common_shares: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="소각 보통주 수")
    preferred_shares: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="소각 종류주 수")
    cancel_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="소각예정금액(원)")
    acquisition_method: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="소각할 주식의 취득방법")

    __table_args__ = (
        PrimaryKeyConstraint("ticker_id", "rcept_no"),
        Index("ix_stock_cancellation_events_ticker_id_resolution_date", "ticker_id", "resolution_date"),
    )

    def __repr__(self) -> str:
        return f"<StockCancellationEvent(ticker_id={self.ticker_id}, rcept_no={self.rcept_no}, resolution_date={self.resolution_date})>"


class StockIncomeStatement(Base, TimestampMixin):
    """국내주식 손익계산서 — 결산기별 매출/영업이익/순이익 시계열.

    KR_STOCK 대상. period_type(ANNUAL/QUARTER) × stac_yymm(결산년월)별 1 row.
    금액 단위 = 억원. 적자는 음수, 미제공/결측은 NULL. 출처: ~2026-06 KIS, 이후 DART 정기보고서
    (`dart_income_statement` — op_prfi는 DART에선 경상이익 대신 법인세비용차감전순이익).
    분기(QUARTER)는 회계연도 누적값 저장 — 단일분기 환산은 조회 레이어 파생.
    동일 (ticker_id, period_type, stac_yymm) 재호출 시 UPSERT(실적 정정 반영).
    """

    __tablename__ = "stock_income_statements"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_income_statements_ticker_id"), nullable=False
    )
    period_type: Mapped[str] = mapped_column(String(8), nullable=False, comment="ANNUAL: 연간, QUARTER: 분기(누적)")
    stac_yymm: Mapped[str] = mapped_column(String(6), nullable=False, comment="결산년월 YYYYMM")
    sale_account: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True, comment="매출액(억원)")
    sale_cost: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True, comment="매출원가(억원)")
    sale_totl_prfi: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True, comment="매출총이익(억원)")
    bsop_prti: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True, comment="영업이익(억원)")
    op_prfi: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True, comment="경상이익(억원)")
    thtr_ntin: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True, comment="당기순이익(억원)")

    __table_args__ = (
        PrimaryKeyConstraint("ticker_id", "period_type", "stac_yymm"),
        Index("ix_stock_income_statements_ticker_id_stac_yymm", "ticker_id", "stac_yymm"),
    )

    def __repr__(self) -> str:
        return f"<StockIncomeStatement(ticker_id={self.ticker_id}, period={self.period_type}, stac_yymm={self.stac_yymm})>"


class StockFinancialRatio(Base, TimestampMixin):
    """KIS 국내주식 재무비율 — 결산기별 ROE/성장률/부채비율 등 시계열.

    KR_STOCK 대상. stac_yymm(결산년월)별 1 row(연간만 수집).
    값은 스케일 없는 % 또는 원 그대로(KIS 원본). 결측/파싱실패는 NULL.
    동일 (ticker_id, stac_yymm) 재호출 시 UPSERT(실적 정정 반영).
    """

    __tablename__ = "stock_financial_ratios"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_financial_ratios_ticker_id"), nullable=False
    )
    stac_yymm: Mapped[str] = mapped_column(String(6), nullable=False, comment="결산년월 YYYYMM")
    roe: Mapped[float | None] = mapped_column(Float, nullable=True, comment="ROE(%)")
    debt_ratio: Mapped[float | None] = mapped_column(Float, nullable=True, comment="부채비율(%)")
    reserve_rate: Mapped[float | None] = mapped_column(Float, nullable=True, comment="유보비율(%)")
    revenue_growth: Mapped[float | None] = mapped_column(Float, nullable=True, comment="매출액 증가율(%)")
    op_growth: Mapped[float | None] = mapped_column(Float, nullable=True, comment="영업이익 증가율(%)")
    net_growth: Mapped[float | None] = mapped_column(Float, nullable=True, comment="순이익 증가율(%)")
    eps: Mapped[float | None] = mapped_column(Float, nullable=True, comment="EPS(원)")
    bps: Mapped[float | None] = mapped_column(Float, nullable=True, comment="BPS(원)")
    sps: Mapped[float | None] = mapped_column(Float, nullable=True, comment="주당매출액(원)")

    __table_args__ = (
        PrimaryKeyConstraint("ticker_id", "stac_yymm"),
        Index("ix_stock_financial_ratios_ticker_id_stac_yymm", "ticker_id", "stac_yymm"),
    )

    def __repr__(self) -> str:
        return f"<StockFinancialRatio(ticker_id={self.ticker_id}, stac_yymm={self.stac_yymm}, roe={self.roe})>"


_JSON = JSON().with_variant(JSONB(), "postgresql")


class DartRawReport(Base):
    """DART 재무 API 원본 응답 캐시 — (corp_code, endpoint, bsns_year, reprt_code, fs_div)별 1 row.

    status는 DART 응답 코드("000" 정상, "013" 조회 데이터 없음 등). 재호출 시 UPSERT.
    """

    __tablename__ = "dart_raw_reports"

    corp_code: Mapped[str] = mapped_column(String(8), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(32), nullable=False)
    bsns_year: Mapped[int] = mapped_column(Integer, nullable=False)
    reprt_code: Mapped[str] = mapped_column(String(5), nullable=False)
    fs_div: Mapped[str] = mapped_column(String(3), nullable=False, comment="CFS/OFS, 해당 없으면 빈 문자열")
    stock_code: Mapped[str] = mapped_column(String(6), nullable=False)
    status: Mapped[str] = mapped_column(String(3), nullable=False)
    payload: Mapped[list[dict]] = mapped_column(_JSON, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("corp_code", "endpoint", "bsns_year", "reprt_code", "fs_div"),
        Index("ix_dart_raw_reports_fetched_at", "fetched_at"),
    )

    def __repr__(self) -> str:
        return f"<DartRawReport(corp_code={self.corp_code}, endpoint={self.endpoint}, bsns_year={self.bsns_year}, status={self.status})>"


class StockAnnualFinancial(Base, TimestampMixin):
    """DART 원본을 정규화한 연간 재무/주주환원 지표 — (ticker_id, fiscal_year)별 1 row.

    금액 단위 = 원, 결측은 NULL(0과 구분). 동일 키 재호출 시 UPSERT.
    """

    __tablename__ = "stock_annual_financials"

    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_annual_financials_ticker_id"), nullable=False
    )
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    stlm_dt: Mapped[date | None] = mapped_column(Date, nullable=True, comment="결산기준일")
    fs_div: Mapped[str | None] = mapped_column(String(3), nullable=True, comment="CFS/OFS")
    controlling_net_income: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    controlling_equity: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    total_cash_dividends: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    operating_cf: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    capex: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    buyback_amount: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    treasury_disposal_amount: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    total_borrowings: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    cash_and_short_term: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    net_debt: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    stock_comp_expense: Mapped[Decimal | None] = mapped_column(Numeric(22, 0), nullable=True)
    eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    dps: Mapped[float | None] = mapped_column(Float, nullable=True)
    issued_shares: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    treasury_shares: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reported_payout_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_accounts: Mapped[dict] = mapped_column(_JSON, nullable=False)
    flags: Mapped[list[str]] = mapped_column(_JSON, nullable=False)
    normalized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (PrimaryKeyConstraint("ticker_id", "fiscal_year"),)

    def __repr__(self) -> str:
        return f"<StockAnnualFinancial(ticker_id={self.ticker_id}, fiscal_year={self.fiscal_year})>"


class StockDailyCandle(Base, TimestampMixin):
    """KR 주식 일자별 OHLCV (pykrx get_market_ohlcv).

    KR_STOCK 대상. 동일 (date, ticker_id) 재호출 시 UPSERT.
    기존 candle_daily(MATERIALIZED VIEW)는 candle_minute_1 집계용이라 직접 INSERT 불가 → 별도 테이블.
    """

    __tablename__ = "stock_daily_candles"

    id: Mapped[int | None] = mapped_column(BigInteger, Identity(always=True), nullable=True)
    ticker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickers.id", name="fk_stock_daily_candles_ticker_id"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False, comment="거래 영업일")
    open: Mapped[float] = mapped_column(Float, nullable=False, comment="시가")
    high: Mapped[float] = mapped_column(Float, nullable=False, comment="고가")
    low: Mapped[float] = mapped_column(Float, nullable=False, comment="저가")
    close: Mapped[float] = mapped_column(Float, nullable=False, comment="종가")
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="거래량(주)")
    trade_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="거래대금(원)")
    # 수정주가(액면분할·무상증자 소급 반영, 네이버 소스). 원주가(open~close)는 KRX 원본으로 불변 보존.
    # 백필 전 row는 NULL → 조회 시 원주가 폴백.
    adj_open: Mapped[float | None] = mapped_column(Float, nullable=True, comment="수정 시가")
    adj_high: Mapped[float | None] = mapped_column(Float, nullable=True, comment="수정 고가")
    adj_low: Mapped[float | None] = mapped_column(Float, nullable=True, comment="수정 저가")
    adj_close: Mapped[float | None] = mapped_column(Float, nullable=True, comment="수정 종가")
    adj_volume: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="수정 거래량(분할배수 반영)")

    __table_args__ = (
        PrimaryKeyConstraint("date", "ticker_id"),
        Index("ix_stock_daily_candles_ticker_id_date", "ticker_id", "date"),
    )

    def __repr__(self) -> str:
        return f"<StockDailyCandle(ticker_id={self.ticker_id}, date={self.date}, close={self.close})>"


class InfiniteBuyingConfig(Base, TimestampMixin):
    """무한매수법 종목별 파라미터 (사이클 무관 설정, 종목당 1행)."""

    __tablename__ = "infinite_buying_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker_id: Mapped[int] = mapped_column(Integer, ForeignKey("tickers.id", name="fk_infinite_buying_config_ticker_id"), nullable=False, unique=True, index=True)
    division: Mapped[int] = mapped_column(Integer, nullable=False, default=40, server_default="40", comment="분할수")
    base_gap: Mapped[float] = mapped_column(Float, nullable=False, comment="종목별 최대 괴리율(%포인트): TQQQ=15, SOXL=20")
    allocation: Mapped[float] = mapped_column(Float, nullable=False, comment="할당금액")
    compounding: Mapped[str] = mapped_column(String(8), nullable=False, default="half", server_default="half", comment="회당금액 갱신: simple/half/full")
    sell_limit_pct: Mapped[float] = mapped_column(Float, nullable=False, comment="지정가매도 %: TQQQ=15, SOXL=20")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true(), default=True)

    def __repr__(self) -> str:
        return f"<InfiniteBuyingConfig(ticker_id={self.ticker_id}, division={self.division}, compounding={self.compounding})>"


class InfiniteBuyingPosition(Base, TimestampMixin):
    """무한매수법 사이클 상태 (진실의 근원, 사이클당 1행)."""

    __tablename__ = "infinite_buying_position"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker_id: Mapped[int] = mapped_column(Integer, ForeignKey("tickers.id", name="fk_infinite_buying_position_ticker_id"), nullable=False, index=True)
    cycle_no: Mapped[int] = mapped_column(Integer, nullable=False, comment="사이클 번호 (1부터)")
    holding_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="보유수량")
    cumulative_buy: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0", comment="매수누적액")
    per_round_amount: Mapped[float] = mapped_column(Float, nullable=False, comment="현재 회당금액")
    phase: Mapped[str] = mapped_column(String(16), nullable=False, default="first_half", server_default="first_half", comment="first_half/second_half (T 파생 캐시)")
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="active", server_default="active", comment="active/closed")
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0", comment="사이클 누적 실현손익")

    __table_args__ = (
        Index("ix_ib_position_ticker_cycle", "ticker_id", "cycle_no", unique=True),
    )

    def __repr__(self) -> str:
        return f"<InfiniteBuyingPosition(ticker_id={self.ticker_id}, cycle_no={self.cycle_no}, holding_qty={self.holding_qty}, status={self.status})>"


class InfiniteBuyingOrder(Base, TimestampMixin):
    """무한매수법 발주 원장 (발주잡이 PENDING 기록, 대조잡이 체결 갱신)."""

    __tablename__ = "infinite_buying_order"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    position_id: Mapped[int] = mapped_column(Integer, ForeignKey("infinite_buying_position.id", name="fk_infinite_buying_order_position_id"), nullable=False, index=True)
    kis_order_no: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="KIS 주문번호")
    side: Mapped[str] = mapped_column(String(4), nullable=False, comment="buy/sell")
    order_kind: Mapped[str] = mapped_column(String(24), nullable=False, comment="first_buy/separation_buy/avg_buy/extra_buy/quarter_sell/limit_sell")
    order_division: Mapped[str] = mapped_column(String(8), nullable=False, comment="LOC/MOC/LIMIT")
    target_price: Mapped[float] = mapped_column(Float, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="pending", server_default="pending", comment="pending/filled/unfilled/canceled")
    filled_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    filled_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    trade_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="체결일")

    def __repr__(self) -> str:
        return f"<InfiniteBuyingOrder(position_id={self.position_id}, kind={self.order_kind}, status={self.status})>"
