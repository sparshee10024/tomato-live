from __future__ import annotations

import asyncio
import json
import time
import pytest
from httpx import ASGITransport, AsyncClient

from app.security import sign_webhook_payload


async def _prepare_ready_order(client, cust_token: str, rest_id: str, rest_token: str, idx: int, dropoff=None):
    payload = {
        "restaurant_id": rest_id,
        "items": [{"name": f"Meal {idx}", "quantity": 1, "price": 150.0}],
    }
    if dropoff:
        payload["dropoff"] = dropoff
    order = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": f"race-key-{idx}"},
            json=payload,
        )
    ).json()
    oid = order["id"]
    raw = json.dumps({"id": f"evt_race_{idx}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 150.0}}).encode()
    await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign_webhook_payload(raw, "whsec_aiopen_r2_test")})
    await client.post(f"/api/orders/{oid}/status", headers={"Authorization": f"Bearer {rest_token}"}, json={"status": "READY"})
    return oid


@pytest.mark.asyncio
async def test_parallel_accept_race_never_double_assigns(client_and_app):
    """Simulate 25 competing offers racing concurrently to claim the same single order."""
    client, app = client_and_app
    actors = (
        await client.post(
            "/api/eval/actors",
            json={"riders": 25, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 1},
        )
    ).json()
    cust, rest = actors["customers"][0], actors["restaurants"][0]
    oid = await _prepare_ready_order(client, cust["token"], rest["id"], rest["token"], 1)

    # Seed 25 competing PENDING offers directly to simulate worst-case parallel race across nodes
    now = time.time()
    offer_pairs = []
    with app.state.db.transaction() as conn:
        conn.execute("DELETE FROM offers WHERE order_id = ?", (oid,))
        conn.execute("UPDATE orders SET rider_id = NULL, dispatch_state = 'OFFERING' WHERE id = ?", (oid,))
        for i, rider in enumerate(actors["riders"]):
            off_id = f"off_race_{i}"
            conn.execute(
                """
                INSERT INTO offers (id, order_id, rider_id, status, distance_km, score, is_batched, surge_multiplier, created_at, expires_at)
                VALUES (?, ?, ?, 'PENDING', 0.2, 0.2, 0, 1.0, ?, ?)
                """,
                (off_id, oid, rider["id"], now, now + 30),
            )
            offer_pairs.append((rider, off_id))

    async def try_accept(rider, off_id):
        return await client.post(
            f"/api/riders/{rider['id']}/offers/{off_id}/accept",
            headers={"Authorization": f"Bearer {rider['token']}"},
        )

    responses = await asyncio.gather(*(try_accept(r, off_id) for r, off_id in offer_pairs))
    statuses = [res.status_code for res in responses]
    assert statuses.count(200) == 1, f"Expected exactly 1 winner, got {statuses}"
    assert statuses.count(409) == 24

    with app.state.db.read() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM order_assignments WHERE order_id = ?", (oid,)).fetchone()["c"]
        assert cnt == 1


@pytest.mark.asyncio
async def test_rider_capacity_enforced_under_parallel_accepts(client_and_app):
    """A rider with capacity=2 racing to accept 6 simultaneous orders gets at most 2."""
    client, app = client_and_app
    actors = (
        await client.post(
            "/api/eval/actors",
            json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2},
        )
    ).json()
    cust, rest, rider = actors["customers"][0], actors["restaurants"][0], actors["riders"][0]

    order_ids = []
    for i in range(6):
        oid = await _prepare_ready_order(client, cust["token"], rest["id"], rest["token"], 100 + i)
        order_ids.append(oid)

    now = time.time()
    off_ids = []
    with app.state.db.transaction() as conn:
        conn.execute("DELETE FROM offers")
        for i, oid in enumerate(order_ids):
            off_id = f"off_cap_{i}"
            conn.execute(
                """
                INSERT INTO offers (id, order_id, rider_id, status, distance_km, score, is_batched, surge_multiplier, created_at, expires_at)
                VALUES (?, ?, ?, 'PENDING', 0.1, 0.1, 0, 1.0, ?, ?)
                """,
                (off_id, oid, rider["id"], now, now + 30),
            )
            off_ids.append(off_id)

    results = await asyncio.gather(
        *(
            client.post(
                f"/api/riders/{rider['id']}/offers/{off_id}/accept",
                headers={"Authorization": f"Bearer {rider['token']}"},
            )
            for off_id in off_ids
        )
    )
    codes = [r.status_code for r in results]
    assert codes.count(200) == 2
    assert codes.count(409) == 4

    with app.state.db.read() as conn:
        rider_row = conn.execute("SELECT active_orders_count, capacity FROM riders WHERE id = ?", (rider["id"],)).fetchone()
        assert rider_row["active_orders_count"] == 2
        assert rider_row["active_orders_count"] <= rider_row["capacity"]


@pytest.mark.asyncio
async def test_offer_timeout_rejects_late_accept_and_reassigns_next_rider(app_factory):
    """When rider 1 lets an offer time out, late accept gets 409 and rider 2 receives the order."""
    app = app_factory(offer_ttl_seconds=0.35, offer_sweep_interval_seconds=0.05)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            actors = (await client.post("/api/eval/actors", json={"riders": 2, "restaurants": 1, "customers": 1})).json()
            cust, rest = actors["customers"][0], actors["restaurants"][0]
            r1, r2 = actors["riders"][0], actors["riders"][1]

            # Place r1 closer than r2
            await client.post(f"/api/riders/{r1['id']}/location", headers={"Authorization": f"Bearer {r1['token']}"}, json={"lat": 12.9716, "lng": 77.5946})
            await client.post(f"/api/riders/{r2['id']}/location", headers={"Authorization": f"Bearer {r2['token']}"}, json={"lat": 12.9760, "lng": 77.5990})

            oid = await _prepare_ready_order(client, cust["token"], rest["id"], rest["token"], 999)

            # Wait for r1 offer
            r1_offer = None
            for _ in range(30):
                data = (await client.get(f"/api/riders/{r1['id']}/offers", headers={"Authorization": f"Bearer {r1['token']}"})).json()
                if data["offers"]:
                    r1_offer = data["offers"][0]
                    break
                await asyncio.sleep(0.03)
            assert r1_offer is not None

            # Wait past TTL so offer expires and reassigns to r2
            await asyncio.sleep(0.55)

            late = await client.post(
                f"/api/riders/{r1['id']}/offers/{r1_offer['offer_id']}/accept",
                headers={"Authorization": f"Bearer {r1['token']}"},
            )
            assert late.status_code == 409
            assert late.json()["error"]["code"] == "OFFER_EXPIRED"

            # Verify r2 received the reassigned offer
            r2_offer = None
            for _ in range(30):
                data = (await client.get(f"/api/riders/{r2['id']}/offers", headers={"Authorization": f"Bearer {r2['token']}"})).json()
                if data["offers"]:
                    r2_offer = data["offers"][0]
                    break
                await asyncio.sleep(0.03)
            assert r2_offer is not None
            assert r2_offer["order_id"] == oid
