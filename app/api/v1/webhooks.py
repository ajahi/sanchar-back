"""Meta webhook receiver — Instagram DMs, Messenger and WhatsApp messages become customers/conversations/messages.

  GET  /webhooks/instagram  -> subscription handshake (echo hub.challenge)
  POST /webhooks/instagram  -> events; signature-checked, idempotent on message id (mid / wamid)
  /webhooks/facebook        -> the same two handlers (Messenger, object "page"); a separate URL only
                               so each Meta product can have its own callback

WhatsApp (object "whatsapp_business_account") posts to the same URL — it's the callback set on
the Meta app — and goes through ingest_whatsapp_message, which follows the same 5 steps.

The flow for one inbound message (ingest_event):
  1. is this a message we store?        skip unsends + non-message events
  2. find or create the customer        by tenant_id + Instagram-scoped user id (igsid)
  3. find or create the conversation     one open thread per customer per account
  4. insert the message                 linked to the conversation, idempotent on mid
  5. bump last_message_at (dashboard sort) + notify admins if the thread is brand new
"""

import asyncio
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.responses import PlainTextResponse
import httpx
from pydantic_core import from_json
from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.log import log_failure
from app.core.security import decrypt_token
from app.db.session import async_session_factory, get_db
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.message import Message
from app.models.notification import Notification
from app.models.social_account import SocialAccount
from app.services.meta import CHANNELS, instagram
from app.services.campaigns import apply_referral, referral_of
from app.services.leads import capture_lead
from app.services.notifications import create_notification
from app.services import reply_queue
from app.services.reply_pipeline import dispatch_reply
from app.services.http_client import SSL_CTX

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
log = logging.getLogger(__name__)


@router.get("/instagram", response_class=PlainTextResponse)
@router.get("/facebook", response_class=PlainTextResponse)
async def verify(
    hub_mode: Annotated[str, Query(alias="hub.mode")] = "",
    hub_token: Annotated[str, Query(alias="hub.verify_token")] = "",
    hub_challenge: Annotated[str, Query(alias="hub.challenge")] = "",
) -> str:
    tokens = {
        settings.instagram_webhook_verify_token,
        settings.facebook_webhook_verify_token,
    } - {""}
    if hub_mode != "subscribe" or hub_token not in tokens:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bad verify token"
        )
    return hub_challenge


