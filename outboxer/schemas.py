from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class TenantCreate(BaseModel):
    name: str
    rate_limit_per_minute: int = 600


class TenantResponse(BaseModel):
    id: str
    name: str
    api_key: Optional[str] = None
    rate_limit_per_minute: int
    created_at: datetime


class EndpointCreate(BaseModel):
    url: str
    secret: Optional[str] = None
    event_types: List[str] = Field(default_factory=lambda: ["*"])
    max_concurrency: int = 5
    rate_limit_per_second: int = 50


class EndpointResponse(BaseModel):
    id: str
    tenant_id: str
    url: str
    secret: str
    event_types: List[str]
    is_active: bool
    max_concurrency: int
    rate_limit_per_second: int
    created_at: datetime


class EventCreate(BaseModel):
    event_type: str
    payload: Dict[str, Any]
    idempotency_key: Optional[str] = None


class EventResponse(BaseModel):
    id: str
    tenant_id: str
    event_type: str
    idempotency_key: Optional[str] = None
    payload: Dict[str, Any]
    created_at: datetime
    deliveries_scheduled: Optional[int] = None


class DeliveryResponse(BaseModel):
    id: str
    tenant_id: str
    event_id: str
    endpoint_id: str
    status: str
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class DeliveryAttemptResponse(BaseModel):
    id: str
    delivery_id: str
    attempt_number: int
    status_code: Optional[int]
    latency_ms: int
    error_message: Optional[str]
    response_body: Optional[str]
    attempted_at: datetime


class ReplayRequest(BaseModel):
    endpoint_id: Optional[str] = None
    since: Optional[datetime] = None
