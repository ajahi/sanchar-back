"""Hindi in a reply (services/hindi.py) is found by its grammar words and rewritten once.

    python -m pytest tests/test_hindi.py
"""
import asyncio

import httpx
import pytest

from app.services import auto_reply, hindi, hours  # noqa: F401
from app.services.auto_reply import ORDER_STEPS
from app.services.funnels import CONFIRM, THANKS, THANKS_OTHER, UNLISTED_AREA, UNLISTED_THANKS
from app.services.reply_pipeline import PHOTO_HOLDING_REPLY

REAL = "Classic Corn Dog ek piece ko price Rs 300 ho. Kitna pieces chahiyo bhane bhannus."


@pytest.mark.parametrize("text", [
    REAL, "Aapko kya chahiye?", "Yeh item abhi available nahi hai.", "Delivery 30 minute mein ho jayega.",
    "Order confirm karne ke liye phone number dijiye.", "आपको क्या चाहिए?",
])
def test_hindi_is_found(text) -> None:
    assert hindi.words(text)


@pytest.mark.parametrize("text", [
    "Kati piece chahiyo bhane bhannus hai.", "Ke ke chahiyo? Hamro menu ma momo ra chowmein cha.",
    "Dhanyabad! Order confirm garna hamro team le chadai call garnecha.", "Our main course has a burger and fries.",
    "तपाईंलाई के चाहियो? कति वटा पठाउँ है?", "[order: Karna | 9812345678 | aap ka ghar | 2 momo]",
    CONFIRM, THANKS, THANKS_OTHER, UNLISTED_AREA, UNLISTED_THANKS, PHOTO_HOLDING_REPLY,
])
def test_nepali_english_and_our_own_texts_are_not(text) -> None:
    assert hindi.words(text) == []


def _reply(monkeypatch, *answers) -> tuple[str, int]:
    calls = []

    async def chat(messages):
        calls.append(messages)
        a = answers[len(calls) - 1]
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(auto_reply, "_chat", chat)
    return asyncio.run(auto_reply.generate_reply("s", [], "kati pcs huncha?")), len(calls)


def test_a_reply_with_hindi_is_rewritten_once(monkeypatch) -> None:
    good = "Classic Corn Dog ko price Rs 300 ho. Kati piece chahiyo bhane bhannuhola."
    assert _reply(monkeypatch, REAL, good) == (good, 2)
    assert _reply(monkeypatch, good) == (good, 1)  # a clean one costs nothing extra


@pytest.mark.parametrize("second", [
    "Classic Corn Dog Rs 350 ho.",  # changed the price
    "Kitna chahiye?",  # still Hindi
    httpx.ConnectError("down"),
])
def test_a_bad_rewrite_is_not_used(monkeypatch, second) -> None:
    fixed = "Classic Corn Dog ek piece ko price Rs 300 ho. Kati pieces chahiyo bhane bhannuhola."
    assert _reply(monkeypatch, REAL, second) == (fixed, 2)


def test_labels_survive(monkeypatch) -> None:
    text, _ = _reply(monkeypatch, "Yo lekin ramro cha [photo:P1]", "Yo tara ramro cha")  # the rewrite lost the photo
    assert text == "Yo tara ramro cha [photo:P1]"


def test_the_check_script_flags(monkeypatch) -> None:
    from scripts.reply_check import QUESTIONS, flags

    assert flags([REAL], "Rs 300 ho.", "Classic Corn Dog Rs 300") == ["HINDI", "RUDE"]
    assert flags(["Kehi bhaye bhanna."], "2 ota, Rs 450", "Rs 300") == ["RUDE", "NUMBER 450"]
    assert "Classic corn dog ma kati pcs huncha!?" in QUESTIONS.read_text("utf-8")
    assert hindi.words(ORDER_STEPS) == []