# --- the connected account an event is for ---------------------------------
@dataclass(frozen=True)
class _Account:
    """The SocialAccount fields ingest reads, detached from any session so it can be cached."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    platform: str
    external_account_id: str
    access_token_encrypted: str | None


# ponytail: per-process dict with a short TTL (settings.account_cache_seconds, 0 = off). The row is read on
# every webhook event and almost never changes; the price is that a disconnect, a token swap or a deleted
# account takes up to the TTL to show here. Each worker has its own copy. Few accounts, so no size bound.
_account_cache: dict[tuple[str, str], tuple[float, _Account]] = {}


async def _find_account(db: AsyncSession, platform: str, external_id: str) -> _Account | None:
    ttl = settings.account_cache_seconds
    hit = _account_cache.get((platform, external_id)) if ttl else None
    if hit and hit[0] > time.monotonic():
        return hit[1]
    row = (
        await db.execute(
            select(SocialAccount).where(
                SocialAccount.platform == platform,
                SocialAccount.external_account_id == external_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    account = _Account(
        row.id, row.tenant_id, row.platform, row.external_account_id, row.access_token_encrypted
    )
    if ttl:
        _account_cache[(platform, external_id)] = (time.monotonic() + ttl, account)
    return account


# --- step 2: customer -------------------------------------------------------
async def _profile(
    channel, token: str, igsid: str, known: dict | None, fetch: bool
) -> dict:
    """{name, username} for a customer: the name Graph already gave us (a conversation's participant
    entry) wins, because the per-user lookup can be refused (error 100/33 for people with no role on
    the app); otherwise ask Graph if allowed to."""
    if known and (known.get("name") or known.get("username")):
        return known
    return await channel.fetch_customer_profile(token, igsid) if fetch else {}


async def _get_or_create_customer(
    db: AsyncSession,
    account: SocialAccount,
    igsid: str,
    token: str,
    fetch_profile: bool = True,
    known: dict | None = None,
) -> tuple[Customer, bool]:
    """(customer, created)."""
    channel = CHANNELS[account.platform]
    customer = (
        await db.execute(
            select(Customer).where(
                Customer.tenant_id == account.tenant_id,
                Customer.external_user_id == igsid,
            )
        )
    ).scalar_one_or_none()
    if customer is not None:
        # Earlier lookup may have failed/returned empty (stale thread, transient error) — retry
        # rather than leave the row nameless forever.
        if (
            (fetch_profile or known)
            and customer.name is None
            and customer.external_username is None
        ):
            profile = await _profile(channel, token, igsid, known, fetch_profile)
            if profile:
                customer.name = profile.get("name")
                customer.external_username = profile.get("username")
        return customer, False

    profile = await _profile(channel, token, igsid, known, fetch_profile)
    customer = Customer(
        tenant_id=account.tenant_id,
        external_user_id=igsid,
        name=profile.get("name"),
        external_username=profile.get("username"),
    )
    db.add(customer)
    await db.flush()
    return customer, True


# --- step 3: conversation ---------------------------------------------------
async def _get_or_create_conversation(
    db: AsyncSession,
    account: SocialAccount,
    customer: Customer,
    *,
    fresh: bool = False,
    last_message_at: datetime | None = None,
) -> tuple[Conversation, bool]:
    """fresh: the customer was just created, so no open conversation can exist (skips the SELECT).
    last_message_at: stored with a new row, so the caller needs no follow-up UPDATE."""
    # ponytail: select-then-insert. The `uq_open_conversation` partial index catches the
    # rare concurrent first-message race (this delivery fails -> Meta retries -> retry finds it).
    convo = None
    if not fresh:
        convo = (
            await db.execute(
                select(Conversation).where(
                    Conversation.customer_id == customer.id,
                    Conversation.social_account_id == account.id,
                    Conversation.status == "open",
                )
            )
        ).scalar_one_or_none()
    if convo is not None:
        return convo, False

    convo = Conversation(
        tenant_id=account.tenant_id,
        customer_id=customer.id,
        social_account_id=account.id,
        channel=account.platform,
        last_message_at=last_message_at,
    )
    db.add(convo)
    await db.flush()
    return convo, True


def graph_attachment(msg: dict) -> tuple[str, str | None]:
    """(message_type, media_url) of a Graph conversation message's first attachment.

    Graph shapes differ from the webhook's {type, payload.url}: image_data / video_data / file_url.
    """
    att = ((msg.get("attachments") or {}).get("data") or [{}])[0]
    media = att.get("image_data") or att.get("video_data") or {}
    url = media.get("url") or att.get("file_url")
    if not url:
        return "text", None
    if "image_data" in att:
        return "image", url
    if "video_data" in att:
        return "video", url
    return (att.get("mime_type") or "").split("/")[0] or "file", url


async def backfill_recent_conversations(
    db: AsyncSession, account: SocialAccount, token: str, limit: int = 5
) -> None:
    """Seed the inbox from Graph on connect so the dashboard isn't empty until the next DM.
    Instagram and Messenger (the CHANNELS with fetch_recent_conversations).

    ponytail: Graph message ids and webhook mids are the same value for both, so the
    external_message_id unique index dedupes overlap; if they ever differ you get one duplicate
    per message that arrives during the login window.
    """
    for conv in await CHANNELS[account.platform].fetch_recent_conversations(
        token, limit
    ):
        await _ingest_conversation(db, account, token, conv)


async def _ingest_conversation(
    db: AsyncSession, account: SocialAccount, token: str, conv: dict
) -> None:
    """Store one Graph thread: its customer, the conversation, and its messages (idempotent). A phone
    number in an old customer message becomes a sales lead, without a notification."""
    me = account.external_account_id
    others = [
        p for p in (conv.get("participants") or {}).get("data", []) if p.get("id") != me
    ]
    if not others:
        return
    customer, _ = await _get_or_create_customer(
        db, account, others[0]["id"], token, known=others[0]
    )
    convo, _ = await _get_or_create_conversation(db, account, customer)
    # Graph lists newest first; oldest first here, so the newest number a customer gave wins.
    for msg in reversed((conv.get("messages") or {}).get("data", [])):
        is_agent = (msg.get("from") or {}).get("id") == me
        message_type, media_url = graph_attachment(msg)
        stmt = pg_insert(Message).values(
            conversation_id=convo.id,
            external_message_id=msg["id"],
            sender_type="agent" if is_agent else "customer",
            sender_customer_id=None if is_agent else customer.id,
            message_type=message_type,
            content=msg.get("message") or None,
            media_url=media_url,
            created_at=datetime.fromisoformat(msg["created_time"]),
        )
        # Existing row: take a fresh media url when Graph has one (fills rows stored before
        # attachments were fetched, and renews CDN urls that expire); otherwise keep what's there.
        has_media = stmt.excluded.media_url.isnot(None)
        message_id = await db.scalar(
            stmt.on_conflict_do_update(
                index_elements=["external_message_id"],
                index_where=Message.external_message_id.isnot(None),
                set_={
                    "media_url": func.coalesce(
                        stmt.excluded.media_url, Message.media_url
                    ),
                    "message_type": case(
                        (has_media, stmt.excluded.message_type),
                        else_=Message.message_type,
                    ),
                },
            ).returning(Message.id)
        )
        if not is_agent:
            await capture_lead(
                db,
                account=account,
                convo=convo,
                customer=customer,
                message_id=message_id,
                text=msg.get("message"),
                notify=False,
            )
    updated = (
        datetime.fromisoformat(conv["updated_time"])
        if conv.get("updated_time")
        else None
    )
    if updated and (convo.last_message_at is None or updated > convo.last_message_at):
        convo.last_message_at = updated


SYNC_LOCK_MINUTES = (
    10  # a sync that crashed without clearing its flag stops blocking after this
)


async def run_history_sync(
    account_id, max_threads: int = 50, page_size: int = 10
) -> None:
    """Background: pull older threads from Meta, `page_size` at a time, up to `max_threads` per click.
    Each click continues where the last stopped (cursor in the account's metadata); after the last
    page the cursor resets, so the next click starts from the newest again and catches anything missed.

    ponytail: one cursor per account and a metadata flag as the lock (not a jobs table); a crash
    mid-sync just frees the lock after SYNC_LOCK_MINUTES.
    """
    try:
        async with async_session_factory() as db:
            account = await db.get(SocialAccount, account_id)
            token = decrypt_token(account.access_token_encrypted)
            channel = CHANNELS[account.platform]
            after = (account.meta or {}).get("history_after")
            done = 0
            while done < max_threads:
                convs, after = await channel.fetch_conversations_page(
                    token, page_size, after
                )
                for conv in convs:
                    await _ingest_conversation(db, account, token, conv)
                done += len(convs)
                account.meta = {**(account.meta or {}), "history_after": after}
                await db.commit()  # keep what's pulled even if a later page fails
                if not after:
                    break
    except Exception:  # noqa: BLE001
        log.exception("history sync failed for account %s", account_id)
    finally:
        try:
            async with async_session_factory() as db:
                account = await db.get(SocialAccount, account_id)
                account.meta = {
                    k: v
                    for k, v in (account.meta or {}).items()
                    if k != "history_syncing_at"
                }
                await db.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not clear the sync flag for account %s", account_id)


CHAT_LABEL = {"instagram": "Instagram", "facebook": "Messenger"}
# Name lookups in flight per process: a burst of new customers must not pile up Graph calls on the loop.
_PROFILE_SLOTS = asyncio.Semaphore(20)


async def fill_customer_profile(customer_id, convo_id) -> None:
    """Background (queue task): the Graph name lookup the webhook no longer waits on (it held a DB connection
    for the whole call). Own short sessions, none open during the Graph call; also fixes the "from a customer"
    notification subject. Takes ids only, so no token sits in the queue."""
    async with async_session_factory() as db:
        row = (
            await db.execute(
                select(Customer.external_user_id, SocialAccount.platform, SocialAccount.access_token_encrypted)
                .join(Conversation, Conversation.customer_id == Customer.id)
                .join(SocialAccount, SocialAccount.id == Conversation.social_account_id)
                .where(Customer.id == customer_id, Conversation.id == convo_id)
            )
        ).first()
    if row is None or not row.access_token_encrypted:  # gone, or disconnected since the webhook
        return
    igsid, platform, token = row.external_user_id, row.platform, decrypt_token(row.access_token_encrypted)
    async with _PROFILE_SLOTS:
        profile = await CHANNELS[platform].fetch_customer_profile(token, igsid)
    name, username = profile.get("name"), profile.get("username")
    if not (name or username):
        return
    try:
        async with async_session_factory() as db:
            await db.execute(
                update(Customer)
                .where(Customer.id == customer_id)
                .values(name=name, external_username=username)
            )
            await db.execute(
                update(Notification)
                .where(
                    Notification.source_table == "conversations",
                    Notification.entity_id == convo_id,
                    Notification.event == "message_received",
                )
                .values(
                    subject=f"New {CHAT_LABEL[platform]} chat from {name or username}"
                )
            )
            await db.commit()
    except Exception:  # noqa: BLE001 — a missing name must never break anything else
        log_failure(log, "saving profile for customer %s failed", customer_id)


def _event_kind(event: dict) -> str:
    """One word or two for the log: what a Messenger / Instagram `messaging` event is. Never its text or
    who sent it (the log is not a place for customer data)."""
    msg = event.get("message")
    if msg:
        if msg.get("is_echo"):
            return "echo (our side sent a message)"
        kind = ((msg.get("attachments") or [{}])[0]).get("type", "text")
        return "message deleted" if msg.get("is_deleted") else f"message ({kind})"
    return next((k for k in ("read", "delivery", "reaction", "postback", "referral", "message_edit") if k in event), "other")


OWN_ECHO_WINDOW = timedelta(minutes=2)


async def claim_own_echo(db: AsyncSession, conversation_id, mid: str, message_type: str) -> bool:
    """An echo of a message the bot is sending right now: reply_pipeline._send_as_ai stored the row before
    sending, without Meta's id. Give the oldest such row of the same type this id and report True, so the
    echo is not stored as a person replying (which pauses the bot).
    ponytail: matches by type, not text; a person replying from the app in the same second as the bot
    could take the bot's row (the bot's own echo then pauses it, as a person reply would)."""
    pending = (
        select(Message.id)
        .where(
            Message.conversation_id == conversation_id,
            Message.sender_type == "ai",
            Message.external_message_id.is_(None),
            Message.message_type == message_type,
            Message.created_at > func.now() - OWN_ECHO_WINDOW,
        )
        .order_by(Message.created_at)
        .limit(1)
        .scalar_subquery()
    )
    # A late echo of a photo the bot already gave its id (a photo set: the next photo's row is pending by then)
    # must not take that row: the id exists, so nothing is claimed and the insert below skips it.
    stored = select(Message.id).where(Message.external_message_id == mid).exists()
    claimed = await db.execute(
        update(Message)
        .where(Message.id == pending, Message.external_message_id.is_(None), ~stored)
        .values(external_message_id=mid)
        .returning(Message.id)
    )
    return claimed.first() is not None


async def ingest_event(
    db: AsyncSession,
    ig_account_id: str,
    event: dict,
    profile_jobs: list | None = None,
    platform: str = "instagram",
) -> tuple | None:
    """Store one Instagram or Messenger (platform="facebook") `messaging` event — same payload shape —
    following the 5-step flow above. ig_account_id is the account's id on that platform (Instagram
    business id / Facebook Page id); the customer is keyed by its IGSID / PSID.

    profile_jobs: pass a list to skip the slow Graph name lookup here; a nameless customer's (customer id,
    conversation id) is appended for the caller to queue fill_customer_profile after the commit. None = look it up inline.

    Returns (conversation_id, message_id) when a NEW customer message was stored (the caller queues
    an auto-reply for it), else None. A NEW echo (a person answered from the Instagram app) is stored
    as an 'agent' message, which pauses the bot for a while (see reply_pipeline.human_active); the bot's own
    messages are stored before they are sent, and their echo is matched to that row (claim_own_echo) or hits
    the id stored after the send, so they are not stored twice and do not pause it.
    """
    # 1. keep only real messages (an unsend, or a read/reaction, is not stored), and referral events:
    # a customer opening the chat from an ad / ref link, which can arrive without a message.
    msg = event.get("message") or {}
    referral = referral_of(event)
    if msg.get("is_deleted") or (not msg.get("mid") and referral is None):
        return

    account = await _find_account(db, platform, ig_account_id)
    if account is None or not account.access_token_encrypted:
        log.warning(
            "%s webhook for %s dropped: no connected account with that id",
            platform,
            ig_account_id,
        )
        return

    # is_echo -> a reply the business sent from the Instagram app; the customer is the
    # *recipient* of that echo, and the *sender* of a normal inbound message.
    is_echo = bool(msg.get("is_echo"))
    igsid = event["recipient"]["id"] if is_echo else event["sender"]["id"]
    token = decrypt_token(account.access_token_encrypted)

    defer = profile_jobs is not None
    customer, customer_is_new = await _get_or_create_customer(
        db, account, igsid, token, fetch_profile=not defer
    )  # step 2
    ts = event.get("timestamp")
    last_message_at = (
        datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        if ts
        else datetime.now(timezone.utc)
    )
    convo, convo_is_new = await _get_or_create_conversation(
        db, account, customer, fresh=customer_is_new, last_message_at=last_message_at
    )  # step 3
    if defer and customer.name is None and customer.external_username is None:
        profile_jobs.append((customer.id, convo.id))

    if referral and not is_echo:
        await apply_referral(
            db, account, convo, referral
        )  # which ad this chat came from

    # 4. the message row, linked to the conversation, idempotent on Meta's mid (none for a referral-only event).
    attachments = msg.get("attachments") or []
    first = attachments[0] if attachments else {}
    inserted = None
    if is_echo and msg.get("mid") and await claim_own_echo(db, convo.id, msg["mid"], first.get("type", "text")):
        return None  # the bot's own message, sent a moment ago: not a person replying
    if msg.get("mid"):
        inserted = await db.scalar(
            pg_insert(Message)
            .values(
                conversation_id=convo.id,
                external_message_id=msg["mid"],
                sender_type="agent" if is_echo else "customer",
                sender_customer_id=None if is_echo else customer.id,
                # Messenger's thumbs-up arrives as an "image" with a sticker_id: not a photo to hand over.
                message_type="sticker"
                if (first.get("payload") or {}).get("sticker_id")
                else first.get("type", "text"),
                content=msg.get("text"),
                media_url=(first.get("payload") or {}).get("url"),
                meta={"attachments": attachments} if attachments else {},
            )
            .on_conflict_do_nothing(
                index_elements=["external_message_id"],
                index_where=Message.external_message_id.isnot(None),
            )
            .returning(Message.id)
        )
    # A phone number in a customer's text becomes a sales lead (and customers.phone).
    if inserted and not is_echo:
        await capture_lead(
            db,
            account=account,
            convo=convo,
            customer=customer,
            message_id=inserted,
            text=msg.get("text"),
        )
    # 5. dashboard sort key, + one notification when a brand-new customer thread opens.
    if not convo_is_new:  # a new row was inserted with it
        convo.last_message_at = last_message_at
    if convo_is_new and not is_echo:
        await create_notification(
            db,
            event="message_received",
            tenant_id=account.tenant_id,
            source_table="conversations",
            entity_id=convo.id,
            subject=f"New {CHAT_LABEL[platform]} chat from {customer.name or customer.external_username or 'a customer'}",
            message=msg.get("text"),
            payload={"conversation_id": str(convo.id), "customer_id": str(customer.id)},
        )
    return (convo.id, inserted) if inserted and not is_echo else None


async def stamp_webhook_event(
    db: AsyncSession, platform: str, external_id: str, **extra
) -> None:
    """Note that Meta reached us for this account (any event: message, status, read…). The Channels
    page shows it as the live webhook check. An account that isn't ours is ignored."""
    account = (
        await db.execute(
            select(SocialAccount).where(
                SocialAccount.platform == platform,
                SocialAccount.external_account_id == external_id,
            )
        )
    ).scalar_one_or_none()
    if account is not None:
        account.meta = {
            **(account.meta or {}),
            **extra,
            "last_webhook_at": datetime.now(timezone.utc).isoformat(),
        }


