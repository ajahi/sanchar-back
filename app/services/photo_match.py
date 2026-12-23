"""Customer photo -> which of the shop's products is it? The model only compares pictures; code decides the rest.

1. describe: what kind of photo is it (product, payment slip, damaged item, other), and its tags
2. shortlist: the shop's photos sharing the most words with that description, sold-out ones included
3. compare: the customer's photo against each shortlisted one, a pair per call (the model takes 3 images at most)
4. the reply is a fixed text; availability comes from the stock flag, never from the model

Anything unclear (several matches, a model error, no match) ends in "is it one of these?" or a person, never in
"yes" or "we don't have it". Off unless the tenant is in PHOTO_MATCH_TENANTS.
ponytail: word overlap over the tags, no embeddings; a shop whose tags are too alike to shortlist 3 needs pgvector.
"""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.shop_media import ShopMedia
from app.services import vision
from app.services.auto_reply import _LLM_SLOTS, _words

log = logging.getLogger(__name__)

SHORTLIST = 3
_TIMEOUT = 20  # per model call: a customer is waiting, and a person takes over when it fails


@dataclass
class Match:
    outcome: str  # match (one product) | options (ask which) | none (a person)
    items: list[ShopMedia] = field(default_factory=list)
    why: str = ""


def enabled(tenant_id) -> bool:
    ids = {t.strip() for t in settings.photo_match_tenants.split(",")}
    return bool(settings.groq_api_key) and ("all" in ids or str(tenant_id) in ids)


def stock_state(m: ShopMedia, now: datetime | None = None) -> str:
    """sold_out | available | unconfirmed. in_stock is true by default on every photo, so it only counts as
    "available" when a person set it within STOCK_CONFIRM_HOURS."""
    if not m.in_stock:
        return "sold_out"
    fresh = (now or datetime.now(timezone.utc)) - timedelta(hours=settings.stock_confirm_hours)
    return "available" if m.stock_checked_at and m.stock_checked_at > fresh else "unconfirmed"


async def catalog(db: AsyncSession, tenant_id) -> list[ShopMedia]:
    """Every named product photo of this shop, sold out or not (a sold-out item must be recognised as such).
    Same rule as reply_pipeline.sendable_photos: uploads need a name, Instagram posts a name and tags."""
    rows = await db.execute(
        select(ShopMedia)
        .where(
            ShopMedia.tenant_id == tenant_id, ShopMedia.title.isnot(None),
            or_(ShopMedia.source == "upload", and_(func.cardinality(ShopMedia.tags) > 0, ShopMedia.media_type != "VIDEO")),
        )
        .order_by(ShopMedia.created_at.desc())
    )
    return list(rows.scalars())


def shortlist(title: str | None, tags: list[str], items: list[ShopMedia]) -> list[ShopMedia]:
    """The SHORTLIST photos sharing the most words with the description; none shared = not listed."""
    seen = _words(" ".join([title or "", *tags]))
    scored = [(len(seen & _words(" ".join([m.title or "", *m.tags]))), m) for m in items]
    scored = sorted((s for s in scored if s[0]), key=lambda s: -s[0])
    return [m for _, m in scored[:SHORTLIST]]


def decide(verdicts: list[tuple[ShopMedia, str]]) -> Match:
    """One product looks the same -> match. Several do -> only if they are photos of one product in one stock
    state, else ask. Only similar ones -> ask. Nothing -> a person."""
    same = [m for m, v in verdicts if v == "same"]
    if same and len({((m.title or "").strip().lower(), stock_state(m)) for m in same}) == 1:
        return Match("match", same[:1])
    options = same + [m for m, v in verdicts if v == "similar"]
    return Match("options", options, "not sure which") if options else Match("none", why="nothing in the shop looks like it")


async def _verdict(photo_url: str, item: ShopMedia) -> str:
    try:
        async with _LLM_SLOTS:
            return await vision.compare(photo_url, item.url, timeout=_TIMEOUT)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        log.warning("comparing with media %s failed", item.id, exc_info=True)
        return "error"


async def find(photo_url: str, items: list[ShopMedia]) -> Match:
    """Never raises for a model failure: that is "none", so a person looks. Holds no DB connection."""
    if not items:
        return Match("none", why="the shop has no named photos")
    vocabulary = list(dict.fromkeys(t for m in items for t in m.tags))[:60]
    try:
        async with _LLM_SLOTS:
            seen = await vision.describe(photo_url, vocabulary, timeout=_TIMEOUT)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        log.warning("describing a customer photo failed", exc_info=True)
        return Match("none", why="the photo could not be read")
    if seen["kind"] != "product":
        return Match("none", why=f"not a product photo ({seen['kind']})")
    listed = shortlist(seen["title"], seen["tags"], items)
    verdicts = await asyncio.gather(*(_verdict(photo_url, m) for m in listed))
    if "error" in verdicts:  # the one that failed may be the right one: do not name another with confidence
        verdicts = ["similar" if v == "same" else v for v in verdicts]
    return decide(list(zip(listed, verdicts)))


# Fixed replies: no model writes a word about availability. Roman Nepali, then English.
def reply_text(match: Match, prices: dict | None = None) -> str:
    if match.outcome == "options":
        return ("Tapai le khojnu bhayeko yi madhye kunai ho? Kun ho bhannuhos, ani stock herera bhanchhu. "
                "(Is it one of these? Tell me which one and I will check the stock.)")
    m = match.items[0]
    price = f" Price Rs {p:,}." if (p := (prices or {}).get(m.campaign_id)) else ""
    state = stock_state(m)
    if state == "sold_out":
        return (f"Yo hamro {m.title} jasto cha, tara ahile sold out bhayo. "
                f"(This looks like our {m.title}. It is sold out right now.)")
    if state == "available":
        return (f"Tapai le khojnu bhayeko yehi {m.title} ho? Yo available cha.{price} Order garda team le size ra colour confirm garnecha. "
                f"(Is it this {m.title}? It is available. The team confirms size and colour when you order.)")
    return (f"Tapai le khojnu bhayeko yehi {m.title} ho?{price} Stock cha ki chaina, team le herera chadai bhannecha. "
            f"(Is it this {m.title}? Our team will check the stock and tell you shortly.)")


def note(outcome: str, items: list[ShopMedia]) -> str:
    """For the model answering the customer's next text: what the photo was matched to, and the stock by code."""
    if outcome == "none" or not items:
        return ("Note from the business, not the customer: the customer sent a photo that you have not seen and that a person "
                "will check. If they ask about it, say the team will reply; never say whether that item is available.")
    words = {"sold_out": "SOLD OUT", "available": "available",
             "unconfirmed": "stock NOT CONFIRMED: say the team will check, never that it is available"}
    listed = "; ".join(f"{m.title} ({words[stock_state(m)]})" for m in items)
    head = "was matched to this item" if outcome == "match" else "may show one of these items, the customer has to say which"
    return f"Note from the business, not the customer: the customer's photo {head}: {listed}. Say nothing else about their stock."
