import asyncio
import json
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from outboxer.db import async_session_factory, engine
from outboxer.models import Delivery, DeliveryAttempt, DeliveryStatus, Endpoint, Event
from outboxer.security import generate_signature, is_safe_webhook_url

logger = logging.getLogger("outboxer.dispatcher")


class Dispatcher:
    """
    Concurrent asynchronous webhook delivery dispatcher.
    Features:
    - Lease-based row claiming with worker fencing (compatible across SQLite and Postgres)
    - Per-endpoint concurrency limiting
    - Exponential backoff with full jitter
    - Response status code classification (2xx success, 429 Retry-After, 5xx retry, 4xx fatal)
    - SSRF destination re-check before dispatching
    - Durable DeliveryAttempt audit logging
    """

    def __init__(
        self,
        worker_id: str = "worker-1",
        poll_interval: float = 0.5,
        batch_size: int = 50,
        max_concurrency: int = 20,
        lease_seconds: int = 30,
        allow_private_hosts: bool = False,
    ):
        self.worker_id = worker_id
        self.poll_interval = poll_interval
        self.batch_size = batch_size
        self.lease_seconds = lease_seconds
        self.allow_private_hosts = allow_private_hosts
        self.semaphore = asyncio.Semaphore(max_concurrency)
        self.endpoint_locks: Dict[str, asyncio.Semaphore] = {}
        self.running = False
        self._task: Optional[asyncio.Task] = None

    def calculate_backoff(self, attempt_count: int, retry_after_header: Optional[str] = None) -> int:
        if retry_after_header:
            try:
                seconds = int(retry_after_header)
                if 0 <= seconds <= 3600:
                    return seconds
            except ValueError:
                pass

        # Exponential backoff: base 2s, factor 2^attempt, max 300s, with full jitter
        base_delay = min(300, 2 * (2 ** max(0, attempt_count - 1)))
        return random.randint(1, base_delay)

    async def claim_batch(self, session: AsyncSession) -> list[str]:
        now = datetime.now(timezone.utc)
        lease_expiration = now + timedelta(seconds=self.lease_seconds)

        is_postgres = "postgresql" in str(engine.url)

        if is_postgres:
            # PostgreSQL: Atomic SELECT ... FOR UPDATE SKIP LOCKED
            stmt = (
                select(Delivery.id)
                .where(
                    Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.PROCESSING]),
                    Delivery.next_attempt_at <= now,
                    (Delivery.locked_until == None) | (Delivery.locked_until <= now),
                )
                .order_by(Delivery.next_attempt_at.asc())
                .limit(self.batch_size)
                .with_for_update(skip_locked=True)
            )
            result = await session.execute(stmt)
            claimed_ids = [row[0] for row in result.all()]

            if claimed_ids:
                upd = (
                    update(Delivery)
                    .where(Delivery.id.in_(claimed_ids))
                    .values(
                        status=DeliveryStatus.PROCESSING,
                        locked_until=lease_expiration,
                        locked_by=self.worker_id,
                    )
                )
                await session.execute(upd)
                await session.commit()
            return claimed_ids
        else:
            # SQLite / Generic: Select candidates then conditionally update
            stmt = (
                select(Delivery.id)
                .where(
                    Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.PROCESSING]),
                    Delivery.next_attempt_at <= now,
                    (Delivery.locked_until == None) | (Delivery.locked_until <= now),
                )
                .order_by(Delivery.next_attempt_at.asc())
                .limit(self.batch_size)
            )
            result = await session.execute(stmt)
            candidate_ids = [row[0] for row in result.all()]

            claimed_ids = []
            for d_id in candidate_ids:
                upd = (
                    update(Delivery)
                    .where(
                        Delivery.id == d_id,
                        (Delivery.locked_until == None) | (Delivery.locked_until <= now),
                    )
                    .values(
                        status=DeliveryStatus.PROCESSING,
                        locked_until=lease_expiration,
                        locked_by=self.worker_id,
                    )
                )
                res = await session.execute(upd)
                if res.rowcount > 0:
                    claimed_ids.append(d_id)

            await session.commit()
            return claimed_ids

    async def execute_delivery(self, delivery_id: str, client: httpx.AsyncClient):
        async with self.semaphore:
            async with async_session_factory() as session:
                deliv_stmt = select(Delivery, Event, Endpoint).join(
                    Event, Delivery.event_id == Event.id
                ).join(
                    Endpoint, Delivery.endpoint_id == Endpoint.id
                ).where(Delivery.id == delivery_id)

                row = (await session.execute(deliv_stmt)).first()
                if not row:
                    return
                delivery, event, endpoint = row

                # Check SSRF safety
                safe, reason = is_safe_webhook_url(endpoint.url, allow_private=self.allow_private_hosts)
                if not safe:
                    attempt_record = DeliveryAttempt(
                        delivery_id=delivery.id,
                        attempt_number=delivery.attempt_count + 1,
                        status_code=None,
                        latency_ms=0,
                        error_message=f"SSRF violation: {reason}",
                    )
                    session.add(attempt_record)
                    delivery.status = DeliveryStatus.FAILED
                    delivery.last_error = f"SSRF blocked: {reason}"
                    delivery.locked_until = None
                    delivery.locked_by = None
                    await session.commit()
                    return

                # Prepare payload and headers
                payload_bytes = json.dumps(event.payload, separators=(",", ":")).encode("utf-8")
                timestamp = int(time.time())
                sig_header = generate_signature(endpoint.secret, timestamp, payload_bytes)

                headers = {
                    "Content-Type": "application/json",
                    "User-Agent": "outboxer/1.0",
                    "X-Outboxer-Event-ID": event.id,
                    "X-Outboxer-Delivery-ID": delivery.id,
                    "X-Outboxer-Signature": sig_header,
                }

                # Endpoint concurrency limit guard
                ep_lock = self.endpoint_locks.setdefault(
                    endpoint.id, asyncio.Semaphore(endpoint.max_concurrency)
                )

                attempt_num = delivery.attempt_count + 1
                start_time = time.monotonic()
                status_code: Optional[int] = None
                error_msg: Optional[str] = None
                response_text: Optional[str] = None
                retry_after_hdr: Optional[str] = None

                async with ep_lock:
                    try:
                        # Follow redirects safely: disable automatic 3xx redirect following
                        resp = await client.post(
                            endpoint.url,
                            content=payload_bytes,
                            headers=headers,
                            timeout=httpx.Timeout(10.0, connect=5.0),
                            follow_redirects=False,
                        )
                        status_code = resp.status_code
                        response_text = resp.text[:1024]
                        retry_after_hdr = resp.headers.get("Retry-After")
                    except httpx.TimeoutException:
                        error_msg = "Request timed out"
                    except httpx.ConnectError as ce:
                        error_msg = f"Connection failed: {ce}"
                    except Exception as ex:
                        error_msg = f"Delivery network error: {type(ex).__name__} - {str(ex)}"

                latency_ms = int((time.monotonic() - start_time) * 1000)

                attempt = DeliveryAttempt(
                    delivery_id=delivery.id,
                    attempt_number=attempt_num,
                    status_code=status_code,
                    latency_ms=latency_ms,
                    error_message=error_msg,
                    response_body=response_text,
                )
                session.add(attempt)

                delivery.attempt_count = attempt_num
                now = datetime.now(timezone.utc)

                # Status code classification
                if status_code and 200 <= status_code < 300:
                    delivery.status = DeliveryStatus.SUCCESS
                    delivery.last_error = None
                    delivery.locked_until = None
                    delivery.locked_by = None
                elif status_code and 400 <= status_code < 500 and status_code != 429:
                    # Non-retriable client error (bad request, unauthorized, etc.)
                    delivery.status = DeliveryStatus.FAILED
                    delivery.last_error = f"HTTP {status_code}: non-retriable client error"
                    delivery.locked_until = None
                    delivery.locked_by = None
                else:
                    # Retriable: 5xx, 429, timeouts, connection refused
                    if attempt_num >= delivery.max_attempts:
                        delivery.status = DeliveryStatus.DEAD_LETTER
                        delivery.last_error = error_msg or f"HTTP {status_code}: max retries exceeded"
                        delivery.locked_until = None
                        delivery.locked_by = None
                    else:
                        delay = self.calculate_backoff(attempt_num, retry_after_hdr)
                        delivery.status = DeliveryStatus.PENDING
                        delivery.next_attempt_at = now + timedelta(seconds=delay)
                        delivery.last_error = error_msg or f"HTTP {status_code}"
                        delivery.locked_until = None
                        delivery.locked_by = None

                await session.commit()

    async def run(self):
        self.running = True
        limits = httpx.Limits(max_keepalive_connections=50, max_connections=100)
        async with httpx.AsyncClient(limits=limits) as client:
            while self.running:
                try:
                    async with async_session_factory() as session:
                        claimed_ids = await self.claim_batch(session)

                    if claimed_ids:
                        tasks = [self.execute_delivery(d_id, client) for d_id in claimed_ids]
                        await asyncio.gather(*tasks, return_exceptions=True)
                    else:
                        await asyncio.sleep(self.poll_interval)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.error(f"Dispatcher loop error: {e}", exc_info=True)
                    await asyncio.sleep(self.poll_interval)

    def start(self):
        if not self.running:
            self._task = asyncio.create_task(self.run())

    async def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
