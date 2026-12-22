from __future__ import annotations

import asyncio
import json
import time
import pytest

from app.security import sign_webhook_payload


@pytest.mark.asyncio
async def test_spatial_location_index_and_60s_offline_detection(client_and_app):
    client, app = client_and_app
    actors = (await client.post("/api/eval/actors", json={"riders": 2, "restaurants": 1, "customers": 1})).json()
    near_rider, stale_rider = actors["riders"][0], actors["riders"][1]

    # Fresh ping for rider 0
    r0 = await client.post(
        f"/api/riders/{near_rider['id']}/location",
        headers={"Authorization": f"Bearer {near_rider['token']}"},
        json={"lat": 12.9716, "lng": 77.5946},
    )
    assert r0.status_code == 200
    assert r0.json()["online"] is True

    # Stale ping (90s ago) for rider 1 -> automatically offline (>60s silence)
    r1 = await client.post(
        f"/api/riders/{stale_rider['id']}/location",
        headers={"Authorization": f"Bearer {stale_rider['token']}"},
        json={"lat": 12.9717, "lng": 77.5947, "timestamp": time.time() - 90},
    )
    assert r1.status_code == 200
    assert r1.json()["online"] is False

    nearby = await client.get(
        "/api/riders/nearby",
        params={"lat": 12.9716, "lng": 77.5946, "radius_km": 3.0},
        headers={"Authorization": f"Bearer {near_rider['token']}"},
    )
    assert nearby.status_code == 200
    ids = [x["rider_id"] for x in nearby.json()["riders"]]
    assert near_rider["id"] in ids
    assert stale_rider["id"] not in ids


@pytest.mark.asyncio
async def test_realtime_sse_snapshot_and_location_eta_updates(client_and_app):
    client, app = client_and_app
    actors = (
        await client.post(
            "/api/eval/actors",
            json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}},
        )
    ).json()
    cust, rest, rider = actors["customers"][0], actors["restaurants"][0], actors["riders"][0]

    order = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={
                "restaurant_id": rest["id"],
                "items": [{"name": "Pasta", "quantity": 1, "price": 280.0}],
                "dropoff": {"lat": 12.9900, "lng": 77.6100},
            },
        )
    ).json()
    oid = order["id"]

    # Subscribe via RealtimeBroker directly to verify live event fanout AND probe SSE endpoint snapshot
    sub_q = await app.state.realtime.subscribe(oid)
    try:
        # Pay & mark READY
        raw = json.dumps({"id": "evt_sse_1", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 280.0}}).encode()
        await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign_webhook_payload(raw, "whsec_aiopen_r2_test")})
        await client.post(f"/api/orders/{oid}/status", headers={"Authorization": f"Bearer {rest['token']}"}, json={"status": "READY"})

        # Wait for offer and accept
        offer = None
        for _ in range(30):
            res = (await client.get(f"/api/riders/{rider['id']}/offers", headers={"Authorization": f"Bearer {rider['token']}"})).json()
            if res["offers"]:
                offer = res["offers"][0]
                break
            await asyncio.sleep(0.05)
        assert offer is not None
        await client.post(
            f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
            headers={"Authorization": f"Bearer {rider['token']}"},
        )
        # Transition to PICKED_UP so ETA tracks direct route from rider to customer dropoff
        await client.post(
            f"/api/orders/{oid}/status",
            headers={"Authorization": f"Bearer {rider['token']}"},
            json={"status": "PICKED_UP"},
        )

        # Rider pings two positions moving closer to customer -> ETA shrinks
        await client.post(
            f"/api/riders/{rider['id']}/location",
            headers={"Authorization": f"Bearer {rider['token']}"},
            json={"lat": 12.9750, "lng": 77.5980, "speed_kmh": 25.0},
        )
        await client.post(
            f"/api/riders/{rider['id']}/location",
            headers={"Authorization": f"Bearer {rider['token']}"},
            json={"lat": 12.9860, "lng": 77.6060, "speed_kmh": 25.0},
        )

        events = []
        while not sub_q.empty():
            events.append(sub_q.get_nowait())
        loc_events = [e for e in events if e["event"] == "location"]
        assert len(loc_events) >= 2
        assert loc_events[-1]["data"]["eta"]["eta_seconds"] < loc_events[0]["data"]["eta"]["eta_seconds"]
    finally:
        await app.state.realtime.unsubscribe(oid, sub_q)

    # Probe SSE endpoint formatting directly
    sse_resp = await client.get(
        f"/api/orders/{oid}/track",
        params={"once": "true", "token": cust["token"]},
    )
    assert sse_resp.status_code == 200
    assert "text/event-stream" in sse_resp.headers["content-type"]
    assert "event: snapshot" in sse_resp.text
    assert oid in sse_resp.text
