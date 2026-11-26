import asyncio
import json
import random
import time
from fastapi import FastAPI, Header, HTTPException, Request, Response
from outboxer.security import verify_signature

mock_app = FastAPI(title="Mock Webhook Receiver with Chaos Injection")

# In-memory metrics
history = {
    "received_count": 0,
    "unique_events": set(),
    "signature_verified_count": 0,
    "fault_counts": {"500": 0, "429": 0, "timeout": 0, "success": 0},
}

# Chaos profile: rates between 0.0 and 1.0
chaos_config = {
    "rate_500": 0.0,
    "rate_429": 0.0,
    "delay_sec": 0.0,
    "timeout_rate": 0.0,
    "secret": "whsec_test_secret_12345",
}


@mock_app.post("/webhook")
async def webhook_endpoint(
    request: Request,
    x_outboxer_signature: str = Header(None),
    x_outboxer_event_id: str = Header(None),
    x_outboxer_delivery_id: str = Header(None),
):
    body = await request.body()
    history["received_count"] += 1
    if x_outboxer_event_id:
        history["unique_events"].add(x_outboxer_event_id)

    # Verify signature if secret configured
    if chaos_config["secret"] and x_outboxer_signature:
        if verify_signature(chaos_config["secret"], body, x_outboxer_signature):
            history["signature_verified_count"] += 1

    # Injected latency
    if chaos_config["delay_sec"] > 0:
        await asyncio.sleep(chaos_config["delay_sec"])

    # Simulate timeout by hanging longer than dispatcher timeout
    if random.random() < chaos_config["timeout_rate"]:
        history["fault_counts"]["timeout"] += 1
        await asyncio.sleep(12.0)
        return {"status": "delayed"}

    # Simulate 429 Rate Limit
    if random.random() < chaos_config["rate_429"]:
        history["fault_counts"]["429"] += 1
        return Response(
            content=json.dumps({"error": "Rate limit exceeded"}),
            status_code=429,
            headers={"Retry-After": "2", "Content-Type": "application/json"},
        )

    # Simulate 500 Internal Error
    if random.random() < chaos_config["rate_500"]:
        history["fault_counts"]["500"] += 1
        raise HTTPException(status_code=500, detail="Chaos simulated server crash")

    history["fault_counts"]["success"] += 1
    return {"status": "received", "event_id": x_outboxer_event_id}


@mock_app.get("/metrics")
async def get_metrics():
    return {
        "received_count": history["received_count"],
        "unique_events_count": len(history["unique_events"]),
        "signature_verified_count": history["signature_verified_count"],
        "fault_counts": history["fault_counts"],
    }


@mock_app.post("/reset")
async def reset_metrics():
    history["received_count"] = 0
    history["unique_events"].clear()
    history["signature_verified_count"] = 0
    history["fault_counts"] = {"500": 0, "429": 0, "timeout": 0, "success": 0}
    return {"status": "reset"}
