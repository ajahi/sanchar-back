"""DELETE /social-accounts/instagram/{id} and /whatsapp/{phone_number_id} (Channels → Disconnect): the token
is dropped, the account leaves the Channels list, another tenant can't disconnect it, and connecting again
makes it active. Postgres, always rolled back.

    python -m pytest tests/test_channel_disconnect.py
"""
import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.v1 import social_accounts
from app.api.v1.social_accounts import (
    _get_or_create_account, _save_whatsapp, instagram_profiles, unlink_instagram, unlink_whatsapp, whatsapp_accounts,
)
from app.db.session import async_session_factory
from app.models.social_account import SocialAccount
from app.models.tenant import Tenant


async def _status(coro) -> int:
    with pytest.raises(HTTPException) as err:
        await coro
    return err.value.status_code


async def _no_live(*a, **k):
    raise social_accounts.httpx.HTTPError("offline")  # lists fall back to stored values


async def _run() -> None:
    async with async_session_factory() as db:
        db.commit = db.flush  # the endpoints commit; keep everything in the rolled-back transaction
        kw = dict(expires_in=60, source_uri="", long_lived_token="t")
        t1, owner1, ig = await _get_or_create_account(db, ig_user_id="ig-1", username="shop1", **kw)
        t2, owner2, _ = await _get_or_create_account(db, ig_user_id="ig-2", username="shop2", **kw)
        t1, t2 = await db.get(Tenant, t1.id), await db.get(Tenant, t2.id)
        await _save_whatsapp(db, t1.id, owner1.id, "wa-tok", "waba-1", {"id": "pn-1", "verified_name": "Shop1"})

        assert await _status(unlink_instagram("ig-1", tenant=t2, user=owner2, db=db)) == 404  # not tenant2's
        assert await _status(unlink_whatsapp("pn-1", tenant=t2, user=owner2, db=db)) == 404

        await unlink_instagram("ig-1", tenant=t1, user=owner1, db=db)
        await unlink_whatsapp("pn-1", tenant=t1, user=owner1, db=db)
        rows = (await db.execute(select(SocialAccount).where(SocialAccount.tenant_id == t1.id))).scalars().all()
        assert {(r.platform, r.access_token_encrypted, r.status) for r in rows} == {
            ("instagram", None, "disconnected"), ("whatsapp", None, "disconnected")}
        assert await instagram_profiles(tenant=t1, db=db) == []
        assert await whatsapp_accounts(tenant=t1, db=db) == []
        assert await _status(unlink_instagram("ig-1", tenant=t1, user=owner1, db=db)) == 404  # already gone

        await _get_or_create_account(db, ig_user_id="ig-1", username="shop1", **kw)  # log in with Instagram again
        await _save_whatsapp(db, t1.id, owner1.id, "wa-tok", "waba-1", {"id": "pn-1"})
        await db.refresh(ig)
        assert ig.status == "active" and ig.access_token_encrypted
        assert [p.id for p in await instagram_profiles(tenant=t1, db=db)] == ["ig-1"]
        await db.rollback()


def test_disconnect_instagram_and_whatsapp(monkeypatch) -> None:
    monkeypatch.setattr(social_accounts.instagram, "fetch_profile", _no_live)
    monkeypatch.setattr(social_accounts.whatsapp, "fetch_phone_number", _no_live)
    asyncio.run(_run())