async def stamp_whatsapp_event(
    db: AsyncSession, phone_number_id: str, waba_id: str
) -> None:
    """entry.id on a WhatsApp event is the WhatsApp Business Account id, which the Channels page
    needs to look up the webhook subscription."""
    await stamp_webhook_event(db, "whatsapp", phone_number_id, waba_id=waba_id)


async def _whatsapp_customer(db: AsyncSession, account, wa_id: str, name: str | None) -> tuple[Customer, bool]:
    """The tenant's customer for this wa_id (their phone number, digits only), created if new -> (customer, is_new)."""
    customer = (
        await db.execute(
            select(Customer).where(Customer.tenant_id == account.tenant_id, Customer.external_user_id == wa_id)
        )
    ).scalar_one_or_none()
    if customer is None:
        customer = Customer(
            tenant_id=account.tenant_id,
            external_user_id=wa_id,
            external_username=f"+{wa_id}",
            phone=f"+{wa_id}",
            name=name,
        )
        db.add(customer)
        await db.flush()
        return customer, True
    if name and not customer.name:
        customer.name = name
    return customer, False


async def ingest_whatsapp_echo(db: AsyncSession, phone_number_id: str, msg: dict) -> None:
    """Store one `smb_message_echoes` item: a reply the owner typed in the WhatsApp Business app on a number
    connected with coexistence. Stored as an 'agent' message, which pauses the bot like a person answering
    (see reply_pipeline.human_active). Same idempotency as an Instagram echo; never queues a reply."""
    account = await _find_account(db, "whatsapp", phone_number_id)
    if account is None or not msg.get("id") or not msg.get("to"):
        return
    customer, customer_is_new = await _whatsapp_customer(db, account, msg["to"], None)  # "to" = the customer
    ts = msg.get("timestamp")
    sent_at = datetime.fromtimestamp(int(ts), tz=timezone.utc) if ts else datetime.now(timezone.utc)
    convo, convo_is_new = await _get_or_create_conversation(
        db, account, customer, fresh=customer_is_new, last_message_at=sent_at
    )
    kind = msg.get("type", "text")
    if await claim_own_echo(db, convo.id, msg["id"], kind):
        return  # the bot's own message, if Meta echoes those too: not a person replying
    part = msg.get(kind) or {}
    await db.execute(
        pg_insert(Message)
        .values(
            conversation_id=convo.id,
            external_message_id=msg["id"],
            sender_type="agent",
            message_type=kind,
            content=part.get("body") if kind == "text" else part.get("caption"),
            meta={"whatsapp_echo": msg},
        )
        .on_conflict_do_nothing(
            index_elements=["external_message_id"],
            index_where=Message.external_message_id.isnot(None),
        )
    )
    if not convo_is_new:
        convo.last_message_at = max(convo.last_message_at or sent_at, sent_at)


