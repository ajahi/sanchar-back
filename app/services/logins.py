"""Rules about login emails, shared by sign-up, staff invites and an Instagram owner adding theirs."""
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User

EMAIL_TAKEN = "This email is already assigned to a role"  # in any shop: one email is one login
_NO_EMAIL = "@instagram.local"


def instagram_placeholder(ig_user_id: str) -> str:
    """Instagram never tells us an email, but users.email is required: an Instagram sign-up gets this until they add one."""
    return f"ig_{ig_user_id}{_NO_EMAIL}"


def needs_email(user: User) -> bool:
    return user.email.endswith(_NO_EMAIL) and any(r.name == "owner" for r in user.roles)


def refuse_plus_address(email: str, detail: str = "Invalid email") -> None:
    """New logins only: name+1@gmail.com and name@gmail.com are one mailbox, so one person could open many accounts.
    Raised here, not in the schemas: the UI shows a text `detail`, not a validation list."""
    if "+" in email:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


async def find_login(db: AsyncSession, email: str) -> Optional[User]:
    """Whatever the capitals: older rows kept them as typed."""
    return await db.scalar(select(User).where(func.lower(User.email) == email.lower()).limit(1))


def retire_login(user: User) -> None:
    """Soft delete: the row stays (replies keep their sender name), the login is dead and the email is free again."""
    user.status = "deleted"
    user.password_hash = None
    user.username = None
    user.email = f"deleted+{user.id}@removed.invalid"
