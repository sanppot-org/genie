"""Add DART raw report cache and annual financials tables

Revision ID: 021_dart_annual_financials
Revises: 020_ticker_kis_checked_at
Create Date: 2026-12-12

주주환원 스크리너: DART 원본 응답 캐시(dart_raw_reports) + 정규화 연간 재무(stock_annual_financials).
신규 테이블 생성이지만 stock_annual_financials.ticker_id → tickers.id FK를 만들면서 기존 `tickers`에 잠금을 잡는다.
그래서 PostgreSQL에선 `SET LOCAL lock_timeout = '10s'`로 시작한다 — idle-in-transaction 세션 뒤에서 무한 대기하지 않고
빨리 실패해 deploy.sh가 롤백하게 한다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "021_dart_annual_financials"
down_revision: str | Sequence[str] | None = "020_ticker_kis_checked_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_LOCK_TIMEOUT = "10s"


def upgrade() -> None:
    """Create dart_raw_reports / stock_annual_financials tables."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.create_table(
        "dart_raw_reports",
        sa.Column("corp_code", sa.String(length=8), nullable=False),
        sa.Column("endpoint", sa.String(length=32), nullable=False),
        sa.Column("bsns_year", sa.Integer(), nullable=False),
        sa.Column("reprt_code", sa.String(length=5), nullable=False),
        sa.Column("fs_div", sa.String(length=3), nullable=False, comment="CFS/OFS, 해당 없으면 빈 문자열"),
        sa.Column("stock_code", sa.String(length=6), nullable=False),
        sa.Column("status", sa.String(length=3), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("corp_code", "endpoint", "bsns_year", "reprt_code", "fs_div"),
    )
    op.create_index("ix_dart_raw_reports_fetched_at", "dart_raw_reports", ["fetched_at"])

    op.create_table(
        "stock_annual_financials",
        sa.Column("ticker_id", sa.Integer(), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("stlm_dt", sa.Date(), nullable=True, comment="결산기준일"),
        sa.Column("fs_div", sa.String(length=3), nullable=True, comment="CFS/OFS"),
        sa.Column("controlling_net_income", sa.Numeric(22, 0), nullable=True),
        sa.Column("controlling_equity", sa.Numeric(22, 0), nullable=True),
        sa.Column("total_cash_dividends", sa.Numeric(22, 0), nullable=True),
        sa.Column("operating_cf", sa.Numeric(22, 0), nullable=True),
        sa.Column("capex", sa.Numeric(22, 0), nullable=True),
        sa.Column("buyback_amount", sa.Numeric(22, 0), nullable=True),
        sa.Column("treasury_disposal_amount", sa.Numeric(22, 0), nullable=True),
        sa.Column("total_borrowings", sa.Numeric(22, 0), nullable=True),
        sa.Column("cash_and_short_term", sa.Numeric(22, 0), nullable=True),
        sa.Column("net_debt", sa.Numeric(22, 0), nullable=True),
        sa.Column("stock_comp_expense", sa.Numeric(22, 0), nullable=True),
        sa.Column("eps", sa.Float(), nullable=True),
        sa.Column("dps", sa.Float(), nullable=True),
        sa.Column("issued_shares", sa.BigInteger(), nullable=True),
        sa.Column("treasury_shares", sa.BigInteger(), nullable=True),
        sa.Column("reported_payout_ratio", sa.Float(), nullable=True),
        sa.Column("source_accounts", postgresql.JSONB(), nullable=False),
        sa.Column("flags", postgresql.JSONB(), nullable=False),
        sa.Column("normalized_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["ticker_id"], ["tickers.id"], name="fk_stock_annual_financials_ticker_id"),
        sa.PrimaryKeyConstraint("ticker_id", "fiscal_year"),
    )


def downgrade() -> None:
    """Drop stock_annual_financials / dart_raw_reports tables."""
    op.drop_table("stock_annual_financials")
    op.drop_index("ix_dart_raw_reports_fetched_at", table_name="dart_raw_reports")
    op.drop_table("dart_raw_reports")
