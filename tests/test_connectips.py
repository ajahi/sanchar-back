"""connectIPS signing (services/connectips.py): the TOKEN is the field string in NCHL's order, signed
SHA256withRSA with the .pfx key. A throwaway key stands in for NCHL's CREDITOR.pfx.

    python -m pytest tests/test_connectips.py
"""
import base64

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.services import connectips

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_the_form_is_signed_in_nchls_order(monkeypatch):
    s = connectips.settings
    monkeypatch.setattr(s, "connectips_merchant_id", 550)
    monkeypatch.setattr(s, "connectips_app_id", "MER-550-APP-1")
    monkeypatch.setattr(s, "connectips_app_name", "Sanchar")
    f = connectips.login_form("SAN0123456789ABCDEF", "starter", "Cube, Cafe = Pokhara", "a" * 32, KEY)
    assert f["TXNAMT"] == "300000" and f["TXNCRNCY"] == "NPR" and len(f["REFERENCEID"]) == 20
    assert "," not in f["PARTICULARS"] and "=" not in f["PARTICULARS"]  # a comma would change the signed string
    signed = ("MERCHANTID=550,APPID=MER-550-APP-1,APPNAME=Sanchar,TXNID=SAN0123456789ABCDEF,TXNDATE={TXNDATE},"
              "TXNCRNCY=NPR,TXNAMT=300000,REFERENCEID={REFERENCEID},REMARKS=Sanchar Starter,PARTICULARS={PARTICULARS},"
              "TOKEN=TOKEN").format(**f)
    KEY.public_key().verify(base64.b64decode(f["TOKEN"]), signed.encode(), padding.PKCS1v15(), hashes.SHA256())
    assert list(f)[-1] == "TOKEN" and all(len(f[k]) <= n for k, n in
                                          (("APPNAME", 30), ("TXNID", 20), ("REMARKS", 50), ("PARTICULARS", 100)))


def test_only_success_for_the_full_amount_counts():
    assert connectips.paid_in_full({"status": "SUCCESS", "txnAmt": "300000"}, 300000)
    assert connectips.paid_in_full({"status": "SUCCESS", "txnAmt": 300000.00}, 300000)
    assert not connectips.paid_in_full({"status": "SUCCESS", "txnAmt": "500"}, 300000)  # paid less
    assert not connectips.paid_in_full({"status": "ERROR", "statusDesc": "TRANSACTION NOT FOUND"}, 300000)
    assert not connectips.paid_in_full({"status": "SUCCESS", "txnAmt": None}, 300000)
