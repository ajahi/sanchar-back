"""payments — a shop paying Sanchar for a plan through connectIPS (services/connectips.py). One row per attempt:
txn_id is what NCHL sees, and is new for every attempt (NCHL refuses a repeated one)."""
import uuid
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPKMixin


class Payment(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "payments"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    txn_id: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    plan: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_paisa: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="pending", nullable=False)  # pending/success/failed
    result: Mapped[Optional[dict]] = mapped_column(JSONB)  # NCHL's validatetxn answer, as received
