"""shop_media.fb_post_id / fb_permalink — a photo posted to a Facebook Page from Sanchar

Revision ID: 0017_shop_media_facebook
Revises: 0016_tenant_json_post
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017_shop_media_facebook"
down_revision: Union[str, None] = "0016_tenant_json_post"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("shop_media", sa.Column("fb_post_id", sa.String(64)))
    op.add_column("shop_media", sa.Column("fb_permalink", sa.Text()))


def downgrade() -> None:
    op.drop_column("shop_media", "fb_permalink")
    op.drop_column("shop_media", "fb_post_id")
