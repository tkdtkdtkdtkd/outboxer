import asyncio
import os
import pytest
from httpx import ASGITransport, AsyncClient

# Allow private hosts for local test suite
os.environ["OUTBOXER_ALLOW_PRIVATE_HOSTS"] = "true"
os.environ["OUTBOXER_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from outboxer.app import app
from outboxer.db import Base, engine
from outboxer.security import generate_signature, is_safe_webhook_url, verify_signature


@pytest.fixture(autouse=True)
async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_ssrf_protection():
    # Public valid IP
    is_safe, _ = is_safe_webhook_url("https://8.8.8.8/webhook", allow_private=False)
    assert is_safe is True

    # Localhost / Loopback rejection
    is_safe_local, _ = is_safe_webhook_url("http://127.0.0.1:8080/webhook", allow_private=False)
    assert is_safe_local is False

    is_safe_host, _ = is_safe_webhook_url("http://localhost:8000/webhook", allow_private=False)
    assert is_safe_host is False

    # Private network rejection (RFC 1918)
    is_safe_priv, _ = is_safe_webhook_url("http://192.168.1.50/webhook", allow_private=False)
    assert is_safe_priv is False

    # Non-http scheme rejection
    is_safe_file, _ = is_safe_webhook_url("file:///etc/passwd", allow_private=False)
    assert is_safe_file is False


@pytest.mark.asyncio
async def test_hmac_signature_generation_and_verification():
    secret = "whsec_super_secret_key"
    payload = b'{"event":"test","value":123}'
    timestamp = 1700000000

    sig = generate_signature(secret, timestamp, payload)
    assert sig.startswith(f"t={timestamp},v1=")

    # Verify signature validity (within tolerance)
    valid = verify_signature(secret, payload, sig, tolerance_seconds=0)
    assert valid is True

    # Tampered payload fails
    tampered_valid = verify_signature(secret, b'{"event":"test","value":124}', sig, tolerance_seconds=0)
    assert tampered_valid is False

    # Tampered secret fails
    wrong_secret_valid = verify_signature("wrong_secret", payload, sig, tolerance_seconds=0)
    assert wrong_secret_valid is False


@pytest.mark.asyncio
async def test_tenant_and_endpoint_lifecycle(client):
    # 1. Create Tenant
    resp = await client.post("/v1/tenants", json={"name": "Test Company", "rate_limit_per_minute": 100})
    assert resp.status_code == 201
    data = resp.json()
    assert "api_key" in data
    api_key = data["api_key"]

    headers = {"X-API-Key": api_key}

    # 2. Register Endpoint
    ep_resp = await client.post(
        "/v1/endpoints",
        headers=headers,
        json={
            "url": "http://127.0.0.1:9999/hook",
            "event_types": ["payment.success"],
        },
    )
    assert ep_resp.status_code == 201
    ep = ep_resp.json()
    assert ep["url"] == "http://127.0.0.1:9999/hook"
    assert "secret" in ep

    # 3. List Endpoints
    list_resp = await client.get("/v1/endpoints", headers=headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1


@pytest.mark.asyncio
async def test_event_ingestion_and_idempotency(client):
    # Setup Tenant and Endpoint
    t_res = await client.post("/v1/tenants", json={"name": "Idempotency Corp"})
    api_key = t_res.json()["api_key"]
    headers = {"X-API-Key": api_key}

    await client.post(
        "/v1/endpoints",
        headers=headers,
        json={"url": "http://127.0.0.1:9999/hook", "event_types": ["*"]},
    )

    # Ingest event with idempotency key
    ev_resp1 = await client.post(
        "/v1/events",
        headers=headers,
        json={
            "event_type": "user.signup",
            "idempotency_key": "idemp_test_key_1",
            "payload": {"user_id": "usr_100"},
        },
    )
    assert ev_resp1.status_code == 202
    ev1 = ev_resp1.json()
    assert ev1["deliveries_scheduled"] == 1

    # Ingest exact same idempotency key
    ev_resp2 = await client.post(
        "/v1/events",
        headers=headers,
        json={
            "event_type": "user.signup",
            "idempotency_key": "idemp_test_key_1",
            "payload": {"user_id": "usr_100"},
        },
    )
    assert ev_resp2.status_code == 202
    ev2 = ev_resp2.json()

    # Must return identical event id and schedule zero duplicate deliveries
    assert ev2["id"] == ev1["id"]
    assert ev2["deliveries_scheduled"] == 0


@pytest.mark.asyncio
async def test_replay_flow(client):
    # Setup Tenant and Endpoint
    t_res = await client.post("/v1/tenants", json={"name": "Replay Tenant"})
    api_key = t_res.json()["api_key"]
    headers = {"X-API-Key": api_key}

    await client.post(
        "/v1/endpoints",
        headers=headers,
        json={"url": "http://127.0.0.1:9999/hook", "event_types": ["*"]},
    )

    # Publish event
    await client.post(
        "/v1/events",
        headers=headers,
        json={"event_type": "order.failed", "payload": {"id": 1}},
    )

    # Fetch delivery
    delivs = (await client.get("/v1/deliveries", headers=headers)).json()
    assert len(delivs) == 1
    d_id = delivs[0]["id"]

    # Trigger Replay
    replay_res = await client.post(f"/v1/deliveries/{d_id}/replay", headers=headers)
    assert replay_res.status_code == 200
    new_deliv = replay_res.json()
    assert new_deliv["id"] != d_id
    assert new_deliv["status"] == "pending"

    # Total deliveries is now 2
    delivs_after = (await client.get("/v1/deliveries", headers=headers)).json()
    assert len(delivs_after) == 2


@pytest.mark.asyncio
async def test_dispatcher_delivery_success_and_audit_logging():
    from outboxer.dispatcher import Dispatcher
    from outboxer.db import async_session_factory
    from sqlalchemy import select
    from outboxer.models import Tenant, Endpoint, Event, Delivery, DeliveryAttempt, DeliveryStatus

    dispatcher = Dispatcher(allow_private_hosts=True, poll_interval=0.1)

    # Directly create records
    async with async_session_factory() as session:
        tenant = Tenant(name="Dispatcher Test Tenant", api_key_hash="hash_disp")
        session.add(tenant)
        await session.flush()

        ep = Endpoint(
            tenant_id=tenant.id,
            url="https://httpbin.org/post",  # Public echo service or mock
            secret="whsec_dispatcher_test",
            event_types=["order.paid"],
        )
        session.add(ep)
        await session.flush()

        event = Event(
            tenant_id=tenant.id,
            event_type="order.paid",
            payload={"order_id": "123", "amount": 100},
        )
        session.add(event)
        await session.flush()

        delivery = Delivery(
            tenant_id=tenant.id,
            event_id=event.id,
            endpoint_id=ep.id,
            status=DeliveryStatus.PENDING,
        )
        session.add(delivery)
        await session.commit()
        d_id = delivery.id

    # Run claim and execution step with a mock client
    import httpx
    mock_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}))
    async with httpx.AsyncClient(transport=mock_transport) as mock_http_client:
        async with async_session_factory() as session:
            claimed = await dispatcher.claim_batch(session)
            assert d_id in claimed

        await dispatcher.execute_delivery(d_id, mock_http_client)

    # Verify delivery marked SUCCESS and DeliveryAttempt recorded
    async with async_session_factory() as session:
        res = await session.execute(select(Delivery).where(Delivery.id == d_id))
        d = res.scalar_one()
        assert d.status == DeliveryStatus.SUCCESS
        assert d.attempt_count == 1

        att_res = await session.execute(select(DeliveryAttempt).where(DeliveryAttempt.delivery_id == d_id))
        attempts = att_res.scalars().all()
        assert len(attempts) == 1
        assert attempts[0].status_code == 200


