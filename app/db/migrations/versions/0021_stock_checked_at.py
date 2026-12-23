"""shop_media.stock_checked_at: when a person last set in_stock (it is true by default, which proves nothing)

Revision ID: 0021_stock_checked_at
Revises: 0020_payments
Create Date: 2026-12-22

"""
from typing import Sequence, Union

from alembic import op

revision: str = "0021_stock_checked_at"
down_revision: Union[str, None] = "0020_payments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE shop_media ADD COLUMN IF NOT EXISTS stock_checked_at TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE shop_media DROP COLUMN IF EXISTS stock_checked_at")
