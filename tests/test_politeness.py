"""The respectful form (services/politeness.py): what is corrected, and what must be left alone.

    python -m pytest tests/test_politeness.py
"""
import asyncio

import pytest

from app.services import auto_reply
from app.services.politeness import polite


@pytest.mark.parametrize("said,sent", [
    ("Namaste Ram Prasad ji! Kehi naya order ya sahayata chahiyo bhane bhanna.",
     "Namaste Ram Prasad ji! Kehi naya order ya sahayata chahiyo bhane bhannus."),
    ("Aru kehi chahiyo bhane bhanna hai 😊", "Aru kehi chahiyo bhane bhannus hai 😊"),
    ("Kehi bhaye sodhna!\nDhanyabad.", "Kehi bhaye sodhnus!\nDhanyabad."),
    ("Order garna man lage bhane phone number pathauna.", "Order garna man lage bhane phone number pathaunus."),
    ("Phone number pathau.", "Phone number pathaunus."),
    ("Address pathaideu na.", "Address pathaidinus na."),
    ("Timro order ready cha, timilai call aaucha.", "Tapai ko order ready cha, tapai lai call aaucha."),
    ("Yo hamro menu ho, herera bhana [photo:P1]", "Yo hamro menu ho, herera bhannus [photo:P1]"),
    ("केही चाहियो भने भन्न।", "केही चाहियो भने भन्नुहोस्।"),
    ("तिम्रो अर्डर तयार छ।", "तपाईंको अर्डर तयार छ।"),
])
def test_familiar_becomes_respectful(said, sent) -> None:
    assert polite(said) == sent


@pytest.mark.parametrize("text", [
    "Aru kehi chahiyo bhane bhannus.",
    "Yo ahile bhanna sakincha ki sakdaina, hamro team le bhannecha.",
    "Order garna milcha?",
    "K bhanna?",
    "Kehi chahiyo bhane hami sahayog garna.",  # about ourselves: turned round, it would ask the customer to help
    "Order confirm garna hamro team le chadai call garnecha.",
    "Namaste Hera! Kasari sahayog garum?",  # a name
    "Dhanyabad! [order: Ram | 9812345678 | Patan | 2 momo | piro kam gara]",  # the customer's own words
    "Hello! How can I help you today?",
    "तपाईंलाई भन्न सकिन्छ।",
])
def test_left_alone(text) -> None:
    assert polite(text) == text


def test_every_generated_reply_goes_through_it(monkeypatch) -> None:
    async def chat(messages):
        return "Kehi chahiyo bhane bhanna."

    monkeypatch.setattr(auto_reply, "_chat", chat)
    assert asyncio.run(auto_reply.generate_reply("s", [], "hi")) == "Kehi chahiyo bhane bhannus."
    assert "bhannus" in auto_reply.SYSTEM_TEMPLATE and "timi" in auto_reply.SYSTEM_TEMPLATE
