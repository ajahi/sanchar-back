"""funnels/consultancy.md: it passes the deploy's checks, and a student's chat ends as an enquiry staff can see
(LLM and channel faked).

    python -m pytest tests/test_consultancy.py
"""
import asyncio
import uuid
from pathlib import Path

from sqlalchemy import select

from app.api.v1.admin import FunnelFile, FunnelIn, funnel_from_md
from app.core.security import encrypt_token
from app.db.session import async_session_factory
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.funnel import Funnel, FunnelSubmission
from app.models.knowledge import KnowledgeDocument
from app.models.message import Message
from app.models.notification import Notification
from app.models.sales_lead import SalesLead
from app.models.social_account import SocialAccount
from app.models.tenant import Tenant
from app.services import funnels, reply_pipeline
from app.services.meta import instagram

MD = (Path(__file__).parents[1] / "funnels" / "consultancy.md").read_text(encoding="utf-8")
FILLED = "Sita | 9812345678 | Japan, language class | +2, GPA 3.1, 2081 | not taken yet | none | Sunday 2 pm, office | none"


def test_a_student_becomes_an_enquiry(monkeypatch) -> None:
    from scripts.sync_funnels import DEPLOY
    from app.api.v1.admin import save_funnel

    sent, script, seen = [], [], {}

    async def fake_send(token, acct, to, text):
        sent.append(text)
        return {"message_id": uuid.uuid4().hex}

    async def fake_generate(system, history, text, hint=""):
        seen["system"], seen["hint"] = system, hint
        return script.pop(0)

    monkeypatch.setattr(instagram, "send_text", fake_send)
    monkeypatch.setattr(reply_pipeline, "generate_reply", fake_generate)

    async def go() -> None:
        async with async_session_factory() as db:
            await save_funnel(FunnelIn.model_validate(await funnel_from_md(FunnelFile(markdown=MD))), DEPLOY, db)
            tenant = Tenant(name="Demo", business_type="Education Consultancy", ai_auto_reply=True)
            db.add(tenant)
            await db.flush()
            funnel = await funnels.for_tenant(db, tenant)  # picked by the business type alone
            assert isinstance(funnel, Funnel) and (funnel.key, funnel.label) == ("consultancy", "enquiry")
            assert await funnels.for_tenant(db, Tenant(name="Shop", business_type="Clothing")) is funnels.DEFAULT

            db.add(KnowledgeDocument(tenant_id=tenant.id, title="Countries", content="Japan, Australia"))
            acct = SocialAccount(tenant_id=tenant.id, platform="instagram", external_account_id=uuid.uuid4().hex,
                                 access_token_encrypted=encrypt_token("tok"))
            cust = Customer(tenant_id=tenant.id, external_user_id=uuid.uuid4().hex)
            db.add_all([acct, cust])
            await db.flush()
            convo = Conversation(tenant_id=tenant.id, customer_id=cust.id, social_account_id=acct.id, channel="instagram")
            db.add(convo)
            await db.commit()

            async def say(text, bot):
                script.append(bot)
                m = Message(conversation_id=convo.id, sender_type="customer", content=text)
                db.add(m)
                await db.commit()
                await reply_pipeline.auto_reply(db, m.id)

            await say("Japan jana man cha, ma Sita 9812345678", f"[summary: {FILLED}]")
            assert "STUDENT ENQUIRIES" in seen["system"] and "ORDERS AND BOOKINGS" not in seen["system"]
            assert "Interested in: Japan, language class" in sent[-1] and "Yo thik cha?" in sent[-1]
            assert "order" not in sent[-1].lower() and "[" not in sent[-1] and "Intake" not in sent[-1]
            assert (await db.execute(select(FunnelSubmission))).first() is None  # nothing saved before they confirm

            await say("ho", f"Dhanyabad! [enquiry: {FILLED}]")
            assert sent[-1] == funnels.THANKS_OTHER
            sub = (await db.execute(select(FunnelSubmission))).scalar_one()
            lead = (await db.execute(select(SalesLead))).scalar_one()
            assert sub.lead_id == lead.id and sub.fields["counselling"] == "Sunday 2 pm, office" and "intake" not in sub.fields
            assert (lead.phone, lead.status) == ("+9779812345678", "new")
            assert lead.meta["order"]["items"].startswith("Interested in: Japan, language class; Last study: +2, GPA 3.1, 2081")
            subjects = (await db.execute(select(Notification.subject))).scalars().all()
            assert "New enquiry from Sita" in subjects

            await say("namaste", "Namaste! Kasari sahayog garum?")  # known from now on
            assert "returning_customer_check" in seen["hint"] and "Sita" in sent[-1]

    asyncio.run(go())
