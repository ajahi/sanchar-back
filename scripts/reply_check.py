"""Ask the bot every question in tests/fixtures/reply_questions.txt and flag bad replies, before customers see them.
Nothing is sent or stored. Real model calls: one or two per question.

    python -m scripts.reply_check <tenant_id>
    LLM_MODEL=another/model python -m scripts.reply_check <tenant_id>     compare a model on the same questions

HINDI = the model slipped and it was rewritten; RUDE = a familiar form was corrected; NUMBER = a number that is in
neither the shop info nor the question: read that one. A clean run does not prove the answers right: read them.
"""
import asyncio
import re
import sys
import uuid
from pathlib import Path

from app.core.config import settings
from app.db.session import async_session_factory
from app.models.tenant import Tenant
from app.services import auto_reply, hindi
from app.services.politeness import polite
from app.services.reply_pipeline import build_knowledge, preview_reply

QUESTIONS = Path(__file__).parents[1] / "tests" / "fixtures" / "reply_questions.txt"


def flags(raw: list[str], reply: str, known: str) -> list[str]:
    """raw: what the model wrote, before any correction."""
    out = ["HINDI"] if any(hindi.words(r) for r in raw) else []
    if any(polite(r) != r for r in raw):
        out.append("RUDE")
    numbers = {n for n in re.findall(r"\d+", reply.replace(",", "")) if len(n) > 1}
    if new := sorted(numbers - set(re.findall(r"\d+", known.replace(",", "")))):
        out.append("NUMBER " + " ".join(new))
    return out


async def main(tenant_id: str) -> None:
    raw: list[str] = []
    chat = auto_reply._chat

    async def spy(messages):
        raw.append(await chat(messages))
        return raw[-1]

    auto_reply._chat = spy
    questions = [q for q in QUESTIONS.read_text("utf-8").splitlines() if q.strip() and not q.startswith("#")]
    bad = 0
    async with async_session_factory() as db:
        tenant = await db.get(Tenant, uuid.UUID(tenant_id))
        if tenant is None or not (knowledge := await build_knowledge(db, tenant.id)):
            sys.exit("No such tenant, or it has no shop info.")
        print(f"{tenant.name}, {settings.llm_model}, {len(questions)} questions")
        for q in questions:
            raw.clear()
            reply = await preview_reply(db, tenant, q) or ""
            found = flags(raw, reply, knowledge + q)
            bad += bool(found)
            print(f"\n> {q}\n{reply}" + (f"\n  !! {', '.join(found)}" if found else ""))
    print(f"\n{bad} of {len(questions)} flagged")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
