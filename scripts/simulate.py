#!/usr/bin/env python3
"""Tomato Live load & concurrency simulator (G2).

Spawns N moving riders (default 100) sending location pings every 5s and M orders (default 200),
verifies zero double assignments, zero capacity violations, and reports dispatch latency stats.

Usage:
  python scripts/simulate.py --base-url http://127.0.0.1:8000 --riders 100 --orders 200
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import statistics
import sys
import time
import uuid

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.security import sign_webhook_payload


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    idx = min(len(sorted_vals) - 1, int(round((p / 100.0) * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


async def run_simulation(
    base_url: str,
    riders_count: int,
    orders_count: int,
    webhook_secret: str,
    ping_interval: float,
    order_concurrency: int,
    center_lat: float,
    center_lng: float,
) -> None:
    print(f"Starting Tomato Live simulation against {base_url}")
    print(f"  riders={riders_count}, orders={orders_count}, ping_interval={ping_interval}s")

    limits = httpx.Limits(max_keepalive_connections=100, max_connections=150)
    async with httpx.AsyncClient(base_url=base_url, timeout=20.0, limits=limits) as client:
        actors_resp = await client.post(
            "/api/eval/actors",
            json={
                "riders": riders_count,
                "restaurants": max(5, riders_count // 10),
                "customers": max(20, orders_count // 5),
                "near": {"lat": center_lat, "lng": center_lng},
                "rider_capacity": 2,
            },
        )
        actors_resp.raise_for_status()
        actors = actors_resp.json()
        riders = actors["riders"]
        restaurants = actors["restaurants"]
        customers = actors["customers"]

        stop_event = asyncio.Event()
        rider_positions = {
            r["id"]: (
                center_lat + random.uniform(-0.025, 0.025),
                center_lng + random.uniform(-0.025, 0.025),
            )
            for r in riders
        }

        accepted_orders: dict[str, str] = {}
        accepted_lock = asyncio.Lock()
        double_assignments = 0
        dispatch_latencies: list[float] = []
        pings_sent = 0
        orders_delivered = 0

        async def rider_loop(rider: dict) -> None:
            nonlocal pings_sent, double_assignments, orders_delivered
            rid = rider["id"]
            headers = {"Authorization": f"Bearer {rider['token']}"}
            angle = random.uniform(0, 2 * math.pi)
            last_ping = 0.0

            while not stop_event.is_set():
                now = time.monotonic()
                if now - last_ping >= ping_interval:
                    lat, lng = rider_positions[rid]
                    angle += random.uniform(-0.4, 0.4)
                    lat += math.sin(angle) * 0.0007
                    lng += math.cos(angle) * 0.0007
                    rider_positions[rid] = (lat, lng)
                    try:
                        resp = await client.post(f"/api/riders/{rid}/location", headers=headers, json={"lat": lat, "lng": lng})
                        if resp.status_code == 200:
                            pings_sent += 1
                    except Exception:
                        pass
                    last_ping = now

                try:
                    off_resp = await client.get(f"/api/riders/{rid}/offers", headers=headers)
                    if off_resp.status_code == 200:
                        for offer in off_resp.json().get("offers", []):
                            acc = await client.post(f"/api/riders/{rid}/offers/{offer['offer_id']}/accept", headers=headers)
                            if acc.status_code == 200:
                                oid = offer["order_id"]
                                async with accepted_lock:
                                    if oid in accepted_orders and accepted_orders[oid] != rid:
                                        double_assignments += 1
                                    accepted_orders[oid] = rid
                                # Simulate quick pickup & delivery
                                await client.post(f"/api/orders/{oid}/status", headers=headers, json={"status": "PICKED_UP"})
                                await asyncio.sleep(random.uniform(0.05, 0.25))
                                d_resp = await client.post(f"/api/orders/{oid}/status", headers=headers, json={"status": "DELIVERED"})
                                if d_resp.status_code == 200:
                                    orders_delivered += 1
                except Exception:
                    pass

                await asyncio.sleep(0.15)

        sem = asyncio.Semaphore(order_concurrency)
        ready_timestamps: dict[str, float] = {}

        async def submit_order(idx: int) -> None:
            async with sem:
                cust = customers[idx % len(customers)]
                rest = restaurants[idx % len(restaurants)]
                c_headers = {"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": f"sim-{uuid.uuid4().hex}"}
                r_headers = {"Authorization": f"Bearer {rest['token']}"}
                total = round(random.uniform(120.0, 650.0), 2)

                create_resp = await client.post(
                    "/api/orders",
                    headers=c_headers,
                    json={
                        "restaurant_id": rest["id"],
                        "items": [{"name": "Combo Meal", "quantity": 1, "price": total}],
                        "dropoff": {
                            "lat": center_lat + random.uniform(-0.02, 0.02),
                            "lng": center_lng + random.uniform(-0.02, 0.02),
                        },
                    },
                )
                create_resp.raise_for_status()
                oid = create_resp.json()["id"]

                raw = json.dumps(
                    {"id": f"evt_sim_{oid}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": total}}
                ).encode()
                await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign_webhook_payload(raw, webhook_secret)})

                ready_timestamps[oid] = time.perf_counter()
                await client.post(f"/api/orders/{oid}/status", headers=r_headers, json={"status": "READY"})

                # Measure time until assigned
                deadline = time.perf_counter() + 30.0
                while time.perf_counter() < deadline:
                    async with accepted_lock:
                        if oid in accepted_orders:
                            dispatch_latencies.append(time.perf_counter() - ready_timestamps[oid])
                            return
                    await asyncio.sleep(0.1)

        start = time.perf_counter()
        rider_tasks = [asyncio.create_task(rider_loop(r)) for r in riders]
        await asyncio.gather(*(submit_order(i) for i in range(orders_count)))

        # Give riders a brief moment to complete in-flight deliveries
        for _ in range(30):
            if orders_delivered >= orders_count:
                break
            await asyncio.sleep(0.2)

        stop_event.set()
        await asyncio.gather(*rider_tasks, return_exceptions=True)
        elapsed = time.perf_counter() - start

        metrics = (await client.get("/api/metrics/dispatch")).json()
        invariants = metrics["invariants"]

        print("\n=== Simulation Summary ===")
        print(f"Elapsed time:          {elapsed:.2f}s")
        print(f"Orders created:        {orders_count}")
        print(f"Orders assigned:       {len(accepted_orders)}")
        print(f"Orders delivered:      {orders_delivered}")
        print(f"Location pings sent:   {pings_sent}")
        print(f"Client double assigns: {double_assignments}")
        print(f"DB double assigns:     {invariants['double_assignments']}")
        print(f"Over-capacity riders:  {invariants['over_capacity_riders']}")
        if dispatch_latencies:
            print(f"Dispatch latency p50:  {statistics.median(dispatch_latencies) * 1000:.1f} ms")
            print(f"Dispatch latency p95:  {percentile(dispatch_latencies, 95) * 1000:.1f} ms")
            print(f"Dispatch latency p99:  {percentile(dispatch_latencies, 99) * 1000:.1f} ms")
        assert double_assignments == 0
        assert invariants["double_assignments"] == 0
        assert invariants["over_capacity_riders"] == 0
        print("PASS: Zero double assignments and zero capacity violations.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Tomato Live load & dispatch simulator")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--webhook-secret", default="whsec_aiopen_r2_test")
    parser.add_argument("--ping-interval", type=float, default=5.0)
    parser.add_argument("--concurrency", type=int, default=25)
    parser.add_argument("--lat", type=float, default=12.9716)
    parser.add_argument("--lng", type=float, default=77.5946)
    args = parser.parse_args()

    asyncio.run(
        run_simulation(
            base_url=args.base_url.rstrip("/"),
            riders_count=args.riders,
            orders_count=args.orders,
            webhook_secret=args.webhook_secret,
            ping_interval=args.ping_interval,
            order_concurrency=args.concurrency,
            center_lat=args.lat,
            center_lng=args.lng,
        )
    )


if __name__ == "__main__":
    main()
