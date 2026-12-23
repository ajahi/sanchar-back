"""Customer photos matched to products: the decision rules, and the pipeline with the vision model and channel faked.

    python -m pytest tests/test_photo_match.py
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.security import encrypt_token
from app.db.session import async_session_factory
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.handover import HandoverEvent
from app.models.knowledge import KnowledgeDocument
from app.models.message import Message
from app.models.shop_media import ShopMedia
from app.models.social_account import SocialAccount
from app.models.tenant import Tenant
from app.services import photo_match, reply_pipeline, vision
from app.services.meta import instagram

NOW = datetime.now(timezone.utc)


def item(title, tags=(), in_stock=True, checked=None):
    return ShopMedia(id=uuid.uuid4(), title=title, tags=list(tags), in_stock=in_stock, stock_checked_at=checked, url="u")


def test_stock_needs_a_recent_check() -> None:
    assert photo_match.stock_state(item("a")) == "unconfirmed"  # true only by default
    assert photo_match.stock_state(item("a", checked=NOW)) == "available"
    old = NOW - timedelta(hours=settings.stock_confirm_hours + 1)
    assert photo_match.stock_state(item("a", checked=old)) == "unconfirmed"
    assert photo_match.stock_state(item("a", in_stock=False, checked=old)) == "sold_out"


def test_decide() -> None:
    a, b, a2 = item("Red Kurtha"), item("Blue Kurtha"), item("red kurtha ")
    assert photo_match.decide([(a, "same"), (b, "similar")]).items == [a]
    assert photo_match.decide([(a, "same"), (a2, "same")]).outcome == "match"  # two photos of one product
    assert photo_match.decide([(a, "same"), (b, "same")]).outcome == "options"
    sold = item("Red Kurtha", in_stock=False)
    assert photo_match.decide([(a, "same"), (sold, "same")]).outcome == "options"  # which stock flag is right?
    assert photo_match.decide([(a, "similar")]).outcome == "options"
    assert photo_match.decide([(a, "different")]).outcome == "none"
    assert photo_match.decide([]).outcome == "none"


@pytest.mark.parametrize("answer,verdict", [
    ('{"differences": [], "verdict": "same"}', "same"),
    ('{"differences": ["gold border is wider"], "verdict": "same"}', "similar"),
    ('{"verdict": "same"}', "similar"),
    ('{"differences": [], "verdict": "SAME!!"}', "similar"),
    ('<think>{"verdict": "same"}</think>{"differences": ["colour"], "verdict": "different"}', "different"),
])
def test_compare_is_strict(monkeypatch, answer, verdict) -> None:
    async def ask(*_a):
        return answer

    monkeypatch.setattr(vision, "_ask", ask)
    assert asyncio.run(vision.compare("c", "s")) == verdict


def test_find_never_raises_and_a_failed_compare_is_not_confident(monkeypatch) -> None:
    red, green = item("Red Kurtha", ["red", "kurtha"]), item("Green Kurtha", ["green", "kurtha"])

    async def describe(url, vocabulary, timeout):
        return {"kind": "product", "title": "kurtha", "tags": ["red"]}

    async def compare(url, shop_url, timeout):
        if shop_url == "bad":
            raise httpx.ConnectError("down")
        return "same"

    monkeypatch.setattr(vision, "describe", describe)
    monkeypatch.setattr(vision, "compare", compare)
    assert asyncio.run(photo_match.find("c", [red])).outcome == "match"
    green.url = "bad"
    assert asyncio.run(photo_match.find("c", [red, green])).outcome == "options"

    async def down(*_a, **_k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(vision, "describe", down)
    assert asyncio.run(photo_match.find("c", [red])).outcome == "none"


def test_pipeline(monkeypatch) -> None:
    run = uuid.uuid4().hex[:8]
    texts, images, seen = [], [], {}
    kind, verdicts, during = {"v": "product"}, {}, []

    async def send_text(token, acct, to, text):
        texts.append(text)
        return {"message_id": f"t-{uuid.uuid4().hex}"}

    async def send_image(token, acct, to, url):
        images.append(url)
        return {"message_id": f"i-{uuid.uuid4().hex}"}

    async def describe(url, vocabulary, timeout):
        return {"kind": kind["v"], "title": "kurtha", "tags": []}

    async def compare(url, shop_url, timeout):
        while during:
            await during.pop()()
        return verdicts.get(shop_url, "different")

    async def generate(system, history, text, hint=""):
        seen["hint"] = hint
        return "ok"

    monkeypatch.setattr(instagram, "send_text", send_text)
    monkeypatch.setattr(instagram, "send_image", send_image)
    monkeypatch.setattr(vision, "describe", describe)
    monkeypatch.setattr(vision, "compare", compare)
    monkeypatch.setattr(reply_pipeline, "generate_reply", generate)
    monkeypatch.setattr(settings, "groq_api_key", "k")

    async def go() -> None:
        now = datetime.now(timezone.utc)  # the bot's rows get the transaction's start time: about this
        async with async_session_factory() as db:
            db.commit = db.flush
            shop = Tenant(name="Kurtha shop", ai_auto_reply=True)
            db.add(shop)
            await db.flush()
            db.add(KnowledgeDocument(tenant_id=shop.id, title="Shop", content="Kurtha Rs 1800"))
            acct = SocialAccount(tenant_id=shop.id, platform="instagram", external_account_id=f"biz-{run}",
                                 access_token_encrypted=encrypt_token("tok"))
            red = ShopMedia(tenant_id=shop.id, source="upload", url="red", title="Red Kurtha", tags=["kurtha"])
            blue = ShopMedia(tenant_id=shop.id, source="upload", url="blue", title="Blue Kurtha", tags=["kurtha"])
            db.add_all([acct, red, blue])
            await db.flush()

            async def chat():
                cust = Customer(tenant_id=shop.id, external_user_id=uuid.uuid4().hex)
                db.add(cust)
                await db.flush()
                c = Conversation(tenant_id=shop.id, customer_id=cust.id, social_account_id=acct.id, channel="instagram")
                db.add(c)
                await db.flush()
                texts.clear(), images.clear()
                return c

            async def says(c, *parts, seconds=30.0):
                """Photos ("photo") and texts as separate messages; the queue answers only the last one."""
                for n, p in enumerate(parts):
                    m = Message(conversation_id=c.id, sender_type="customer", created_at=now - timedelta(seconds=seconds - n),
                                message_type="image" if p == "photo" else "text",
                                content=None if p == "photo" else p, media_url="cust" if p == "photo" else None)
                    db.add(m)
                    await db.flush()
                await reply_pipeline.auto_reply(db, m.id, queued=True)

            async def handovers(c):
                return await db.scalar(select(func.count()).select_from(HandoverEvent).where(HandoverEvent.conversation_id == c.id))

            verdicts.update(red="same", blue="similar")

            # off (the default): as before, a person gets the photo
            c = await chat()
            await says(c, "photo")
            assert texts == [reply_pipeline.PHOTO_HOLDING_REPLY] and await handovers(c) == 1

            monkeypatch.setattr(settings, "photo_match_tenants", str(shop.id))

            # matched, nobody ever confirmed the stock: never "available", and the team is asked
            c = await chat()
            await says(c, "photo", "yo cha?")  # the photo's own job was dropped for the text: still answered
            assert "Red Kurtha" in texts[0] and "available" not in texts[0].lower() and images == ["red"]
            assert await handovers(c) == 1 and "hint" not in seen
            await says(c, "price kati?", seconds=-5)  # the next text: the model is told what the photo was
            assert "Red Kurtha (stock NOT CONFIRMED" in seen["hint"]

            # confirmed today
            red.stock_checked_at = NOW
            c = await chat()
            await says(c, "photo")
            assert "It is available" in texts[0] and images == ["red"] and await handovers(c) == 0

            # marked sold out while the model was looking: the reply uses the stock as it is when sending
            async def sells_out():
                red.in_stock = False
                await db.flush()

            during.append(sells_out)
            c = await chat()
            await says(c, "photo")
            assert "sold out" in texts[0] and "It is available" not in texts[0]
            red.in_stock = True

            # only similar ones: asks which, says nothing about stock
            verdicts.update(red="similar")
            c = await chat()
            await says(c, "photo")
            assert "Is it one of these?" in texts[0] and sorted(images) == ["blue", "red"]

            # nothing like it / a payment slip / two photos: a person, and no "we don't have it"
            verdicts.clear()
            for k, parts in (("product", ["photo"]), ("payment", ["photo"]), ("product", ["photo", "photo"])):
                kind["v"] = k
                c = await chat()
                await says(c, *parts)
                assert texts == [reply_pipeline.PHOTO_HOLDING_REPLY] and images == [] and await handovers(c) == 1
            await says(c, "cha ki chaina?", seconds=-5)
            assert "you have not seen" in seen["hint"]

            # a person took over during the model calls: the bot says nothing
            verdicts.update(red="same")

            async def person():
                db.add(Message(conversation_id=c.id, sender_type="agent", content="hi"))
                await db.flush()

            c = await chat()
            during.append(person)
            await says(c, "photo")
            assert texts == [] and images == []
            await db.rollback()

    asyncio.run(go())


def test_setting_stock_stamps_it() -> None:
    from app.api.v1.shop_media import update_media
    from app.schemas.shop_media import ShopMediaPatch

    async def go() -> None:
        async with async_session_factory() as db:
            db.commit = db.flush
            t = Tenant(name="Stamp")
            db.add(t)
            await db.flush()
            m = ShopMedia(tenant_id=t.id, source="upload", url="u", title="A")
            db.add(m)
            await db.flush()
            assert (await update_media(m.id, ShopMediaPatch(title="B"), t, db)).stock_checked_at is None
            assert (await update_media(m.id, ShopMediaPatch(in_stock=True), t, db)).stock_checked_at is not None
            await db.rollback()

    asyncio.run(go())
