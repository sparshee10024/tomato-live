from __future__ import annotations

import asyncio
import json
import pytest

from app.security import sign_webhook_payload


@pytest.mark.asyncio
async def test_eval_actors_and_full_order_lifecycle(client_and_app):
    client, app = client_and_app

    # 1. Exact /api/eval/actors contract
    resp = await client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert resp.status_code == 200
    actors = resp.json()
    assert len(actors["riders"]) == 2
    assert len(actors["restaurants"]) == 1
    assert len(actors["customers"]) == 1
    for r in actors["riders"]:
        assert set(r.keys()) == {"id", "token", "capacity"}
        assert r["capacity"] == 2
    assert set(actors["restaurants"][0].keys()) == {"id", "token"}
    assert set(actors["customers"][0].keys()) == {"id", "token"}

    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    rider = actors["riders"][0]

    # 2. Place order with Idempotency-Key
    order_resp = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "eval-key-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Masala Dosa", "quantity": 2, "price": 120.0}],
            "dropoff": {"lat": 12.985, "lng": 77.605},
        },
    )
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert {"id", "status", "total"}.issubset(order.keys())
    assert order["status"] == "PLACED"
    assert order["total"] == 240.0

    # 3. Payment webhook accepts order
    wh_body = json.dumps(
        {"id": "evt_eval_1", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 240.0}}
    ).encode("utf-8")
    sig = sign_webhook_payload(wh_body, "whsec_aiopen_r2_test")
    wh_resp = await client.post(
        "/api/payments/webhook",
        content=wh_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert wh_resp.status_code == 200
    assert wh_resp.json()["order_status"] == "ACCEPTED"

    # 4. Restaurant marks READY -> async dispatch enqueues
    ready_resp = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    assert ready_resp.status_code == 200
    assert ready_resp.json()["status"] == "READY"

    # 5. Poll GET /api/riders/:id/offers
    found_offer = None
    winning_rider = None
    for _ in range(40):
        for cand in actors["riders"]:
            off_resp = await client.get(
                f"/api/riders/{cand['id']}/offers",
                headers={"Authorization": f"Bearer {cand['token']}"},
            )
            assert off_resp.status_code == 200
            offers = off_resp.json()["offers"]
            if offers:
                assert {"offer_id", "order_id"}.issubset(offers[0].keys())
                found_offer = offers[0]
                winning_rider = cand
                break
        if found_offer:
            break
        await asyncio.sleep(0.05)

    assert found_offer is not None and winning_rider is not None
    assert found_offer["order_id"] == order["id"]

    # 6. Accept offer -> PICKED_UP -> DELIVERED
    acc_resp = await client.post(
        f"/api/riders/{winning_rider['id']}/offers/{found_offer['offer_id']}/accept",
        headers={"Authorization": f"Bearer {winning_rider['token']}"},
    )
    assert acc_resp.status_code == 200
    assert acc_resp.json()["order"]["rider_id"] == winning_rider["id"]

    pickup_resp = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {winning_rider['token']}"},
        json={"status": "PICKED_UP"},
    )
    assert pickup_resp.status_code == 200
    assert pickup_resp.json()["status"] == "PICKED_UP"

    delivered_resp = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {winning_rider['token']}"},
        json={"status": "DELIVERED"},
    )
    assert delivered_resp.status_code == 200
    assert delivered_resp.json()["status"] == "DELIVERED"

    # OpenAPI docs available at /docs
    docs_resp = await client.get("/docs")
    assert docs_resp.status_code == 200
