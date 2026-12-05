"""Inbox schemas: conversation list, message list, reply."""
import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class ConversationOut(BaseModel):
    id: uuid.UUID
    channel: str
    status: str
    mode: str
    needs_attention: bool = False  # a handover to a person is open and nobody has replied since
    last_message_at: Optional[datetime] = None
    customer_id: uuid.UUID
    customer_name: Optional[str] = None
    customer_username: Optional[str] = None
    lead_phone: Optional[str] = None  # the number the customer gave in chat (a sales lead exists)
    lead_order: Optional[dict] = None  # {name, phone, address, items}: the order the bot collected, if any
    lead_status: Optional[str] = None  # new | confirmed | cancelled
    campaign_name: Optional[str] = None  # the campaign their ad is mapped to
    ad_title: Optional[str] = None  # the ad / ref they came from, mapped or not
    ad_kind: Optional[str] = None  # "ad" or "ref": how they reached us
    ad_code: Optional[str] = None  # the reference code itself: Meta's ad id, or the ref code


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sender_type: str
    message_type: str
    content: Optional[str] = None
    media_url: Optional[str] = None
    ai_generated: bool
    created_at: datetime
    sender_name: Optional[str] = None  # the staff member who sent it (agent messages only)
    human_agent: bool = False


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)  # Instagram text DM cap