async def ingest_whatsapp_message(
    db: AsyncSession, phone_number_id: str, contacts: list[dict], msg: dict
) -> tuple | None:
    """Store one WhatsApp `messages[]` item — same steps and return value as ingest_event.

    The customer is keyed by wa_id (their phone number, digits only). WhatsApp puts the display
    name in the same payload (contacts[].profile.name), so there is no profile fetch.
    """
    account = await _find_account(db, "whatsapp", phone_number_id)
    if account is None:
        return None

    # 2. customer
    wa_id = msg["from"]
    name = next(
        (
            (c.get("profile") or {}).get("name")
            for c in contacts
            if c.get("wa_id") == wa_id
        ),
        None,
    )
    customer, customer_is_new = await _whatsapp_customer(db, account, wa_id, name)

    ts = msg.get("timestamp")
    last_message_at = (
        datetime.fromtimestamp(int(ts), tz=timezone.utc)
        if ts
        else datetime.now(timezone.utc)
    )
    convo, convo_is_new = await _get_or_create_conversation(
        db, account, customer, fresh=customer_is_new, last_message_at=last_message_at
    )  # step 3
    if ref := referral_of(msg):  # opened from a click-to-WhatsApp ad
        await apply_referral(db, account, convo, ref)

    # 4. message. Media comes as an id, not a url (needs a Graph fetch) — keep the raw item in
    # meta and show the caption for now.
    kind = msg.get("type", "text")
    part = msg.get(kind) or {}
    content = part.get("body") if kind == "text" else part.get("caption")
    inserted = await db.scalar(
        pg_insert(Message)
        .values(
            conversation_id=convo.id,
            external_message_id=msg["id"],
            sender_type="customer",
            sender_customer_id=customer.id,
            message_type=kind,
            content=content,
            meta={"whatsapp": msg},
        )
        .on_conflict_do_nothing(
            index_elements=["external_message_id"],
            index_where=Message.external_message_id.isnot(None),
        )
        .returning(Message.id)
    )

    # 5. dashboard sort key + notification on a brand-new thread
    if not convo_is_new:
        convo.last_message_at = last_message_at
    if convo_is_new:
        await create_notification(
            db,
            event="message_received",
            tenant_id=account.tenant_id,
            source_table="conversations",
            entity_id=convo.id,
            subject=f"New WhatsApp chat from {customer.name or customer.phone}",
            message=content,
            payload={"conversation_id": str(convo.id), "customer_id": str(customer.id)},
        )
    return (convo.id, inserted) if inserted else None


