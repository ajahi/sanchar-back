"""Hindi in a Nepali reply: the model knows far more Hindi than Nepali and slips into it ("Kitna pieces chahiyo?").

Found by grammar words (question words, pronouns, verbs' endings), not by a list of mistakes: a language has a small,
closed set of those, and a Hindi sentence can hardly be written without one. The reply is then rewritten once by the
model (auto_reply.generate_reply), and only replies with Hindi in them pay for that call.
Words both languages use are left out on purpose: hai, ke, ho, ko, ta, ki, wala, raha, thik.
"""
import re

_ROMAN = set(
    "kitna kitne kitni kya kyun kyu kaise kaisa kaisi kaun kaunsa kaunsi konsa kahan kahaan yahan yahaan wahan wahaan kab "
    "aap aapka aapke aapki aapko aapne hamara hamare hamari humara humare humari humein mujhe mera mere meri tumhara tumhare "
    "yeh woh isko usko iska uska hain hoga hogi honge hota hoti hote tha thi nahi nahin mein liye aur lekin magar "
    "chahiye chahie karein karenge karega karo karte karta karti kijiye kijie dijiye dijie lijiye bataiye bataye batao batayein "
    "milega milegi milenge sakte sakta rahega jayega jaega ayega aayega denge dega lenge bhi abhi bahut bohot zyada "
    "thoda sirf bilkul shukriya dhanyavaad dhanyawad theek".split()
)
_DEVANAGARI = set(
    "कितना कितने कितनी क्या क्यों कैसे कैसा कौन कहाँ कहां यहाँ यहां आप आपका आपके आपकी आपको हमारा हमारे हमारी हैं होगा होगी "
    "नहीं और लेकिन चाहिए चाहिये करें करेंगे कीजिए दीजिए बताइए मिलेगा मिलेगी सकते अभी बहुत भी".split()
)
# The plain ones, one word for one: used when the rewrite did not work out.
_SWAP = {
    "kitna": "kati", "kitne": "kati", "kitni": "kati", "kya": "ke", "kyun": "kina", "kyu": "kina", "kaise": "kasari",
    "kahan": "kaha", "yahan": "yaha", "kab": "kahile", "aap": "tapai", "aapka": "tapai ko", "aapke": "tapai ko",
    "aapki": "tapai ko", "aapko": "tapai lai", "hamara": "hamro", "hamare": "hamro", "hamari": "hamro", "nahi": "chaina",
    "nahin": "chaina", "aur": "ra", "lekin": "tara", "chahiye": "chahincha", "bhi": "pani", "abhi": "ahile",
    "bahut": "dherai", "bohot": "dherai", "thoda": "ali", "shukriya": "dhanyabad", "theek": "thik",
}
_LABEL = re.compile(r"\[[^\]]*\]")
_WORD = re.compile(r"[A-Za-z]+|[\u0900-\u0963\u0966-\u097F]+")


def words(reply: str) -> list[str]:
    """The Hindi grammar words in a reply, each once; [labels] hold the customer's own words and are not read."""
    seen = (w.lower() for w in _WORD.findall(_LABEL.sub(" ", reply)))
    return list(dict.fromkeys(w for w in seen if w in _ROMAN or w in _DEVANAGARI))


def rewrite_request(found: list[str]) -> str:
    return (
        f"That reply has Hindi in it ({', '.join(found)}). Write it again in natural, polite Nepali as people in Nepal speak, "
        "in the same script. Keep every price, number, item name and [label] exactly as it is, and add nothing. "
        "Answer with the reply only."
    )


def _facts(text: str) -> tuple[list[str], list[str]]:
    return sorted(re.findall(r"\d+", text)), sorted(_LABEL.findall(text))


def accept(old: str, new: str) -> str:
    """The rewrite, if it is clean and has the same numbers and labels; else the old reply with the plain words swapped."""
    if new.strip() and not words(new) and _facts(new) == _facts(old):
        return new

    def swap(m: re.Match) -> str:
        w = m.group(0)
        out = _SWAP.get(w.lower(), w)
        return out[0].upper() + out[1:] if w[0].isupper() else out

    parts = re.split(r"(\[[^\]]*\])", old)
    return "".join(p if p.startswith("[") else _WORD.sub(swap, p) for p in parts)
