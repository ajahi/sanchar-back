"""connectIPS Gateway (NCHL): a shop pays for a Sanchar plan from its bank account.

The flow (doc.connectips.com, "connectIPS Gateway"): the browser POSTs a signed form to connectIPS's login page,
the payer signs in to their bank and confirms with an OTP, and connectIPS sends the browser back to our success or
failure URL with only ?TXNID=. Neither redirect proves anything, so we always ask NCHL (validatetxn) before marking
the shop paid. Both URLs are registered once with NCHL support:
    https://<site>/api/v1/payments/connectips/success
    https://<site>/api/v1/payments/connectips/failure

Every request carries TOKEN: the field string below signed SHA256withRSA with the key in NCHL's .pfx, base64.
Amounts are in paisa.
"""
import base64
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import pkcs12

from app.core.config import settings
from app.services.http_client import SSL_CTX

NEPAL = timezone(timedelta(hours=5, minutes=45))
# plan -> (name shown to the payer, price in paisa)
PLANS = {"starter": ("Sanchar Starter", 300_000), "pro": ("Sanchar Pro", 600_000)}


def enabled() -> bool:
    return bool(settings.connectips_base_url and settings.connectips_pfx_path)


@lru_cache(maxsize=1)
def _key():
    with open(settings.connectips_pfx_path, "rb") as f:
        key, _, _ = pkcs12.load_key_and_certificates(f.read(), settings.connectips_pfx_password.encode() or None)
    return key


def sign(text: str, key=None) -> str:
    """SHA256withRSA over text (it hashes once itself), base64: NCHL's TOKEN."""
    return base64.b64encode((key or _key()).sign(text.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()


def _clean(text: str, length: int) -> str:
    # The token string is "KEY=value,KEY=value": a comma or "=" in a value would make it read differently.
    return re.sub(r"[,=]", " ", text).strip()[:length]


def login_form(txn_id: str, plan: str, shop_name: str, reference: str, key=None) -> dict:
    """Fields for the browser to POST to login_url(); TOKEN signs the others in NCHL's order."""
    name, amount = PLANS[plan]
    fields = {
        "MERCHANTID": str(settings.connectips_merchant_id),
        "APPID": settings.connectips_app_id,
        "APPNAME": _clean(settings.connectips_app_name, 30),
        "TXNID": txn_id,
        "TXNDATE": datetime.now(NEPAL).strftime("%d-%m-%Y"),
        "TXNCRNCY": "NPR",
        "TXNAMT": str(amount),
        "REFERENCEID": reference[:20],
        "REMARKS": _clean(name, 50),
        "PARTICULARS": _clean(f"1 month of {name} for {shop_name}", 100),
    }
    fields["TOKEN"] = sign(",".join(f"{k}={v}" for k, v in fields.items()) + ",TOKEN=TOKEN", key)
    return fields


def login_url() -> str:
    return settings.connectips_base_url.rstrip("/") + "/connectipswebgw/loginpage"


async def validate(txn_id: str, amount: int) -> dict:
    """NCHL's answer on one payment: {"status": "SUCCESS" | "FAILED" | "ERROR", "statusDesc": ..., "txnAmt": ...}.
    Raises httpx.HTTPError when NCHL can't be asked (then nothing is decided)."""
    body = {
        "merchantId": settings.connectips_merchant_id,
        "appId": settings.connectips_app_id,
        "referenceId": txn_id,
        "txnAmt": amount,
        "token": sign(f"MERCHANTID={settings.connectips_merchant_id},APPID={settings.connectips_app_id},"
                      f"REFERENCEID={txn_id},TXNAMT={amount}"),
    }
    async with httpx.AsyncClient(timeout=20, verify=SSL_CTX) as client:
        r = await client.post(settings.connectips_base_url.rstrip("/") + "/connectipswebws/api/creditor/validatetxn",
                              json=body, auth=(settings.connectips_app_id, settings.connectips_password))
        r.raise_for_status()
        return r.json()


def paid_in_full(answer: dict, amount: int) -> bool:
    """SUCCESS, and for the amount we asked (txnAmt comes back as "500" or 1000.00)."""
    try:
        return answer.get("status") == "SUCCESS" and round(float(answer.get("txnAmt"))) == amount
    except (TypeError, ValueError):
        return False