def for_bot(payload: dict) -> bool:
    """A WhatsApp payload with a document in it, when the product bot is configured (settings.wa_bot_*)."""
    return bool(settings.wa_bot_url and settings.wa_bot_secret) and any(
        m.get("type") == "document"
        for e in payload.get("entry", []) for c in e.get("changes", []) for m in (c.get("value") or {}).get("messages", [])
    )


async def forward_to_bot(raw: bytes) -> None:
    """Pass Meta's payload on unchanged, signed like Meta signs it but with the bot's own secret (the bot never
    holds our Meta app secret). The bot ignores senders it doesn't know, so a mixed batch is safe to pass whole.
    ponytail: no retry; if the bot is down the failure is logged here and the intern resends the video."""
    sig = "sha256=" + hmac.new(settings.wa_bot_secret.encode(), raw, sha256).hexdigest()
    try:
        async with httpx.AsyncClient(verify=SSL_CTX, timeout=15) as client:
            r = await client.post(settings.wa_bot_url, content=raw, headers={
                "X-Hub-Signature-256": sig, "Content-Type": "application/json", "User-Agent": "sanchar-forward/1"})
            r.raise_for_status()
    except httpx.HTTPError:
        log_failure(log, "forward to product bot failed")


@router.post("/instagram")
@router.post("/facebook")
async def receive(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)], bg: BackgroundTasks
) -> dict:
    raw = await request.body()

    if not instagram.verify_webhook_signature(
        raw, request.headers.get("x-hub-signature-256", "")
    ):
        log.warning("Bad signature")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bad signature"
        )

    payload = from_json(raw)

    obj = payload.get("object")
    if obj not in ("instagram", "page", "whatsapp_business_account"):
        return {"status": "ignored"}
    if for_bot(payload):  # product videos sent as documents; still ingested below like any message
        bg.add_task(forward_to_bot, raw)
    # Confirmed by the broker = durable: the worker ingests it (and retries), so a busy DB pool can't lose it.
    if await reply_queue.publish_webhook(raw):
        return {"status": "ok"}
    try:  # no broker, or it is down: ingest here
        to_reply, profile_jobs = await ingest_payload(db, obj, payload)
        await db.commit()
    except Exception:  # noqa: BLE001 — log it, never make Meta retry forever
        log_failure(log, "%s webhook ingest failed", obj)
        await db.rollback()
        return {"status": "ok"}
    schedule_followups(bg, to_reply, profile_jobs)
    return {"status": "ok"}


