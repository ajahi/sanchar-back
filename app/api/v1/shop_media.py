"""Shop media — the images admins reference and send to customers, and the in-stock flag.

Two sources in one list: the page's newest Instagram posts (only links are kept; Instagram's signed
CDN links expire, so they are re-fetched at most every REFRESH_SECONDS) and files admins upload to
object storage (permanent, public, safe for Meta to fetch when we send them).
"""
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import decrypt_token
from app.core.tenant import CurrentTenant, require_role
from app.db.session import get_db
from app.api.v1.campaigns import own_campaign
from app.models.shop_media import ShopMedia
from app.models.social_account import SocialAccount
from app.schemas.shop_media import FacebookTargetOut, InstagramTargetOut, PostIn, ShopMediaOut, ShopMediaPatch, TagSuggestion
from app.services import storage, vision
from app.services.meta import facebook, instagram, publishing

log = logging.getLogger(__name__)
router = APIRouter(prefix="/shop-media", tags=["shop-media"])

IG_SHOWN = 9  # newest Instagram posts shown in the panel
REFRESH_SECONDS = 900
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
IG_BAD_ASPECT_RATIO = 2207009  # Graph error_subcode: photo outside 3:4 … 1.91:1
_last_sync: dict[uuid.UUID, float] = {}  # ponytail: per-process; with several workers each refreshes on its own


def _sniff(data: bytes) -> tuple[str, str] | None:
    """(extension, content type) from the file's own bytes; the client's content-type is not trusted."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


async def _instagram_account(db: AsyncSession, tenant_id: uuid.UUID) -> SocialAccount | None:
    return (
        await db.execute(
            select(SocialAccount).where(
                SocialAccount.tenant_id == tenant_id,
                SocialAccount.platform == "instagram",
                SocialAccount.status == "active",
                SocialAccount.access_token_encrypted.isnot(None),
            )
        )
    ).scalars().first()


async def _sync_instagram(db: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Upsert the page's newest posts (url, caption, permalink); title and in_stock are the admin's and stay."""
    if time.monotonic() - _last_sync.get(tenant_id, float("-inf")) < REFRESH_SECONDS:
        return
    account = await _instagram_account(db, tenant_id)
    if account is None:
        return
    try:
        items = await instagram.fetch_media(decrypt_token(account.access_token_encrypted), IG_SHOWN)
    except httpx.HTTPError:
        log.warning("instagram media fetch failed for tenant %s", tenant_id, exc_info=True)
        return  # show what is stored; try again on the next load
    _last_sync[tenant_id] = time.monotonic()

    for it in items:
        kind = it.get("media_type", "IMAGE")
        url = it.get("thumbnail_url") if kind == "VIDEO" else it.get("media_url")
        if not url:
            continue
        caption = it.get("caption")
        posted = it.get("timestamp")
        stmt = pg_insert(ShopMedia).values(
            tenant_id=tenant_id,
            source="instagram",
            ig_media_id=it["id"],
            media_type=kind,
            url=url,
            caption=caption,
            permalink=it.get("permalink"),
            posted_at=datetime.strptime(posted, "%Y-%m-%dT%H:%M:%S%z") if posted else None,
            title=(caption or "").strip().split("\n")[0][:80] or None,
        )
        await db.execute(
            stmt.on_conflict_do_update(
                constraint="uq_shop_media_ig",
                # a photo posted from Sanchar matches its own post here: keep our permanent url, not the expiring CDN one
                set_={"url": case((ShopMedia.source == "upload", ShopMedia.url), else_=stmt.excluded.url),
                      "caption": stmt.excluded.caption,
                      "permalink": stmt.excluded.permalink, "media_type": stmt.excluded.media_type},
            )
        )
    await db.commit()


