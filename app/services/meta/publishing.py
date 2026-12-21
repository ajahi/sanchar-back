"""Where a workspace can publish a photo on Instagram.

Two routes: an Instagram account connected with Instagram's own login (instagram_business_content_publish,
graph.instagram.com), or the Instagram account linked to a connected Facebook Page, published with that
Page's token (instagram_content_publish, graph.facebook.com).
"""
import uuid
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_token
from app.models.social_account import SocialAccount
from app.services.meta import facebook, instagram


@dataclass
class Target:
    account: SocialAccount  # the Instagram account itself, or the Facebook Page it is linked to
    ig_id: str
    via_page: bool


async def targets(db: AsyncSession, tenant_id: uuid.UUID) -> list[Target]:
    """Directly connected Instagram accounts first, then Page-linked ones; each Instagram account once."""
    rows = (
        await db.execute(
            select(SocialAccount)
            .where(
                SocialAccount.tenant_id == tenant_id,
                SocialAccount.platform.in_(("instagram", "facebook")),
                SocialAccount.status == "active",
                SocialAccount.access_token_encrypted.isnot(None),
            )
            .order_by(SocialAccount.created_at)
        )
    ).scalars().all()
    out = [Target(a, a.external_account_id, False) for a in rows if a.platform == "instagram"]
    seen = {t.ig_id for t in out}
    for a in rows:
        ig_id = (a.meta or {}).get("linked_instagram_id") if a.platform == "facebook" else None
        if ig_id and ig_id not in seen:
            seen.add(ig_id)
            out.append(Target(a, ig_id, True))
    return out


async def pick(db: AsyncSession, tenant_id: uuid.UUID, account_id: Optional[uuid.UUID]) -> Target:
    """The chosen destination. Without a choice: the direct Instagram account, or the only Page-linked one."""
    found = await targets(db, tenant_id)
    if account_id is not None:
        found = [t for t in found if t.account.id == account_id]
    if not found:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Connect your Instagram account, or a Facebook Page that has an Instagram account linked, first.",
        )
    if len(found) > 1 and found[0].via_page:  # never guess between businesses
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Several Instagram accounts are linked. Choose one in Post to Instagram.",
        )
    return found[0]


async def publish(target: Target, image_url: str, caption: str) -> dict:
    extra = {"graph_base": facebook.GRAPH_BASE} if target.via_page else {}
    return await instagram.publish_image(
        decrypt_token(target.account.access_token_encrypted), target.ig_id, image_url, caption, **extra
    )


async def username(target: Target) -> Optional[str]:
    """The Instagram @name, so the person sees where a post will go. None if Meta does not answer."""
    if not target.via_page:
        return target.account.account_name
    return await facebook.fetch_instagram_username(decrypt_token(target.account.access_token_encrypted), target.ig_id)
