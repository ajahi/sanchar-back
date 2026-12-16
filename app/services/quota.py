"""The daily limit on AI replies for trial tenants (tenants.daily_ai_limit; NULL = no limit). Paid tenants (tenants.paid) are never limited.

A day is a Nepal day (midnight to midnight, UTC+5:45). Every text message the bot sent that day counts, whatever
sent it (a reply, an ad's price line). When the limit is reached the bot stays quiet until midnight, like any other
skipped reply; the owner is told once a day. Extra credit is given by hand: the super admin raises the number.
ponytail: one count query per customer message; cache the count per tenant if it ever shows up in the profile.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.notification import Notification
from app.models.tenant import Tenant
from app.services.notifications import create_notification

NEPAL = timezone(timedelta(hours=5, minutes=45))  # no daylight saving


def day_start(now: datetime | None = None) -> datetime:
    """Midnight at the start of the current Nepal day, as an aware datetime."""
    now = (now or datetime.now(timezone.utc)).astimezone(NEPAL)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _counts():
    return (
        select(func.count())
        .select_from(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.sender_type == "ai", Message.message_type == "text", Message.created_at >= day_start())
    )


async def used_today(db: AsyncSession, tenant_id) -> int:
    return await db.scalar(_counts().where(Conversation.tenant_id == tenant_id)) or 0


async def used_today_by_tenant(db: AsyncSession) -> dict:
    stmt = _counts().add_columns(Conversation.tenant_id).group_by(Conversation.tenant_id)
    return {tid: n for n, tid in (await db.execute(stmt)).all()}


def contact_line() -> str:
    parts = [p for p in (settings.support_phone, settings.support_email) if p]
    return " or ".join(parts)


async def exhausted(db: AsyncSession, tenant: Tenant) -> bool:
    """True when the tenant has used today's AI replies. Tells the owner (once a day) the first time it is seen."""
    limit = tenant.daily_ai_limit
    if tenant.paid or limit is None or await used_today(db, tenant.id) < limit:
        return False
    already = await db.scalar(
        select(Notification.id).where(
            Notification.tenant_id == tenant.id, Notification.event == "ai_limit_reached",
            Notification.created_at >= day_start(),
        ).limit(1)
    )
    if already is None:
        await create_notification(
            db, event="ai_limit_reached", tenant_id=tenant.id, source_table="tenants", entity_id=tenant.id,
            subject=f"Daily limit of {limit} AI replies reached",
            message=f"Sanchar stays quiet until midnight (Nepal time): reply to customers yourself, or ask for more "
                    f"credit{' at ' + contact_line() if contact_line() else ''} with your payment screenshot.",
        )
        await db.commit()
    return True
