"""Add kis_checked_at column to tickers

Revision ID: 020_ticker_kis_checked_at
Revises: 019_infinite_buying
Create Date: 2026-12-12

KIS 업종/섹터 조회 시각. 응답이 비어 sector가 NULL로 남는 종목을 매일 재호출하지 않도록
(약 1,273회/일 헛호출 → EGW00201) 마지막 조회 시각을 기록해 재확인 주기를 둔다.
nullable ADD COLUMN이라 테이블 rewrite 없는 메타데이터 변경(잠금 최소).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "020_ticker_kis_checked_at"
down_revision: str | Sequence[str] | None = "019_infinite_buying"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add nullable kis_checked_at column."""
    op.add_column(
        "tickers",
        sa.Column("kis_checked_at", sa.DateTime(timezone=True), nullable=True, comment="KIS 업종/섹터 마지막 조회 시각(응답이 비어도 기록)"),
    )


def downgrade() -> None:
    """Drop kis_checked_at column."""
    op.drop_column("tickers", "kis_checked_at")
