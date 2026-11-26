import json
import os
import secrets
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from outboxer.db import get_db
from outboxer.models import Delivery, DeliveryAttempt, DeliveryStatus, Endpoint, Event, Tenant, gen_id
from outboxer.schemas import (
    DeliveryAttemptResponse,
    DeliveryResponse,
    EndpointCreate,
    EndpointResponse,
    EventCreate,
    EventResponse,
    ReplayRequest,
    TenantCreate,
    TenantResponse,
)
from outboxer.security import hash_api_key, is_safe_webhook_url

api_router = APIRouter(prefix="/v1")


async def authenticate_tenant(
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
) -> Tenant:
    raw_key = None
    if authorization and authorization.startswith("Bearer "):
        raw_key = authorization.split("Bearer ", 1)[1].strip()
    elif x_api_key:
        raw_key = x_api_key.strip()

    if not raw_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing API key in Authorization: Bearer <key> or X-API-Key header",
        )

    key_hash = hash_api_key(raw_key)
    result = await db.execute(select(Tenant).where(Tenant.api_key_hash == key_hash))
    tenant = result.scalar_one_or_none()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )
    return tenant


# Tenant registration / provisioning (no auth required for demo/setup)
@api_router.post("/tenants", response_model=TenantResponse, status_code=status.HTTP_201_CREATED)
async def create_tenant(payload: TenantCreate, db: AsyncSession = Depends(get_db)):
    raw_key = f"obk_live_{secrets.token_urlsafe(24)}"
    key_hash = hash_api_key(raw_key)

    tenant = Tenant(
        name=payload.name,
        api_key_hash=key_hash,
        rate_limit_per_minute=payload.rate_limit_per_minute,
    )
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)

    return TenantResponse(
        id=tenant.id,
        name=tenant.name,
        api_key=raw_key,
        rate_limit_per_minute=tenant.rate_limit_per_minute,
        created_at=tenant.created_at,
    )


# Endpoints CRUD
@api_router.post("/endpoints", response_model=EndpointResponse, status_code=status.HTTP_201_CREATED)
async def create_endpoint(
    req: Request,
    payload: EndpointCreate,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    allow_private = getattr(req.app.state, "allow_private_hosts", False) or (
        os.getenv("OUTBOXER_ALLOW_PRIVATE_HOSTS", "false").lower() in ("1", "true", "yes")
    )
    is_safe, reason = is_safe_webhook_url(payload.url, allow_private=allow_private)
    if not is_safe:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"SSRF Check Failed: {reason}")

    secret = payload.secret or f"whsec_{secrets.token_hex(24)}"
    endpoint = Endpoint(
        tenant_id=tenant.id,
        url=payload.url,
        secret=secret,
        event_types=payload.event_types,
        max_concurrency=payload.max_concurrency,
        rate_limit_per_second=payload.rate_limit_per_second,
    )
    db.add(endpoint)
    await db.commit()
    await db.refresh(endpoint)
    return endpoint


@api_router.get("/endpoints", response_model=List[EndpointResponse])
async def list_endpoints(
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Endpoint).where(Endpoint.tenant_id == tenant.id))
    return result.scalars().all()


@api_router.delete("/endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_endpoint(
    endpoint_id: str,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.tenant_id == tenant.id)
    )
    endpoint = result.scalar_one_or_none()
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")
    await db.delete(endpoint)
    await db.commit()


