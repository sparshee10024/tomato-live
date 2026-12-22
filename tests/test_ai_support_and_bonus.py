from __future__ import annotations

import asyncio
import json
import pytest
from httpx import ASGITransport, AsyncClient

from app.security import sign_webhook_payload


@pytest.mark.asyncio
async def test_ai_support_grounded_answers_and_delay_classification(client_and_app):
    client, _ = client_and_app
    actors = (await client.post("/api/eval/actors", json={"riders": 1, "restaurants": 1, "customers": 1})).json()
    cust, rest = actors["customers"][0], actors["restaurants"][0]
    order = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={"restaurant_id": rest["id"], "items": [{"name": "Burger", "quantity": 1, "price": 180.0}]},
        )
    ).json()
    oid = order["id"]

    # Ask before payment -> grounded PLACED + AWAITING_PAYMENT
    a1 = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"order_id": oid, "question": "Why is my order late?"},
    )
    assert a1.status_code == 200
    d1 = a1.json()
    assert d1["grounded"] is True
    assert d1["status"] == "PLACED"
    assert "PLACED" in d1["answer"]
    assert d1["delay_classification"]["code"] == "AWAITING_PAYMENT"
    assert any(tc["tool"] == "get_order_status" for tc in d1["tool_calls"])

    # Ask about non-existent order -> never invents a status
    a_missing = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"order_id": "ord_doesnotexist", "question": "Where is my order?"},
    )
    assert a_missing.status_code == 200
    assert a_missing.json()["status"] is None
    assert a_missing.json()["delay_classification"]["code"] == "ORDER_NOT_FOUND"

    # Pay order -> AI immediately reflects ACCEPTED
    raw = json.dumps({"id": "evt_ai_1", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 180.0}}).encode()
    await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign_webhook_payload(raw, "whsec_aiopen_r2_test")})

    a2 = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"order_id": oid, "question": "Where is my order?"},
    )
    assert a2.status_code == 200
    assert a2.json()["status"] == "ACCEPTED"
    assert "ACCEPTED" in a2.json()["answer"]

    # Ops delay breakdown endpoint for restaurant
    ops = await client.get("/api/ops/delays", headers={"Authorization": f"Bearer {rest['token']}"})
    assert ops.status_code == 200
    assert ops.json()["total_active_orders"] >= 1


@pytest.mark.asyncio
async def test_bonus_route_batching_and_surge_metrics(client_and_app):
    client, _ = client_and_app
    actors = (
        await client.post(
            "/api/eval/actors",
            json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2},
        )
    ).json()
    cust, rest, rider = actors["customers"][0], actors["restaurants"][0], actors["riders"][0]

    # Two orders going in the same NE direction from same restaurant
    o1 = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={"restaurant_id": rest["id"], "items": [{"name": "A", "quantity": 1, "price": 100.0}], "dropoff": {"lat": 12.985, "lng": 77.605}},
        )
    ).json()
    o2 = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={"restaurant_id": rest["id"], "items": [{"name": "B", "quantity": 1, "price": 100.0}], "dropoff": {"lat": 12.988, "lng": 77.608}},
        )
    ).json()

    for idx, o in enumerate((o1, o2), start=1):
        raw = json.dumps({"id": f"evt_batch_{idx}", "type": "payment.succeeded", "data": {"order_id": o["id"], "amount": 100.0}}).encode()
        await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign_webhook_payload(raw, "whsec_aiopen_r2_test")})

    await client.post(f"/api/orders/{o1['id']}/status", headers={"Authorization": f"Bearer {rest['token']}"}, json={"status": "READY"})

    # Accept order 1 first
    off1 = None
    for _ in range(30):
        res = (await client.get(f"/api/riders/{rider['id']}/offers", headers={"Authorization": f"Bearer {rider['token']}"})).json()
        if res["offers"]:
            off1 = res["offers"][0]
            break
        await asyncio.sleep(0.05)
    assert off1 is not None
    await client.post(f"/api/riders/{rider['id']}/offers/{off1['offer_id']}/accept", headers={"Authorization": f"Bearer {rider['token']}"})

    # Now mark order 2 READY -> should batch onto same rider!
    await client.post(f"/api/orders/{o2['id']}/status", headers={"Authorization": f"Bearer {rest['token']}"}, json={"status": "READY"})
    off2 = None
    for _ in range(30):
        res = (await client.get(f"/api/riders/{rider['id']}/offers", headers={"Authorization": f"Bearer {rider['token']}"})).json()
        if res["offers"]:
            off2 = res["offers"][0]
            break
        await asyncio.sleep(0.05)
    assert off2 is not None
    assert off2["is_batched"] is True

    acc2 = await client.post(f"/api/riders/{rider['id']}/offers/{off2['offer_id']}/accept", headers={"Authorization": f"Bearer {rider['token']}"})
    assert acc2.status_code == 200
    assert acc2.json()["order"]["is_batched"] is True

    surge = (await client.get("/api/metrics/surge")).json()
    assert surge["surge_multiplier"] >= 1.0


@pytest.mark.asyncio
async def test_bonus_rate_limiting_returns_429(app_factory):
    app = app_factory(rate_limit_enabled=True, rate_limit_requests_per_minute=5)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            statuses = []
            for _ in range(7):
                r = await client.get("/api/metrics/surge")
                statuses.append(r.status_code)
            assert 429 in statuses
