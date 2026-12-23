"""Conversation funnels: how the bot leads a chat to a result, per kind of business (models/funnel.py).

A funnel is data: its steps go into the prompt, its fields say what the hidden label holds, its triggers say what
runs once the customer confirms. The bot keeps no step counter: each reply, the model reads the chat against the
steps. Code only acts on the labels it writes:
  [summary: ...]  with the summary: replaced by the order total, worked out here from the website menu
  [<label>: ...]  once they confirm: saved as a funnel_submission, then the triggers run
Its checks run before each reply: opening_hours keeps a restaurant from taking orders while it is closed. Before
them, for every funnel, the owner's own "we are closed" switch (tenants.close_conditions) with the owner's message.
Its rules (checks of type "rule", services/rules.py) are its behaviour: what the bot must not ask again, what a
reply asking it anyway loses, what to tell the model; they come from the funnel's .md file (services/funnel_md.py).

A tenant gets the funnel super admin chose, else the one named by its business type, else DEFAULT, the built-in
order steps (for_tenant).
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.funnel import Funnel, FunnelSubmission
from app.models.order_integration import OrderIntegration
from app.models.sales_lead import SalesLead
from app.models.social_account import SocialAccount
from app.models.tenant import Tenant
from app.services import hours, kitchen, rules
from app.services.auto_reply import ORDER_FIELDS, ORDER_STEPS, funnel_block, split_label
from app.services.leads import save_order
from app.services.notifications import create_notification

log = logging.getLogger(__name__)

# save_order: onto the customer's sales lead (the Orders screen) and ping staff. notify: only ping staff.
# website_post: into the business's own order system (kitchen.py), when it has one set to auto-send.
# save_enquiry: save_order for a funnel without items (a student, a booking): the same screen, its fields as one text.
TRIGGERS = ("save_order", "save_enquiry", "notify", "website_post")
# opening_hours: closed (hours read from Shop Info, services/hours.py) -> no orders; its "message" says when it opens.
# rule: a behaviour rule (services/rules.py). tool: from the .md file's tools: list (funnel_md.TOOL_WHEN).
CHECKS = ("opening_hours", "rule", "tool")
# The same fields confirmed again in the same chat within this window is the bot re-stating the order, not a
# new one. ponytail: time-based; an identical second order inside 3 hours of the first is not sent again.
REPEAT_WINDOW = timedelta(hours=3)

DEFAULT = SimpleNamespace(  # a Funnel's shape, never stored
    key="general", version=0, name="General (orders and bookings)", label="order", steps=ORDER_STEPS,
    fields=list(ORDER_FIELDS), triggers=["save_order", "website_post"], checks=list(rules.DEFAULT_RULES), active=True,
)

_SUMMARY = re.compile(r"[ \t]*\[\s*summary\s*:[^\]]*\]", re.IGNORECASE)


async def for_tenant(db: AsyncSession, tenant: Tenant) -> Funnel:
    """The funnel super admin chose for the tenant; else the live funnel whose key is a word of its business type
    ("Restaurant & Bar" -> restaurant); else DEFAULT.
    ponytail: whole-word match on the key only ("Cafe" gets DEFAULT); add aliases if owners write other words."""
    live = select(Funnel).where(Funnel.active.is_(True))
    if tenant.funnel_key:
        funnel = (await db.execute(live.where(Funnel.key == tenant.funnel_key))).scalar_one_or_none()
        if funnel is None:
            log.warning("tenant %s uses funnel %r, which has no active version: default steps", tenant.id, tenant.funnel_key)
        return funnel or DEFAULT
    words = re.findall(r"[a-z0-9_]+", (tenant.business_type or "").lower())
    if not words:
        return DEFAULT
    funnel = (await db.execute(live.where(Funnel.key.in_(words)).order_by(Funnel.key).limit(1))).scalar_one_or_none()
    return funnel or DEFAULT


def prompt_block(funnel: Funnel) -> str:
    return funnel_block(funnel.steps, funnel.label, funnel.fields)


async def returning_customer_check(db: AsyncSession, customer: Customer) -> str:
    """Has this customer confirmed an order (or enquiry) before? If so, a note for the model with their name,
    newest phone, last delivery place and how many they confirmed; "" for a new customer. What the bot does with
    it (greet by name, don't ask again) is written in the funnel's steps.
    ponytail: one customer per channel account (Instagram and WhatsApp count as two); cancelled orders count."""
    last = (await db.execute(
        select(FunnelSubmission.fields, func.count().over())
        .where(FunnelSubmission.tenant_id == customer.tenant_id, FunnelSubmission.customer_id == customer.id)
        .order_by(FunnelSubmission.created_at.desc())
        .limit(1)
    )).first()
    lead = (await db.execute(
        select(SalesLead.meta, SalesLead.phone)
        .where(SalesLead.tenant_id == customer.tenant_id, SalesLead.customer_id == customer.id)
    )).first()
    order = ((lead.meta or {}).get("order") if lead else None) or {}  # orders from before funnels are only here
    if not (last or order):
        return ""
    fields = {**order, **(last[0] if last else {})}
    place = fields.get("address") or ""
    if re.search(r"\bpick ?up\b|place not given", place, re.IGNORECASE):
        place = ""
    known = [("name", fields.get("name")), ("phone", (lead.phone if lead else None) or fields.get("phone")),
             ("last delivery place", place), ("confirmed before", last[1] if last else None)]
    # the customer's own words going into a note: one line, no quotes, short
    details = ", ".join(f'{k} "{" ".join(str(v).split()).replace(chr(34), chr(39))[:120]}"' for k, v in known if v)
    return (f"{rules.NOTE}returning_customer_check: this is a returning customer. Saved from before: {details}. "
            "Anything they say now replaces it.")


# The lookups a funnel's .md may list under tools: with when: chat_start. Each gives a note for the prompt, or "".
# The code runs them, not the model, before every reply: a customer may reorder minutes after the last order.
TOOLS = {"returning_customer_check": returning_customer_check}


def has_tool(funnel: Funnel, name: str) -> bool:
    return any(c.get("type") == "tool" and c.get("name") == name for c in funnel.checks)


async def run_tools(db: AsyncSession, funnel: Funnel, customer: Customer) -> list[str]:
    return [note for name in TOOLS if has_tool(funnel, name) and (note := await TOOLS[name](db, customer))]


_GREETING = r"(?:hi+|hello+|hey+|namaste|namaskar|good (?:morning|afternoon|evening)|नमस्ते|नमस्कार)"
_THEY_GREET = re.compile(rf"^\W*{_GREETING}(?!\w)", re.IGNORECASE)
# only the greeting word and its punctuation: "Hello, we are closed." keeps "we are closed."
_REPLY_GREETS = re.compile(rf"^\s*{_GREETING}(?:\s+(?:there|ji|hajur))?\s*[!,.।]+\s*", re.IGNORECASE)


def greet_by_name(reply: str, user_text: str, tool_notes: list[str]) -> str:
    """A returning customer who says hello is answered by name. Done here because the model, given the name,
    still answered a real "hi" with "Namaste! How can I help you today?".
    ponytail: only when they greet; an order sent without a hello is greeted only if the model does it."""
    # the name as returning_customer_check wrote it into its note (quotes inside it were already replaced)
    found = next((m for n in tool_notes if (m := re.search(r'returning_customer_check: .*?name "([^"]+)"', n))), None)
    if not (found and reply and _THEY_GREET.match(user_text)):
        return reply
    name = found.group(1)
    if name.split()[0].casefold() in reply.casefold():
        return reply
    return f"Namaste {name} ji! {_REPLY_GREETS.sub('', reply, count=1)}".strip()


async def closed_message(db: AsyncSession, tenant: Tenant, funnel: Funnel, knowledge: str) -> str | None:
    """What to tell a customer who wants to order now (the business is closed), or None. The owner's closed
    switch first (every funnel, the owner's message), then the funnel's own checks."""
    manual = hours.close_conditions_message(tenant.close_conditions)
    if manual:
        return manual
    for check in funnel.checks:
        if check.get("type") == "opening_hours":
            table = await hours.for_tenant(db, tenant, knowledge)
            message = hours.closed_message(table, check.get("message") or hours.DEFAULT_MESSAGE)
            if message:
                return message
    return None


CONFIRM = "Yo order thik cha? Kei special request bhaye (jastai piro kam, chado chahiyo) pani bhannuhola."
THANKS = "Dhanyabad! Tapai ko order paayau. Order confirm garna hamro team le chadai call garnecha."
THANKS_OTHER = "Dhanyabad! Hamro team le chadai samparka garnecha."
# A delivery place not in the website's delivery areas: the order is still taken and sent, staff call about it.
UNLISTED_AREA = ("Yo thau hamro delivery area ko list ma chhaina, tesaile yesko delivery charge ahile thaha chhaina. "
                 "Order confirm garepachi hamro staff le thau ra delivery charge bare chadai call garnecha.")
UNLISTED_THANKS = "Tapai ko thau hamro delivery list ma chhaina, tara hamro staff le thau ko detail ko lagi chadai call garnecha."


def order_summary(draft: dict, integ: OrderIntegration | None) -> str:
    """The order summary the customer confirms, always in one layout (the model only writes the label). With the
    business's website menu: each line priced from it, the delivery charge and the total, the way the website will
    charge it; a line that doesn't match is shown and asked about, never dropped, and then no total. A place not in
    the delivery areas is taken as written: the total is the food only, and staff call about the place and charge."""
    pickup = bool(re.search(r"\bpick ?up\b", draft["address"], re.IGNORECASE))
    out, problems, unlisted = ["Tapai ko order:"], [], False
    if integ is None:
        out += [t.strip() for t in re.split(r"[,;\n]", draft["items"]) if t.strip()]
        out.append("Pick up" if pickup else "Delivery")
    else:
        p, by_id = kitchen.plan(draft, integ), {x["_id"]: x for x in integ.catalog}
        for line in p["lines"]:
            item = by_id.get(line["product_id"])
            out.append(f"{line['quantity']} x {item['name'].strip()} - Rs {item['price']}" if item
                       else f"{line['text']} - menu ma bhetiyena")
            if item is None:
                problems.append(f'"{line["text"]}" menu ma bhetiyena. Kun item bhannu bhayeko ho?')
        if pickup:
            out.append("Pick up (cafe bata)")
        elif p["location"] is not None:
            loc = next(a for a in integ.locations if a["address"] == p["location"])
            out.append(f"Delivery: {loc['address'].title()} (Rs {loc['rate']})")
        else:
            unlisted = True
            out.append("Delivery: delivery charge staff le call garera bhannuhunecha")
        if not problems:
            picks = [(x["product_id"], x["quantity"]) for x in p["lines"]]
            lines, loc = kitchen.resolve(integ, picks, p["location"] or draft["address"], allow_unlisted=True)
            total = kitchen.quote(lines, loc)["total"]
            out.append(f"Total: Rs {total} + delivery charge" if unlisted else f"Total: Rs {total}")
    out += ["", *(f"{label}: {draft[k]}" for k, label in (("name", "Naam"), ("phone", "Phone")) if draft.get(k))]
    if not pickup:
        out.append(f"Address: {draft['address']}")
    if draft.get("requests"):
        out.append(f"Special request: {draft['requests']}")
    return "\n".join([*out, "", *(problems or ([UNLISTED_AREA, CONFIRM] if unlisted else [CONFIRM]))])


def plain_summary(funnel: Funnel, draft: dict) -> str:
    """Any other funnel's summary: one "Field: value" line each, then the question."""
    lines = [f"{f['label'].split(',')[0].strip().capitalize()}: {draft[f['key']]}" for f in funnel.fields if f["key"] in draft]
    return "\n".join([*lines, "", "Yo thik cha?"])


async def finish_reply(
    db: AsyncSession, tenant_id, funnel: Funnel, reply: str, closed: str | None = None
) -> tuple[str, dict | None]:
    """The model's reply -> (text for the customer, the fields it collected or None). A complete summary label
    becomes the whole reply, written here (order_summary / plain_summary) so it reads the same every time; an
    incomplete one is just removed. The confirmed label is taken out.
    closed: a check failed (closed_message): a summary or an order the model wrote anyway becomes that message, and
    nothing is collected (a question for order details is the funnel's shop_closed rule: rules.finish)."""
    m = _SUMMARY.search(reply)
    if closed and (m or split_label(reply, funnel.label, funnel.fields)[1]):
        return closed, None
    if m:
        _, draft = split_label(m.group(0).strip(), "summary", funnel.fields)
        if draft is None:
            reply = re.sub(r"\n{3,}", "\n\n", _SUMMARY.sub("", reply)).strip()
        elif {"items", "address"} <= draft.keys():
            integ = await db.get(OrderIntegration, tenant_id) if "website_post" in funnel.triggers else None
            reply = order_summary(draft, integ if integ is not None and integ.catalog else None)
        else:
            reply = plain_summary(funnel, draft)
    text, collected = split_label(reply, funnel.label, funnel.fields)
    if collected:  # written here like the summary: the model sometimes writes only the label, and the customer got nothing
        text = THANKS if funnel.label == "order" else THANKS_OTHER
        if collected.get("requests"):
            text += " Tapai ko special request pani team lai pathayau."
        if funnel.label == "order" and collected.get("address") and "website_post" in funnel.triggers:
            integ = await db.get(OrderIntegration, tenant_id)
            if integ is not None and kitchen.unlisted(collected["address"], integ.locations or []):
                text += " " + UNLISTED_THANKS
    return text, collected


async def record(
    db: AsyncSession, *, funnel: Funnel, account: SocialAccount, convo: Conversation, customer: Customer, fields: dict
) -> FunnelSubmission | None:
    """Save what the customer confirmed and run the save_order / notify triggers (website_post runs after the
    commit: reply_pipeline). None when it repeats this chat's last submission (the bot re-stating it). Adds, never commits."""
    last = (
        await db.execute(
            select(FunnelSubmission)
            .where(FunnelSubmission.conversation_id == convo.id)
            .order_by(FunnelSubmission.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if last is not None and last.fields == fields and datetime.now(timezone.utc) - last.created_at < REPEAT_WINDOW:
        return None
    sub = FunnelSubmission(
        tenant_id=account.tenant_id, conversation_id=convo.id, customer_id=customer.id,
        funnel_key=funnel.key, funnel_version=funnel.version, fields=fields, result={},
    )
    db.add(sub)
    if "save_order" in funnel.triggers and {"name", "phone", "items"} <= fields.keys():
        lead = await save_order(db, account=account, convo=convo, customer=customer, order=fields)
        await db.flush()
        sub.lead_id = lead.id
    elif "save_enquiry" in funnel.triggers and {"name", "phone"} <= fields.keys():
        text = "; ".join(f"{f['label'].split(',')[0].strip()}: {fields[f['key']]}" for f in funnel.fields
                         if f["key"] in fields and f["key"] not in ("name", "phone"))
        lead = await save_order(db, account=account, convo=convo, customer=customer, label=funnel.label,
                                order={"name": fields["name"], "phone": fields["phone"], "address": "", "items": text})
        await db.flush()
        sub.lead_id = lead.id
    if "notify" in funnel.triggers:
        who = fields.get("name") or customer.name or "A customer"
        await create_notification(
            db, event="funnel_submitted", tenant_id=account.tenant_id, source_table="conversations", entity_id=convo.id,
            subject=f"New {funnel.label} from {who}",
            message="; ".join(f"{f['key']}: {fields[f['key']]}" for f in funnel.fields if f["key"] in fields),
            payload={"conversation_id": str(convo.id), "customer_id": str(customer.id)},
        )
    await db.flush()
    return sub
