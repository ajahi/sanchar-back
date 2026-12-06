"""Human Agent replies: tagged only between 24h and 7 days, refused after. No database or network needed."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.api.v1.conversations import _needs_human_agent
from app.services.meta import facebook, instagram


class Db:
    def __init__(self, age):
        self.last = None if age is None else datetime.now(timezone.utc) - age

    async def scalar(self, _query):
        return self.last


def needs(age, platform="instagram"):
    return asyncio.run(_needs_human_agent(Db(age), None, platform))


def test_window() -> None:
    assert not needs(timedelta(hours=2))
    assert needs(timedelta(days=3)) and needs(timedelta(days=3), "facebook")
    assert not needs(timedelta(days=3), "whatsapp") and not needs(None)
    with pytest.raises(HTTPException):
        needs(timedelta(days=8))


@pytest.mark.parametrize("channel", [instagram, facebook])
def test_tag_only_when_asked(monkeypatch, channel) -> None:
    bodies = []

    async def fake(method, url, json=None, headers=None):
        bodies.append(json)
        return {"message_id": "m"}

    monkeypatch.setattr(channel.http_client, "request_json", fake)
    asyncio.run(channel.send_text("t", "biz", "cust", "hi"))
    asyncio.run(channel.send_text("t", "biz", "cust", "hi", human_agent=True))
    assert "tag" not in bodies[0]
    assert (bodies[1]["messaging_type"], bodies[1]["tag"]) == ("MESSAGE_TAG", "HUMAN_AGENT")


def test_meta_refusal_reaches_the_browser() -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    @app.get("/_test_refused")
    async def refused():
        raise HTTPException(502, "meta says no")

    r = TestClient(app).get("/_test_refused")
    assert (r.status_code, r.json()["detail"]) == (424, "meta says no")


def test_signup_notice(monkeypatch) -> None:
    from app.core.config import settings
    from app.services import email

    sent = []

    async def fake(to, subject, body):
        sent.append((to, subject, body))

    monkeypatch.setattr(email, "send_email", fake)
    monkeypatch.setattr(settings, "signup_notify_email", "")
    asyncio.run(email.send_signup_notice("email", "Asha", "a@x.np", "Asha Shop"))
    assert sent == []
    monkeypatch.setattr(settings, "signup_notify_email", "boss@x.np")
    asyncio.run(email.send_signup_notice("email", "Asha", "a@x.np", "Asha Shop"))
    assert sent[0][0] == "boss@x.np" and "Asha Shop" in sent[0][1] and "a@x.np" in sent[0][2]