@pytest.mark.asyncio
async def test_dispatcher_retry_and_dead_letter():
    from outboxer.dispatcher import Dispatcher
    from outboxer.db import async_session_factory
    from sqlalchemy import select
    from outboxer.models import Tenant, Endpoint, Event, Delivery, DeliveryAttempt, DeliveryStatus
    import httpx

    dispatcher = Dispatcher(allow_private_hosts=True)

    async with async_session_factory() as session:
        tenant = Tenant(name="Retry Tenant", api_key_hash="hash_retry")
        session.add(tenant)
        await session.flush()

        ep = Endpoint(
            tenant_id=tenant.id,
            url="http://127.0.0.1:9999/webhook",
            secret="whsec_retry_test",
            event_types=["*"],
        )
        session.add(ep)
        await session.flush()

        event = Event(
            tenant_id=tenant.id,
            event_type="test.fail",
            payload={"retry": True},
        )
        session.add(event)
        await session.flush()

        delivery = Delivery(
            tenant_id=tenant.id,
            event_id=event.id,
            endpoint_id=ep.id,
            status=DeliveryStatus.PENDING,
            attempt_count=4,  # Next attempt is 5, reaching max_attempts (5)
            max_attempts=5,
        )
        session.add(delivery)
        await session.commit()
        d_id = delivery.id

    # Execute with 500 error response
    mock_transport = httpx.MockTransport(lambda req: httpx.Response(500, text="Internal Server Error"))
    async with httpx.AsyncClient(transport=mock_transport) as mock_http_client:
        await dispatcher.execute_delivery(d_id, mock_http_client)

    async with async_session_factory() as session:
        res = await session.execute(select(Delivery).where(Delivery.id == d_id))
        d = res.scalar_one()
        # Reached max attempts, should be DEAD_LETTER
        assert d.status == DeliveryStatus.DEAD_LETTER
        assert d.attempt_count == 5

