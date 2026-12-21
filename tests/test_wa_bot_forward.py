"""Product bot hand-off: a WhatsApp payload holding a document is posted to WA_BOT_URL unchanged, signed with
WA_BOT_SECRET; nothing else is. Off unless both are set. (Sanchar's own ingest is unchanged.)

    python -m pytest tests/test_wa_bot_forward.py
"""
import asyncio
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.api.v1 import webhooks
from app.core.config import settings


def _payload(*types: str) -> dict:
    msgs = [{"from": "9779765944008", "id": f"wamid.{i}", "type": t, t: {}} for i, t in enumerate(types)]
    return {"object": "whatsapp_business_account", "entry": [{"id": "waba-1", "changes": [{"value": {"messages": msgs}}]}]}


def test_forwards_documents_signed(monkeypatch):
    got = []

    class Bot(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.rfile.read(int(self.headers["Content-Length"])), self.headers["X-Hub-Signature-256"]))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Bot)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "wa_bot_url", f"http://127.0.0.1:{srv.server_port}/webhook")
    monkeypatch.setattr(settings, "wa_bot_secret", "bot-secret")
    try:
        assert webhooks.for_bot(_payload("document")) and webhooks.for_bot(_payload("text", "document"))
        assert not webhooks.for_bot(_payload("text")) and not webhooks.for_bot(_payload("video"))

        raw = json.dumps(_payload("document")).encode()
        asyncio.run(webhooks.forward_to_bot(raw))
        assert got == [(raw, "sha256=" + hmac.new(b"bot-secret", raw, hashlib.sha256).hexdigest())]

        monkeypatch.setattr(settings, "wa_bot_url", "http://127.0.0.1:1/down")  # bot down: logged, never raises
        asyncio.run(webhooks.forward_to_bot(raw))

        monkeypatch.setattr(settings, "wa_bot_secret", "")  # a setting missing = off
        assert not webhooks.for_bot(_payload("document"))
    finally:
        srv.shutdown()