async def ingest_payload(db: AsyncSession, obj: str, payload: dict) -> tuple[dict, list]:
    """Store every event in the payload (no commit). Returns (conversation_id -> its newest new message id, the
    Graph name lookups still to run)."""
    to_reply: dict = {}  # conversation_id -> its newest new message (one reply per chat per batch)
    profile_jobs: list = []  # Graph name lookups, run after the ack so no DB connection waits on Graph
    for entry in payload.get("entry", []):
        if obj in ("instagram", "page"):
            platform = (
                "instagram" if obj == "instagram" else "facebook"
            )  # entry.id = IG id / Page id
            if platform == "facebook":
                await stamp_webhook_event(db, platform, str(entry.get("id", "")))
            for event in entry.get("messaging", []):
                log.info("%s event for %s: %s", platform, entry.get("id"), _event_kind(event))
                if job := await ingest_event(
                    db, str(entry.get("id", "")), event, profile_jobs, platform
                ):
                    to_reply[job[0]] = job[1]
            continue
        # WhatsApp: entry.changes[].value holds messages[] (inbound) and statuses[] (delivery
        # reports on our sends). ponytail: statuses are only logged; store them on the
        # message when the UI needs sent/delivered/failed.
        for change in entry.get("changes", []):
            value = change.get("value") or {}
            phone_number_id = (value.get("metadata") or {}).get(
                "phone_number_id", ""
            )
            await stamp_whatsapp_event(
                db, phone_number_id, str(entry.get("id", ""))
            )
            for st in value.get("statuses", []):
                log.info(
                    "whatsapp status for %s: %s %s", phone_number_id, st.get("status"),
                    "; ".join(f"{e.get('code')} {e.get('title')}" for e in st.get("errors") or []),
                )
            if change.get("field") == "smb_message_echoes":  # coexistence: owner replied in the phone app
                for echo in value.get("message_echoes", []):
                    log.info("whatsapp event for %s: echo (%s)", phone_number_id, echo.get("type"))
                    await ingest_whatsapp_echo(db, phone_number_id, echo)
            for msg in value.get("messages", []):
                log.info("whatsapp event for %s: message (%s)", phone_number_id, msg.get("type"))
                if job := await ingest_whatsapp_message(
                    db, phone_number_id, value.get("contacts", []), msg
                ):
                    to_reply[job[0]] = job[1]
    return to_reply, profile_jobs


async def process_webhook_job(raw: bytes, bg) -> None:
    """Queue-worker entry: own session; raises on failure so the worker can retry. bg: anything with add_task."""
    payload = from_json(raw)
    async with async_session_factory() as db:
        to_reply, profile_jobs = await ingest_payload(db, payload["object"], payload)
        await db.commit()
    schedule_followups(bg, to_reply, profile_jobs)


def schedule_followups(bg, to_reply: dict, profile_jobs: list) -> None:
    # After the commit (the job reads the stored rows) and after the ack: a busy broker channel must not hold the
    # 200. Background tasks run in order, so replies go first: profile lookups can wait on Graph and on their slots.
    for message_id in to_reply.values():
        bg.add_task(dispatch_reply, message_id)
    for customer_id, convo_id in profile_jobs:
        bg.add_task(reply_queue.run_later, bg, fill_customer_profile, customer_id=customer_id, convo_id=convo_id)