async def own_media(db: AsyncSession, tenant_id: uuid.UUID, media_id: uuid.UUID) -> ShopMedia:
    row = (
        await db.execute(select(ShopMedia).where(ShopMedia.id == media_id, ShopMedia.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media not found")
    return row


@router.get("", response_model=list[ShopMediaOut])
async def list_media(tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]) -> list[ShopMedia]:
    await _sync_instagram(db, tenant.id)
    # ponytail: older posts stay stored (their sold-out flag still reaches the bot) but only the newest
    # IG_SHOWN are listed; a post deleted on Instagram lingers until newer posts push it out.
    ig = (
        await db.execute(
            select(ShopMedia)
            .where(ShopMedia.tenant_id == tenant.id, ShopMedia.source == "instagram")
            .order_by(ShopMedia.posted_at.desc().nulls_last())
            .limit(IG_SHOWN)
        )
    ).scalars().all()
    uploads = (
        await db.execute(
            select(ShopMedia)
            .where(ShopMedia.tenant_id == tenant.id, ShopMedia.source == "upload")
            .order_by(ShopMedia.created_at.desc())
        )
    ).scalars().all()
    return [*uploads, *ig]


@router.get(
    "/instagram-targets",
    response_model=list[InstagramTargetOut],
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def instagram_targets(tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]) -> list[InstagramTargetOut]:
    """The Instagram accounts a photo can be posted to: connected directly, or linked to a connected Facebook Page."""
    return [
        InstagramTargetOut(account_id=t.account.id, username=await publishing.username(t),
                           page_name=t.account.account_name if t.via_page else None)
        for t in await publishing.targets(db, tenant.id)
    ]


async def _facebook_pages(db: AsyncSession, tenant_id: uuid.UUID) -> list[SocialAccount]:
    return list(
        (
            await db.execute(
                select(SocialAccount)
                .where(
                    SocialAccount.tenant_id == tenant_id,
                    SocialAccount.platform == "facebook",
                    SocialAccount.status == "active",
                    SocialAccount.access_token_encrypted.isnot(None),
                )
                .order_by(SocialAccount.created_at)
            )
        ).scalars()
    )


@router.get(
    "/facebook-targets",
    response_model=list[FacebookTargetOut],
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def facebook_targets(tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]) -> list[FacebookTargetOut]:
    """The connected Facebook Pages a photo can be posted to."""
    return [FacebookTargetOut(account_id=a.id, page_name=a.account_name) for a in await _facebook_pages(db, tenant.id)]


@router.post(
    "",
    response_model=ShopMediaOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def upload_media(
    tenant: CurrentTenant,
    db: Annotated[AsyncSession, Depends(get_db)],
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form(max_length=255)] = "",
    caption: Annotated[str, Form(max_length=2000)] = "",
) -> ShopMedia:
    if not storage.configured():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Image storage is not configured")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Image is larger than 5 MB")
    kind = _sniff(data)
    if kind is None:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Only JPG, PNG or WebP images")
    ext, content_type = kind

    key = f"public/uploads/{tenant.id}/{uuid.uuid4().hex}.{ext}"
    try:
        url = await storage.upload(key, data, content_type)
    except Exception:  # noqa: BLE001 — boto raises many types; the admin only needs to know it failed
        log.exception("image upload to storage failed")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not store the image")

    row = ShopMedia(
        tenant_id=tenant.id, source="upload", file_key=key, url=url,
        title=title.strip() or None, caption=caption.strip() or None,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@router.post(
    "/{media_id}/post",
    response_model=ShopMediaOut,
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def post_to_instagram(
    media_id: uuid.UUID, body: PostIn, tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]
) -> ShopMedia:
    """Post an uploaded photo to the shop's Instagram feed (see services/meta/publishing for the two routes) and keep the
    post id and link on it. The owner then boosts that post in Instagram; chats from the ad carry its ad id."""
    row = await own_media(db, tenant.id, media_id)
    if row.source != "upload":  # Instagram downloads the photo, so it must be one on our public storage
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only photos uploaded in Sanchar can be posted.")
    if row.ig_media_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This photo is already posted.")
    target = await publishing.pick(db, tenant.id, body.account_id)
    caption = body.caption.strip()
    try:
        post = await publishing.publish(target, row.url, caption)
    except httpx.HTTPStatusError as exc:  # Meta says why (missing permission, bad image...): pass it on
        try:
            error = exc.response.json()["error"]
            why = error["message"]
        except (ValueError, KeyError, TypeError):
            error, why = {}, f"HTTP {exc.response.status_code}"
        log.warning("instagram post failed for tenant %s: %s", tenant.id, exc.response.text[:300])
        if error.get("error_subcode") == IG_BAD_ASPECT_RATIO:  # the photo's fault, not the server's
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Instagram only takes photos between 3:4 portrait and 1.91:1 landscape (square works). "
                "Crop the photo and upload it again.",
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Instagram refused the post: {why}. If it is about permission, connect {'Facebook' if target.via_page else 'Instagram'} again.",
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Instagram is not responding. Try again.")
    log.info("posted media %s to instagram: post %s %s", row.id, post["id"], post["permalink"])
    row.ig_media_id, row.permalink = post["id"], post["permalink"]
    row.caption, row.posted_at = caption or row.caption, datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    return row


@router.post(
    "/{media_id}/facebook",
    response_model=ShopMediaOut,
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def post_to_facebook(
    media_id: uuid.UUID, body: PostIn, tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]
) -> ShopMedia:
    """Post an uploaded photo on a connected Facebook Page (pages_manage_posts) and keep the post id and link."""
    row = await own_media(db, tenant.id, media_id)
    if row.source != "upload":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only photos uploaded in Sanchar can be posted.")
    if row.fb_post_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This photo is already on Facebook.")
    pages = await _facebook_pages(db, tenant.id)
    if body.account_id is not None:
        pages = [a for a in pages if a.id == body.account_id]
    if len(pages) != 1:  # never guess between Pages
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Choose a Facebook Page." if pages else "Connect your Facebook Page first.")
    caption = body.caption.strip()
    try:
        post = await facebook.publish_photo(decrypt_token(pages[0].access_token_encrypted), pages[0].external_account_id, row.url, caption)
    except httpx.HTTPStatusError as exc:
        try:
            why = exc.response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            why = f"HTTP {exc.response.status_code}"
        log.warning("facebook post failed for tenant %s: %s", tenant.id, exc.response.text[:300])
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Facebook refused the post: {why}. If it is about permission, connect Facebook again.",
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Facebook is not responding. Check the Page before trying again.")
    log.info("posted media %s to facebook page %s: post %s", row.id, pages[0].external_account_id, post["id"])
    row.fb_post_id, row.fb_permalink = post["id"], post["permalink"]
    row.caption = caption or row.caption
    await db.commit()
    await db.refresh(row)
    return row


@router.post(
    "/{media_id}/suggest",
    response_model=TagSuggestion,
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def suggest_tags(
    media_id: uuid.UUID, tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict:
    """The vision model's name + tags for one photo (the tagging modal). Saves nothing: the admin keeps what
    fits and confirms it with PATCH. Owner/admin only, as each call costs a model request."""
    if not settings.groq_api_key:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="AI tagging is not configured")
    row = await own_media(db, tenant.id, media_id)
    # The shop's own words, so the model reuses them; ponytail: first 60, rank by use count if shops outgrow it
    vocabulary = (
        await db.execute(
            select(func.unnest(ShopMedia.tags)).where(ShopMedia.tenant_id == tenant.id).distinct().limit(60)
        )
    ).scalars().all()
    await db.commit()  # don't hold a DB connection through the model call
    try:
        return await vision.suggest(row.url, list(vocabulary))
    except (httpx.HTTPError, ValueError, KeyError):
        log.warning("tag suggestion failed for media %s", media_id, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="AI could not tag this photo. Add the tags by hand."
        )


@router.patch("/{media_id}", response_model=ShopMediaOut)
async def update_media(
    media_id: uuid.UUID,
    body: ShopMediaPatch,
    tenant: CurrentTenant,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ShopMedia:
    row = await own_media(db, tenant.id, media_id)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("campaign_id"):
        await own_campaign(db, tenant.id, changes["campaign_id"])  # a photo only joins its own shop's campaign
    for field, value in changes.items():
        if value is not None or field == "campaign_id":  # campaign_id null = unassign
            setattr(row, field, value)
    if changes.get("in_stock") is not None:  # setting it again to the same value confirms it
        row.stock_checked_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    return row


@router.delete(
    "/{media_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_role("owner", "admin"))],
)
async def delete_media(
    media_id: uuid.UUID, tenant: CurrentTenant, db: Annotated[AsyncSession, Depends(get_db)]
) -> None:
    row = await own_media(db, tenant.id, media_id)
    if row.source != "upload":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Instagram posts can't be deleted here")
    key = row.file_key
    await db.delete(row)
    await db.commit()
    if key:
        try:
            await storage.delete(key)
        except Exception:  # noqa: BLE001 — the row is gone; an orphaned file is harmless
            log.warning("could not delete stored image %s", key, exc_info=True)