# Event Ingestion with Transactional Outbox
@api_router.post("/events", response_model=EventResponse, status_code=status.HTTP_202_ACCEPTED)
async def publish_event(
    payload: EventCreate,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    # Check payload size (e.g. max 512KB)
    payload_str = json.dumps(payload.payload)
    if len(payload_str.encode("utf-8")) > 512 * 1024:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Payload exceeds 512KB")

    # Idempotency check: if idempotency_key is given and exists, return the existing event
    if payload.idempotency_key:
        stmt = select(Event).where(
            Event.tenant_id == tenant.id,
            Event.idempotency_key == payload.idempotency_key,
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        if existing:
            return EventResponse(
                id=existing.id,
                tenant_id=existing.tenant_id,
                event_type=existing.event_type,
                idempotency_key=existing.idempotency_key,
                payload=existing.payload,
                created_at=existing.created_at,
                deliveries_scheduled=0,
            )

    # Find matching active endpoints for this event type
    ep_stmt = select(Endpoint).where(
        Endpoint.tenant_id == tenant.id,
        Endpoint.is_active == True,
    )
    endpoints = (await db.execute(ep_stmt)).scalars().all()

    matching_endpoints = [
        ep for ep in endpoints
        if "*" in ep.event_types or payload.event_type in ep.event_types
    ]

    event = Event(
        id=gen_id("evt"),
        tenant_id=tenant.id,
        event_type=payload.event_type,
        idempotency_key=payload.idempotency_key,
        payload=payload.payload,
    )
    db.add(event)

    # Transactional Outbox: create pending deliveries in the EXACT same transaction
    deliveries_created = 0
    now = datetime.now(timezone.utc)
    for ep in matching_endpoints:
        delivery = Delivery(
            tenant_id=tenant.id,
            event_id=event.id,
            endpoint_id=ep.id,
            status=DeliveryStatus.PENDING,
            next_attempt_at=now,
        )
        db.add(delivery)
        deliveries_created += 1

    await db.commit()
    await db.refresh(event)

    return EventResponse(
        id=event.id,
        tenant_id=event.id,
        event_type=event.event_type,
        idempotency_key=event.idempotency_key,
        payload=event.payload,
        created_at=event.created_at,
        deliveries_scheduled=deliveries_created,
    )


@api_router.get("/events/{event_id}", response_model=EventResponse)
async def get_event(
    event_id: str,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Event).where(Event.id == event_id, Event.tenant_id == tenant.id)
    event = (await db.execute(stmt)).scalar_one_or_none()
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return event


# Deliveries Inspection & Replay
@api_router.get("/deliveries", response_model=List[DeliveryResponse])
async def list_deliveries(
    status_filter: Optional[str] = Query(None, alias="status"),
    event_id: Optional[str] = None,
    endpoint_id: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Delivery).where(Delivery.tenant_id == tenant.id)
    if status_filter:
        stmt = stmt.where(Delivery.status == status_filter)
    if event_id:
        stmt = stmt.where(Delivery.event_id == event_id)
    if endpoint_id:
        stmt = stmt.where(Delivery.endpoint_id == endpoint_id)

    stmt = stmt.order_by(Delivery.created_at.desc()).limit(min(limit, 100)).offset(offset)
    results = (await db.execute(stmt)).scalars().all()
    return results


@api_router.get("/deliveries/{delivery_id}", response_model=DeliveryResponse)
async def get_delivery(
    delivery_id: str,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Delivery).where(Delivery.id == delivery_id, Delivery.tenant_id == tenant.id)
    delivery = (await db.execute(stmt)).scalar_one_or_none()
    if not delivery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found")
    return delivery


@api_router.get("/deliveries/{delivery_id}/attempts", response_model=List[DeliveryAttemptResponse])
async def get_delivery_attempts(
    delivery_id: str,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    # Verify delivery ownership
    deliv_stmt = select(Delivery).where(Delivery.id == delivery_id, Delivery.tenant_id == tenant.id)
    delivery = (await db.execute(deliv_stmt)).scalar_one_or_none()
    if not delivery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found")

    stmt = select(DeliveryAttempt).where(DeliveryAttempt.delivery_id == delivery_id).order_by(DeliveryAttempt.attempt_number.asc())
    attempts = (await db.execute(stmt)).scalars().all()
    return attempts


@api_router.post("/deliveries/{delivery_id}/replay", response_model=DeliveryResponse)
async def replay_delivery(
    delivery_id: str,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Delivery).where(Delivery.id == delivery_id, Delivery.tenant_id == tenant.id)
    old_delivery = (await db.execute(stmt)).scalar_one_or_none()
    if not old_delivery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found")

    # Prevent unlimited nested replay cascades: link back to parent or original
    original_id = old_delivery.replay_of or old_delivery.id

    new_delivery = Delivery(
        tenant_id=tenant.id,
        event_id=old_delivery.event_id,
        endpoint_id=old_delivery.endpoint_id,
        status=DeliveryStatus.PENDING,
        attempt_count=0,
        max_attempts=old_delivery.max_attempts,
        next_attempt_at=datetime.now(timezone.utc),
        replay_of=original_id,
    )
    db.add(new_delivery)
    await db.commit()
    await db.refresh(new_delivery)
    return new_delivery


@api_router.post("/replay-batch")
async def replay_batch(
    payload: ReplayRequest,
    tenant: Tenant = Depends(authenticate_tenant),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Delivery).where(
        Delivery.tenant_id == tenant.id,
        Delivery.status.in_([DeliveryStatus.DEAD_LETTER, DeliveryStatus.FAILED]),
    )
    if payload.endpoint_id:
        stmt = stmt.where(Delivery.endpoint_id == payload.endpoint_id)
    if payload.since:
        stmt = stmt.where(Delivery.created_at >= payload.since)

    # Bound batch replay to 500 items max to prevent resource exhaustion
    stmt = stmt.limit(500)
    failed_deliveries = (await db.execute(stmt)).scalars().all()

    now = datetime.now(timezone.utc)
    replayed = 0
    for old in failed_deliveries:
        orig = old.replay_of or old.id
        new_deliv = Delivery(
            tenant_id=tenant.id,
            event_id=old.event_id,
            endpoint_id=old.endpoint_id,
            status=DeliveryStatus.PENDING,
            attempt_count=0,
            max_attempts=old.max_attempts,
            next_attempt_at=now,
            replay_of=orig,
        )
        db.add(new_deliv)
        replayed += 1

    await db.commit()
    return {"message": f"Successfully scheduled {replayed} deliveries for replay", "replayed_count": replayed}
