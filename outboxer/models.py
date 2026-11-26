import enum
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.types import JSON

from outboxer.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def gen_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class DeliveryStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCESS = "success"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


class Tenant(Base):
    __tablename__ = "tenants"

    id = Column(String(32), primary_key=True, default=lambda: gen_id("ten"))
    name = Column(String(128), nullable=False)
    api_key_hash = Column(String(128), nullable=False, unique=True, index=True)
    rate_limit_per_minute = Column(Integer, nullable=False, default=600)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Endpoint(Base):
    __tablename__ = "endpoints"

    id = Column(String(32), primary_key=True, default=lambda: gen_id("ep"))
    tenant_id = Column(String(32), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    url = Column(String(2048), nullable=False)
    secret = Column(String(128), nullable=False)  # secret for HMAC-SHA256 signing
    event_types = Column(JSON, nullable=False, default=list)  # subscribed event types or ["*"]
    is_active = Column(Boolean, nullable=False, default=True)
    max_concurrency = Column(Integer, nullable=False, default=5)
    rate_limit_per_second = Column(Integer, nullable=False, default=50)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Event(Base):
    __tablename__ = "events"

    id = Column(String(32), primary_key=True, default=lambda: gen_id("evt"))
    tenant_id = Column(String(32), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type = Column(String(128), nullable=False, index=True)
    idempotency_key = Column(String(128), nullable=True)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        Index("ix_events_tenant_idempotency", "tenant_id", "idempotency_key", unique=True),
    )


class Delivery(Base):
    __tablename__ = "deliveries"

    id = Column(String(32), primary_key=True, default=lambda: gen_id("del"))
    tenant_id = Column(String(32), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(String(32), ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    endpoint_id = Column(String(32), ForeignKey("endpoints.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(Enum(DeliveryStatus), nullable=False, default=DeliveryStatus.PENDING, index=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    next_attempt_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    locked_until = Column(DateTime(timezone=True), nullable=True, index=True)
    locked_by = Column(String(64), nullable=True)
    last_error = Column(Text, nullable=True)
    replay_of = Column(String(32), nullable=True)  # References parent delivery ID if replayed
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        Index("ix_deliveries_polling", "status", "next_attempt_at"),
    )


class DeliveryAttempt(Base):
    __tablename__ = "delivery_attempts"

    id = Column(String(32), primary_key=True, default=lambda: gen_id("att"))
    delivery_id = Column(String(32), ForeignKey("deliveries.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_number = Column(Integer, nullable=False)
    status_code = Column(Integer, nullable=True)
    latency_ms = Column(Integer, nullable=False)
    error_message = Column(Text, nullable=True)
    response_body = Column(Text, nullable=True)  # Snippet up to 1-2KB
    attempted_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
