# outboxer

A reliable, multi-tenant webhook delivery and event management platform built in Python with **FastAPI**, **PostgreSQL / SQLite**, and asynchronous worker pools. 

`outboxer` guarantees durable event ingestion, transactional outbox atomicity, cryptographic payload signing (HMAC-SHA256), SSRF destination protection, exponential backoff retries with full jitter, dead-letter state machines, and fine-grained replay controls.

---

## 1. Problem Statement & Architecture

Firing HTTP webhooks directly inside an application request loop creates classic distributed systems failure modes:
1. **Dual-write loss**: Committing database updates and subsequently pushing to a network queue or destination risks silent event loss on sudden process crashes.
2. **Cascading slowdowns**: A slow or failing customer endpoint can tie up threads and starve other tenants.
3. **SSRF vulnerabilities**: Allowing users to configure arbitrary webhook target URLs exposes internal cloud metadata (e.g., `169.254.169.254`) and intranet services.
4. **Ambiguous timeouts**: An HTTP timeout does *not* prove non-processing by the receiver. Webhooks must adhere to **at-least-once delivery semantics** with immutable event IDs for client-side deduplication.

### High-Level Architecture

```
[ Developer / API Client ]
           │
           ▼
[ Event Ingestion API (/v1/events) ]
  • API Key Authentication
  • Idempotency Check (ON CONFLICT / Unique Index)
  • Event Validation (< 512KB payload)
           │
           │ Atomic DB Transaction (Transactional Outbox)
           ▼
┌────────────────────────────────────────────────────────┐
│ PostgreSQL / SQLite Storage Engine                    │
│   • events (durable payload store)                     │
│   • deliveries (outbox queue with lease state)         │
│   • delivery_attempts (audit logs & latency metrics)   │
└────────────────────────────────────────────────────────┘
           │
           │ Lease-based Claiming (FOR UPDATE SKIP LOCKED)
           ▼
[ Concurrent Asynchronous Dispatcher ]
  • SSRF & DNS rebinding validation
  • HMAC-SHA256 timestamped signatures (`t=<ts>,v1=<sig>`)
  • Per-endpoint concurrency limiting
  • Exponential backoff + full jitter on 429 / 5xx / timeouts
  • Response classification (2xx Success, 4xx Fatal, 5xx/429 Retry)
           │
           ▼
[ Customer Webhook Receivers ]
```

---

## 2. Key Engineering Features

- **Transactional Outbox Consistency**: Event persistence and delivery job creation happen inside a single database transaction. No broker dual-write anomalies.
- **SSRF & DNS-Rebinding Defense**: Every registered and dispatched URL is resolved to its underlying IP addresses. Private networks (RFC 1918), loopback (`127.0.0.1`), link-local (`169.254.x.x`), and multicast ranges are blocked. Automatic HTTP 3xx redirect following is disabled.
- **HMAC-SHA256 Signing**: Every delivery request carries a timestamped cryptographic signature header:
  ```http
  X-Outboxer-Signature: t=1700000000,v1=9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
  ```
  Verified via constant-time string comparison (`hmac.compare_digest`) with configurable replay tolerance.
- **Concurrency & Rate Protection**: Per-endpoint concurrency locks prevent slow endpoints from exhausting worker connection pools.
- **Audit Trails & Replay Safety**: Each execution attempt persists status codes, latencies, and error messages to `delivery_attempts`. Replays link to original delivery identifiers to prevent recursive infinite cascades.
- **Interactive Developer UI**: Built-in dashboard at `http://localhost:8000/` for provisioning tenants, inspecting delivery states, viewing latency metrics, and initiating replays.

---

## 3. Quickstart & Local Setup

### Running with Docker Compose (Recommended)
```bash
docker compose up -d
```
The API and developer dashboard will be live at `http://localhost:8000/`.

### Running Locally with Python
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run the server
uvicorn outboxer.app:app --reload --port 8000
```

---

## 4. API Specification

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/v1/tenants` | Create tenant and generate secret API key (`obk_live_...`) |
| `POST` | `/v1/endpoints` | Register target webhook URL with HMAC secret & event filters |
| `GET` | `/v1/endpoints` | List registered endpoints for authenticated tenant |
| `DELETE` | `/v1/endpoints/{id}` | Delete endpoint |
| `POST` | `/v1/events` | Ingest event durably with optional `idempotency_key` |
| `GET` | `/v1/events/{id}` | Retrieve event details and payload |
| `GET` | `/v1/deliveries` | List deliveries with status, error, and pagination filters |
| `GET` | `/v1/deliveries/{id}/attempts` | Retrieve attempt-level audit logs (latency, status, errors) |
| `POST` | `/v1/deliveries/{id}/replay` | Manually replay a specific delivery |
| `POST` | `/v1/replay-batch` | Replay batch of failed/dead-letter deliveries (by endpoint/date) |

---

## 5. Verification & Testing

### Running Automated Test Suite
```bash
pytest -v
```
Test coverage verifies:
1. SSRF URL validation and loopback/private IP blocking.
2. HMAC-SHA256 signature calculation, tampering detection, and timestamp tolerance.
3. Tenant and endpoint lifecycle operations.
4. Transactional outbox event ingestion and idempotency key deduplication.
5. Delivery dispatcher lease-claiming, concurrency limiting, and audit logging.
6. Exponential backoff and dead-letter state transitions upon retry exhaustion.

### Running Chaos Benchmark Harness
Start mock chaos receiver and execute load script:
```bash
# Terminal 1: Start mock chaos webhook receiver
uvicorn benchmarks.mock_receiver:mock_app --port 8001

# Terminal 2: Run benchmark harness (simulates random 500s, 429s, and network delays)
python benchmarks/benchmark.py
```

### Measured Benchmark Metrics (Apple Silicon / Python 3.14)

Workload: 50 concurrent events with injected chaos (15% HTTP 500 crashes, 15% HTTP 429 rate limits, 50ms processing delay).

| Metric | Measured Value | Description |
|---|---|---|
| **Ingestion Throughput** | **178.1 events/sec** | End-to-end durable ingestion + outbox creation |
| **Delivery Success Rate** | **100% (50 / 50)** | Zero events lost despite simulated network faults |
| **Faults Recovered** | **22 (10 × 500, 12 × 429)** | Successfully handled and retried with backoff + jitter |
| **Cryptographic Signatures** | **72 / 72 Verified** | 100% HMAC-SHA256 signatures validated |
| **HTTP Request Latency (p50)** | **61 ms** | Median response latency |
| **HTTP Request Latency (p95)** | **109 ms** | 95th percentile delivery latency |
| **HTTP Request Latency (p99)** | **117 ms** | 99th percentile delivery latency |
| **Total Recovery & Drain Time**| **8.19 s** | Full resolution of all retries to clean state |

---

## 6. Design Trade-offs & Limitations

- **At-Least-Once Delivery**: To handle network timeouts where receivers may have executed logic before sending an HTTP response, `outboxer` guarantees at-least-once delivery. Receivers are expected to deduplicate on `X-Outboxer-Event-ID`.
- **Database-Backed Outbox vs. External Message Broker**: Using relational tables (`deliveries` with `SKIP LOCKED` / lease fencing) eliminates the operational overhead of Kafka/RabbitMQ while ensuring atomic consistency with business data. At ultra-high scale (>100k events/sec), queue partitioning or dedicated stream brokers may be introduced.
