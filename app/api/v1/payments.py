"""Shops paying for a Sanchar plan through connectIPS (services/connectips.py has the flow)."""
import logging
import secrets
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.tenant import CurrentTenant, CurrentUser, require_role
from app.db.session import get_db
from app.models.payment import Payment
from app.models.tenant import Tenant
from app.services import connectips
from app.services.audit import record_audit

log = logging.getLogger(__name__)
router = APIRouter(prefix="/payments", tags=["payments"])


class PayIn(BaseModel):
    plan: Literal["starter", "pro"]


@router.post("/connectips", dependencies=[Depends(require_role("owner", "admin"))])
async def start_payment(
    body: PayIn, tenant: CurrentTenant, user: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict:
    """A new payment attempt: the browser POSTs `fields` to `url` (a form submit, so the payer leaves our site)."""
    if not connectips.enabled():
        raise HTTPException(503, "Online payment is not set up yet")
    txn_id = "SAN" + secrets.token_hex(8).upper()  # 19 chars; NCHL allows 20 and refuses a repeat
    payment = Payment(tenant_id=tenant.id, user_id=user.id, txn_id=txn_id, plan=body.plan,
                      amount_paisa=connectips.PLANS[body.plan][1])
    db.add(payment)
    fields = connectips.login_form(txn_id, body.plan, tenant.name, tenant.id.hex)
    await db.commit()
    return {"url": connectips.login_url(), "fields": fields}


@router.get("/connectips/success")
@router.get("/connectips/failure")
async def payment_returned(TXNID: str, db: Annotated[AsyncSession, Depends(get_db)]) -> RedirectResponse:
    """Where connectIPS sends the payer back, either way. No login needed: NCHL's answer decides, not the URL."""
    back = lambda outcome: RedirectResponse(f"{settings.frontend_url.rstrip('/')}/?payment={outcome}", 303)  # noqa: E731
    payment = (await db.execute(select(Payment).where(Payment.txn_id == TXNID).with_for_update())).scalar_one_or_none()
    if payment is None:
        return back("failed")
    if payment.status != "pending":  # a reload or a second redirect: already decided
        return back("success" if payment.status == "success" else "failed")
    try:
        answer = await connectips.validate(payment.txn_id, payment.amount_paisa)
    except httpx.HTTPError:
        log.exception("connectIPS validatetxn failed for %s", TXNID)
        return back("pending")  # left pending: the next return or a support check decides it
    payment.result = answer
    if connectips.paid_in_full(answer, payment.amount_paisa):
        payment.status = "success"
        tenant = await db.get(Tenant, payment.tenant_id)
        tenant.paid = True
        await record_audit(db, tenant_id=tenant.id, actor_id=payment.user_id, action="plan_paid", entity_type="payment",
                           entity_id=payment.id, meta={"plan": payment.plan, "txn_id": payment.txn_id})
    elif answer.get("statusDesc") != "TRANSACTION INCOMPLETE":
        payment.status = "failed"
    await db.commit()
    return back("success" if payment.status == "success" else "failed")
