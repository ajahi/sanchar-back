"""Customers are addressed as "tapai", never "timi": the model sometimes ends a request in the familiar form it would
use with a friend ("... bhane bhanna.") despite the prompt. Fixed here by code, so it costs no model call.

Only what is safe to change is changed: a familiar verb that ends the sentence (where Nepali puts a request), and the
timi pronouns. "bhanna sakincha", "call garna milcha?" and anything inside a [label: ...] stay as they are.
ponytail: a word list, Roman Nepali first; add a form to _ASK / _FAMILIAR when a real chat shows one it misses.
"""
import logging
import re

log = logging.getLogger(__name__)

# "to say" used as "please say": always a request at the end of a sentence.
_ASK = {"bhanna": "bhannus", "sodhna": "sodhnus"}
# Can also end "we will help you to ...": a request only after "bhane" / "bhaye" ("if ..."), and not about ourselves.
_ASK_IF = {"garna": "garnus", "pathauna": "pathaunus", "lekhna": "lekhnus", "dina": "dinus", "herna": "hernus",
           "aauna": "aaunus", "rakhna": "rakhnus"}
_FAMILIAR = {"bhan": "bhannus", "bhana": "bhannus", "gar": "garnus", "gara": "garnus", "pathau": "pathaunus",
             "sodha": "sodhnus", "hera": "hernus", "deu": "dinus"}
_PRONOUN = {"timi": "tapai", "timilai": "tapai lai", "timro": "tapai ko", "timiharu": "tapai haru",
            "timiharulai": "tapai haru lai", "timiharuko": "tapai haru ko"}

# the end of the sentence, a softener ("hai", "na") or an emoji before it allowed; a question is left alone
_END = r"(?=(?:\s+(?:hai|la|na|ni|ta))?[^\w?]*(?:[.!\n]|$))"


def _any(words) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


# Verbs in lowercase only: a request never starts the sentence, and "Namaste Hera!" is a name.
_VERB = re.compile(rf"\b({_any({**_ASK, **_FAMILIAR})}){_END}")
_VERB_IF = re.compile(rf"\b(bhane|bhaye)\b([^.!?\n]*?)\b({_any(_ASK_IF)}){_END}")
_GIVE = re.compile(rf"\b(\w+i)deu{_END}")  # garideu, pathaideu -> garidinus, pathaidinus
_WE = re.compile(r"\bhami\b(?!\s*lai)|\bhamro (?:team|staff)\b")
_WHO = re.compile(rf"\b({_any(_PRONOUN)})\b", re.IGNORECASE)

_D = "ऀ-ॿ"  # Devanagari has no usable \b: its vowel signs are not word characters
_DEV_VERB = re.compile(rf"(?<![{_D}])(?:भन्न|भन)(?=\s*(?:है|ल|न)?\s*(?:[।.!\n]|$))")
_DEV_WHO = re.compile(rf"(?<![{_D}])(तिमीलाई|तिमी|तिम्रो)(?![{_D}])")
_DEV = {"तिमीलाई": "तपाईंलाई", "तिमी": "तपाईं", "तिम्रो": "तपाईंको"}


def _pronoun(m: re.Match) -> str:
    out = _PRONOUN[m.group(1).lower()]
    return out.capitalize() if m.group(1)[0].isupper() else out


def _verb_if(m: re.Match) -> str:
    return m.group(0) if _WE.search(m.group(2)) else m.group(1) + m.group(2) + _ASK_IF[m.group(3)]


def _polite(text: str) -> str:
    text = _VERB.sub(lambda m: {**_ASK, **_FAMILIAR}[m.group(1)], text)
    text = _GIVE.sub(r"\1dinus", _VERB_IF.sub(_verb_if, text))
    text = _WHO.sub(_pronoun, text)
    return _DEV_WHO.sub(lambda m: _DEV[m.group(1)], _DEV_VERB.sub("भन्नुहोस्", text))


def polite(reply: str) -> str:
    """The reply in the respectful form. The model's labels ([order: ...], [photo:P1]) hold the customer's own words
    and are not touched."""
    out = "".join(p if p.startswith("[") else _polite(p) for p in re.split(r"(\[[^\]]*\])", reply))
    if out != reply:
        log.info("politeness: a familiar form was corrected")
    return out
