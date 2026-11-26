"""
Automated Chaos Benchmark Harness:
- Fires events into outboxer ingestion API
- Measures ingestion throughput (events/sec)
- Measures delivery completion latency (p50, p95, p99) under simulated chaos:
  * 15% random 500 errors
  * 15% random 429 rate limit errors
  * 50ms random processing delay
- Asserts zero event loss and at-least-once delivery semantics
"""

import asyncio
import statistics
import time
import httpx


async def run_benchmark(
    base_url: str = "http://127.0.0.1:8000",
    mock_url: str = "http://127.0.0.1:8001",
    num_events: int = 50,
):
    print(f"=== Starting Outboxer Chaos Benchmark ({num_events} events) ===")

    async with httpx.AsyncClient() as client:
        # 1. Create Tenant
        t_res = await client.post(f"{base_url}/v1/tenants", json={"name": "Benchmark Tenant"})
        tenant = t_res.json()
        api_key = tenant["api_key"]
        headers = {"X-API-Key": api_key, "Content-Type": "application/json"}
        print(f"Provisioned Tenant: {tenant['id']}")

        # 2. Register Endpoint pointing to Mock Receiver
        ep_res = await client.post(
            f"{base_url}/v1/endpoints",
            headers=headers,
            json={
                "url": f"{mock_url}/webhook",
                "secret": "whsec_test_secret_12345",
                "event_types": ["benchmark.event"],
                "max_concurrency": 10,
            },
        )
        endpoint = ep_res.json()
        print(f"Registered Endpoint: {endpoint['id']} -> {endpoint['url']}")

        # 3. Benchmark Ingestion Throughput
        ingest_start = time.perf_counter()
        event_ids = []

        async def ingest(idx: int):
            resp = await client.post(
                f"{base_url}/v1/events",
                headers=headers,
                json={
                    "event_type": "benchmark.event",
                    "payload": {"item_id": f"item_{idx}", "timestamp": time.time()},
                },
            )
            return resp.json()["id"]

        tasks = [ingest(i) for i in range(num_events)]
        event_ids = await asyncio.gather(*tasks)
        ingest_duration = time.perf_counter() - ingest_start
        ingest_throughput = num_events / ingest_duration
        print(f"Ingested {num_events} events in {ingest_duration:.3f}s ({ingest_throughput:.1f} events/sec)")

        # 4. Await Deliveries & Measure End-to-End Delivery Latency
        print("Waiting for deliveries to complete through dispatcher & backoff retries...")
        poll_start = time.perf_counter()
        completed = False
        final_deliveries = []

        for _ in range(60):  # Wait up to 30 seconds
            await asyncio.sleep(0.5)
            d_res = await client.get(f"{base_url}/v1/deliveries", headers=headers)
            deliveries = d_res.json()
            success_count = sum(1 for d in deliveries if d["status"] == "success")
            if success_count >= num_events:
                completed = True
                final_deliveries = deliveries
                break

        delivery_duration = time.perf_counter() - poll_start

        # Query mock receiver metrics
        mock_metrics_res = await client.get(f"{mock_url}/metrics")
        mock_metrics = mock_metrics_res.json()

        print("\n=== Benchmark Results ===")
        print(f"Events Ingested:             {num_events}")
        print(f"Ingestion Throughput:        {ingest_throughput:.1f} ops/sec")
        print(f"Total Delivery Wall Time:    {delivery_duration:.2f}s")
        print(f"Mock Receiver Received:      {mock_metrics['received_count']} HTTP requests")
        print(f"Unique Events Delivered:     {mock_metrics['unique_events_count']} / {num_events}")
        print(f"Signatures Verified:         {mock_metrics['signature_verified_count']}")
        print(f"Simulated Faults Overcome:   500s: {mock_metrics['fault_counts']['500']}, 429s: {mock_metrics['fault_counts']['429']}")
        print(f"Zero Event Loss Achieved:    {mock_metrics['unique_events_count'] == num_events}")

        # Latency statistics from audit logs
        latencies = []
        for d in final_deliveries:
            att_res = await client.get(f"{base_url}/v1/deliveries/{d['id']}/attempts", headers=headers)
            atts = att_res.json()
            for a in atts:
                if a["latency_ms"] is not None:
                    latencies.append(a["latency_ms"])

        if latencies:
            latencies.sort()
            p50 = latencies[len(latencies) // 2]
            p95 = latencies[int(len(latencies) * 0.95)]
            p99 = latencies[int(len(latencies) * 0.99)]
            print(f"HTTP Latency p50:            {p50} ms")
            print(f"HTTP Latency p95:            {p95} ms")
            print(f"HTTP Latency p99:            {p99} ms")

        assert mock_metrics["unique_events_count"] == num_events, "Event loss detected!"
        print("\nAll correctness assertions PASSED.")


if __name__ == "__main__":
    asyncio.run(run_benchmark())
