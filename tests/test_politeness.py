"""The respectful form (services/politeness.py): what is corrected, and what must be left alone.

    python -m pytest tests/test_politeness.py
"""
import asyncio

import pytest

from app.services import auto_reply
from app.services.politeness import polite


@pytest.mark.parametrize("said,sent", [
    ("Namaste Ram Prasad ji! Kehi naya order ya sahayata chahiyo bhane bhanna.",
     "Namaste Ram Prasad ji! Kehi naya order ya sahayata chahiyo bhane bhannuhola."),
    ("Kripaya kun corn dog ra kati pieces chahiyo bhannus.", "Kripaya kun corn dog ra kati pieces chahiyo bhannuhos."),
    ("Kati pieces chahiyo bhane bhannus.", "Kati pieces chahiyo bhane bhannuhola."),
    ("Naam ra phone number dinus. Aru kehi bhaye sodhnus hai 😊", "Naam ra phone number dinuhos. Aru kehi bhaye sodhnuhola hai 😊"),
    ("Chinta nagarnus, ek chin parkhinus na.", "Chinta nagarnuhos, ek chin parkhinuhos na."),
    ("Kehi bhaye sodhna!\nDhanyabad.", "Kehi bhaye sodhnuhola!\nDhanyabad."),
    ("Order garna man lage bhane phone number pathauna.", "Order garna man lage bhane phone number pathaunuhola."),
    ("Phone number pathau.", "Phone number pathaunuhos."),
    ("Address pathaideu na.", "Address pathaidinuhos na."),
    ("Timro order ready cha, timilai call aaucha.", "Tapai ko order ready cha, tapai lai call aaucha."),
    ("Yo hamro menu ho, herera bhana [photo:P1]", "Yo hamro menu ho, herera bhannuhos [photo:P1]"),
    ("केही चाहियो भने भन्न।", "केही चाहियो भने भन्नुहोस्।"),
    ("फोन नम्बर दिनुस्।", "फोन नम्बर दिनुहोस्।"),
    ("तिम्रो अर्डर तयार छ।", "तपाईंको अर्डर तयार छ।"),
])
def test_familiar_becomes_respectful(said, sent) -> None:
    assert polite(said) == sent


@pytest.mark.parametrize("text", [
    "Aru kehi chahiyo bhane bhannuhola. Phone number dinuhos.",
    "We have two menus and a bonus dessert, minus the egg.",
    "Yo ahile bhanna sakincha ki sakdaina, hamro team le bhannecha.",
    "Order garna milcha?",
    "K bhanna?",
    "Kehi chahiyo bhane hami sahayog garna.",  # about ourselves: turned round, it would ask the customer to help
    "Order confirm garna hamro team le chadai call garnecha.",
    "Namaste Hera! Kasari sahayog garum?",  # a name
    "Dhanyabad! [order: Ram | 9812345678 | Patan | 2 momo | piro kam garnus]",  # the customer's own words
    "Hello! How can I help you today?",
    "तपाईंलाई भन्न सकिन्छ।",
])
def test_left_alone(text) -> None:
    assert polite(text) == text


def test_every_generated_reply_goes_through_it(monkeypatch) -> None:
    async def chat(messages):
        return "Kehi chahiyo bhane bhanna."

    monkeypatch.setattr(auto_reply, "_chat", chat)
    assert asyncio.run(auto_reply.generate_reply("s", [], "hi")) == "Kehi chahiyo bhane bhannuhola."
    assert "bhannuhola" in auto_reply.SYSTEM_TEMPLATE and "timi" in auto_reply.SYSTEM_TEMPLATE


def test_our_own_texts_are_in_the_highest_form() -> None:
    from app.services import funnels, hours, reply_pipeline

    for text in (funnels.CONFIRM, funnels.THANKS, funnels.THANKS_OTHER, funnels.UNLISTED_AREA, funnels.UNLISTED_THANKS,
                 hours.DEFAULT_CLOSED_MESSAGE, hours.DEFAULT_MESSAGE, reply_pipeline.PHOTO_HOLDING_REPLY):
        assert polite(text) == text


@pytest.mark.parametrize("verb", ["dinus", "dinuhos", "dinuhola", "dinu hola", "pathaunuhos", "bhannuhola"])
def test_the_closed_shop_rule_knows_every_form(verb) -> None:
    from app.services.rules import asks_order_details

    assert asks_order_details(f"Tapai ko phone number {verb}.")
