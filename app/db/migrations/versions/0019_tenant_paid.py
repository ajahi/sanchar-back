"""tenants.paid: a paid tenant has no daily AI limit (set by hand after checking the payment)

Revision ID: 0019_tenant_paid
Revises: 0018_tenant_daily_ai_limit
Create Date: 2026-12-16

Tenants that are unlimited today (the cafe) start as paid; everyone else as unpaid.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0019_tenant_paid"
down_revision: Union[str, None] = "0018_tenant_daily_ai_limit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS paid BOOLEAN NOT NULL DEFAULT false")
    op.execute("UPDATE tenants SET paid = true WHERE daily_ai_limit IS NULL")


def downgrade() -> None:
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS paid")
