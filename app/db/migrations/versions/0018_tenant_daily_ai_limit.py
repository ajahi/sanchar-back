"""tenants.daily_ai_limit: AI replies a tenant may send per Nepal day (NULL = no limit)

Revision ID: 0018_tenant_daily_ai_limit
Revises: 0017_shop_media_facebook
Create Date: 2026-12-15

Existing tenants keep NULL (unlimited); new ones get settings.trial_daily_ai_limit when they sign up.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0018_tenant_daily_ai_limit"
down_revision: Union[str, None] = "0017_shop_media_facebook"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS daily_ai_limit INTEGER")


def downgrade() -> None:
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS daily_ai_limit")
