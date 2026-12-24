"""Inviting staff: an email that already has a login, or contains a +, is refused before anything is saved."""
import asyncio

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete, func, select

from app.api.v1 import auth, users
from app.db.session import async_session_factory
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.schemas.user import UserCreate
from app.services.rbac import get_roles_by_names


async def _run() -> None:
    async with async_session_factory() as db:
        shops = [Tenant(name="Invite A"), Tenant(name="Invite B")]
        db.add_all(shops)
        await db.flush()
        a, b = shops
        owner_role = await get_roles_by_names(db, ["owner"])
        owner = User(tenant_id=a.id, name="O", email="invite-owner@example.com", verified=True, roles=owner_role)
        other = User(tenant_id=b.id, name="P", email="Invite-Other@example.com", verified=True, roles=owner_role)
        db.add_all([owner, other])
        await db.commit()
        ids = [a.id, b.id]

        async def invite(email: str, role: str = "agent") -> tuple[int, str] | User:
            body = UserCreate(name="S", email=email, password="password123", role=role)
            try:
                return await users.create_user(body, a, owner, db, BackgroundTasks())
            except HTTPException as e:
                return e.status_code, e.detail

        try:
            taken = (409, "This email is already assigned to a role")
            assert (await invite("invite-new@example.com")).verified is False  # a free address works
            assert await invite("invite-new@example.com") == taken  # already on this team
            assert await invite("INVITE-NEW@example.com") == taken  # capitals make no difference
            assert await invite("invite-owner@example.com", "admin") == taken  # the owner themselves
            assert await invite("invite-other@example.com") == taken  # another shop's login
            assert await invite("invite-new+2@example.com") == (422, "Staff invite mail must not contain + in it.")
            assert await db.scalar(select(func.count()).select_from(User).where(User.tenant_id == a.id)) == 2

            member = await db.scalar(select(User).where(User.email == "invite-new@example.com"))
            await users.delete_user(member.id, a, owner, db)
            assert isinstance(await invite("invite-new@example.com"), User)  # removed staff can be invited again
        finally:
            await db.rollback()
            await db.execute(delete(User).where(User.tenant_id.in_(ids)))
            await db.execute(delete(Tenant).where(Tenant.id.in_(ids)))
            await db.commit()


def test_staff_invite_email_checks() -> None:
    asyncio.run(_run())


def test_sign_up_refuses_a_plus_address() -> None:
    body = RegisterRequest(name="T", business_name="Shop", email="me+1@example.com", password="password123")
    with pytest.raises(HTTPException, match="Invalid email"):
        asyncio.run(auth.register(body, None, BackgroundTasks()))  # refused before the database is asked
