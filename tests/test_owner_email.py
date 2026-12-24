"""An owner who signed up with Instagram adds an email: same account, one role, both ways in."""
import asyncio
import uuid

from fastapi import BackgroundTasks, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import delete, select
from starlette.responses import Response

from app.api.v1 import auth, social_accounts, users
from app.core.security import create_email_verify_token
from app.db.session import async_session_factory
from app.models.audit_log import AuditLog
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.auth import OwnerEmailRequest, VerifyRequest
from app.schemas.user import UserCreate
from app.services.rbac import get_roles_by_names


async def _run(monkeypatch) -> None:
    sent: list[tuple] = []

    async def fake_send(to, shop, token, replaces_staff):
        sent.append((to, token, replaces_staff))

    monkeypatch.setattr(auth, "send_owner_email_link", fake_send)
    ig_id = uuid.uuid4().hex[:12]

    async def refused(call) -> tuple[int, str]:
        try:
            await call
        except HTTPException as e:
            return e.status_code, e.detail
        raise AssertionError("should have been refused")

    async with async_session_factory() as db:
        ig = dict(ig_user_id=ig_id, username=f"shop{ig_id}", long_lived_token="t", expires_in=60, source_uri="x")
        shop, owner, _ = await social_accounts._get_or_create_account(db, **ig)
        await db.commit()
        other = Tenant(name="Other shop")
        db.add(other)
        await db.flush()
        taken = User(tenant_id=other.id, name="X", email="oe-taken@example.com", roles=await get_roles_by_names(db, ["agent"]))
        # The owner once invited themselves: the case this feature cleans up.
        self_invite = User(tenant_id=shop.id, name="Me", email="OE-me@example.com", verified=True, roles=await get_roles_by_names(db, ["agent"]))
        db.add_all([taken, self_invite])
        await db.commit()
        ids, invite_id = [shop.id, other.id], self_invite.id

        async def ask(email: str) -> dict:
            bg = BackgroundTasks()
            out = await auth.add_owner_email(OwnerEmailRequest(email=email, password="password123"), owner, db, bg)
            await bg()
            return out

        async def log_in(email: str):
            return await auth.login(OAuth2PasswordRequestForm(username=email, password="password123"), db, Response())

        try:
            assert (await auth.me(owner, db))["needs_email"] is True
            staff = UserCreate(name="S", email="oe-staff@example.com", password="password123")
            assert await refused(users.create_user(staff, shop, owner, db, BackgroundTasks())) == (
                409, "Add your own email first, then invite staff")

            assert await refused(ask("oe-taken@example.com")) == (409, "This email is already assigned to a role")
            assert await refused(ask("oe+1@example.com")) == (422, "Invalid email")

            assert await ask("oe-me@example.com") == {"replaces_staff": True}
            to, token, replaces = sent.pop()
            assert (to, replaces) == ("oe-me@example.com", True)
            assert (await refused(log_in("oe-me@example.com")))[0] == 401  # nothing changes before the link is opened
            assert (await db.get(User, invite_id)).status == "active"

            other_kind = VerifyRequest(token=create_email_verify_token(str(owner.id)))
            assert (await refused(auth.confirm_owner_email(other_kind, db)))[0] == 400
            assert (await refused(auth.verify_email(VerifyRequest(token=token), db, Response())))[0] == 400  # no session from it

            await ask("oe-second@example.com")  # changed their mind, then opened the first link after all
            late = sent.pop()[1]
            for _ in range(2):  # opening it twice is fine
                assert await auth.confirm_owner_email(VerifyRequest(token=token), db) == {"email": "oe-me@example.com"}
            assert (await refused(auth.confirm_owner_email(VerifyRequest(token=late), db)))[0] == 400
            assert (await db.get(User, invite_id)).status == "deleted"

            await log_in("oe-me@example.com")
            assert (await auth.me(owner, db))["needs_email"] is False
            _, again, _ = await social_accounts._get_or_create_account(db, **ig)
            assert again.id == owner.id and again.email == "oe-me@example.com"  # Instagram still opens the same account
            await users.create_user(staff, shop, owner, db, BackgroundTasks())  # and now they can invite
            assert (await refused(ask("oe-third@example.com")))[0] == 409
        finally:
            await db.rollback()
            await db.execute(delete(AuditLog).where(AuditLog.tenant_id.in_(ids)))
            await db.execute(delete(User).where(User.tenant_id.in_(ids)))
            await db.execute(delete(Tenant).where(Tenant.id.in_(ids)))
            await db.commit()
            assert not await db.scalar(select(User.id).where(User.tenant_id.in_(ids)))


def test_an_instagram_owner_adds_an_email(monkeypatch) -> None:
    asyncio.run(_run(monkeypatch))
