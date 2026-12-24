"""Outgoing mail over SMTP (stdlib). Without MAIL_HOST it logs the message instead (dev)."""
import asyncio
import logging
import smtplib
from email.message import EmailMessage

from app.core.config import settings

log = logging.getLogger(__name__)


def _send(msg: EmailMessage) -> None:
    if settings.mail_port == 465:
        smtp = smtplib.SMTP_SSL(settings.mail_host, 465, timeout=15)
    else:
        smtp = smtplib.SMTP(settings.mail_host, settings.mail_port, timeout=15)
        smtp.starttls()
    with smtp:
        smtp.login(settings.mail_username, settings.mail_password)
        smtp.send_message(msg)


async def send_email(to: str, subject: str, body: str) -> None:
    """Best-effort: SMTP failures are logged, never raised (signup must not 500 on mail)."""
    if not settings.mail_host:
        log.info("MAIL (dev, not sent) to=%s subject=%s\n%s", to, subject, body)
        return
    msg = EmailMessage()
    msg["From"] = f"{settings.mail_from_name} <{settings.mail_from_address}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        await asyncio.to_thread(_send, msg)
    except Exception:
        log.exception("failed to send email to %s", to)


async def send_verification_email(to: str, name: str, token: str) -> None:
    link = f"{settings.frontend_url.rstrip('/')}/verify?token={token}"
    await send_email(
        to,
        "Confirm your Sanchar account",
        f"Hi {name},\n\nConfirm your email to activate your Sanchar account:\n\n{link}\n\n"
        f"This link expires in {settings.email_verify_expire_hours} hours. "
        "If you didn't sign up, ignore this email.\n",
    )


async def send_owner_email_link(to: str, tenant_name: str, token: str, replaces_staff: bool) -> None:
    """An owner who signed up with Instagram adds this address to their own login."""
    link = f"{settings.frontend_url.rstrip('/')}/verify?owner={token}"
    staff = "This address is a staff login there today. Confirming replaces it with the owner login.\n\n" if replaces_staff else ""
    await send_email(
        to,
        "Confirm your email for Sanchar",
        f"Hi,\n\nThe owner of {tenant_name} on Sanchar wants to log in with this email address.\n\n{staff}"
        f"If that is you, confirm it here:\n\n{link}\n\n"
        f"This link expires in {settings.email_verify_expire_hours} hours. "
        "If it wasn't you, ignore this email and nothing changes.\n",
    )


async def send_signup_notice(how: str, name: str, who: str, business: str = "") -> None:
    """Tells the operator someone just signed up (SIGNUP_NOTIFY_EMAIL). Never includes a password."""
    if not settings.signup_notify_email:
        return
    await send_email(
        settings.signup_notify_email,
        f"New Sanchar sign-up: {business or name}",
        f"Someone just registered on Sanchar.\n\nVia: {how}\nName: {name}\nBusiness: {business or '-'}\n"
        f"Contact: {who}\n",
    )


async def send_staff_invite_email(to: str, name: str, tenant_name: str, role: str, token: str) -> None:
    """Tells a new teammate they were added; the link confirms the address and signs them in."""
    base = settings.frontend_url.rstrip("/")
    await send_email(
        to,
        f"You've been added to {tenant_name} on Sanchar",
        f"Hi {name},\n\nYou were added to {tenant_name} on Sanchar as {role}.\n\n"
        f"Confirm your email to get started:\n\n{base}/verify?token={token}\n\n"
        f"Afterwards sign in at {base}/login with this email and the password your team owner "
        f"gave you. The link expires in {settings.email_verify_expire_hours} hours.\n",
    )
