from __future__ import annotations

import json
import pytest

from app.security import sign_webhook_payload


@pytest.mark.asyncio
async def test_auth_roles_and_consistent_error_envelope(client_and_app):
    client, _ = client_and_app

    # Missing auth returns consistent error shape
    unauth = await client.get("/api/orders/ord_missing")
    assert unauth.status_code == 401
    body = unauth.json()
    assert "error" in body
    assert {"code", "message", "request_id"}.issubset(body["error"].keys())

    # Register & login flow
    reg = await client.post(
        "/api/auth/register",
        json={"email": "alice@example.com", "password": "password123", "name": "Alice", "role": "customer"},
    )
    assert reg.status_code == 201
    token = reg.json()["token"]

    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["role"] == "customer"

    # Customer cannot create eval/ops restricted endpoints
    ops = await client.get("/api/ops/delays", headers={"Authorization": f"Bearer {token}"})
    assert ops.status_code == 403
    assert ops.json()["error"]["code"] == "FORBIDDEN"

    # Validation error uses same envelope
    bad = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {token}"},
        json={"items": [{"name": "Bad", "quantity": -5, "price": 10}]},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_idempotency_replay_and_conflict(client_and_app):
    client, _ = client_and_app
    actors = (await client.post("/api/eval/actors", json={"riders": 1, "restaurants": 1, "customers": 1})).json()
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    headers = {"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "idem-abc-1"}
    payload = {"restaurant_id": rest["id"], "items": [{"name": "Biryani", "quantity": 1, "price": 250.0}]}

    r1 = await client.post("/api/orders", headers=headers, json=payload)
    r2 = await client.post("/api/orders", headers=headers, json=payload)
    assert r1.status_code == 201
    assert r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert r2.headers.get("X-Idempotency-Replayed") == "true"

    # Same key with different payload -> 409 conflict
    r3 = await client.post(
        "/api/orders",
        headers=headers,
        json={"restaurant_id": rest["id"], "items": [{"name": "Biryani", "quantity": 3, "price": 250.0}]},
    )
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"


@pytest.mark.asyncio
async def test_order_state_machine_enforces_legal_transitions_and_payment_gate(client_and_app):
    client, _ = client_and_app
    actors = (
        await client.post(
            "/api/eval/actors",
            json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 12.97, "lng": 77.59}},
        )
    ).json()
    cust, rest, rider = actors["customers"][0], actors["restaurants"][0], actors["riders"][0]

    order = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={"restaurant_id": rest["id"], "items": [{"name": "Pizza", "quantity": 1, "price": 300.0}]},
        )
    ).json()
    oid = order["id"]

    # Illegal skip: PLACED -> READY
    skip = await client.post(
        f"/api/orders/{oid}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    assert skip.status_code == 409
    assert skip.json()["error"]["code"] == "ILLEGAL_STATE_TRANSITION"

    # Payment gate: PLACED -> ACCEPTED before payment fails
    unpaid = await client.post(
        f"/api/orders/{oid}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "ACCEPTED"},
    )
    assert unpaid.status_code == 409
    assert unpaid.json()["error"]["code"] == "PAYMENT_REQUIRED"

    # Pay via signed webhook -> ACCEPTED
    raw = json.dumps({"id": "evt_sm_1", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 300.0}}).encode()
    sig = sign_webhook_payload(raw, "whsec_aiopen_r2_test")
    assert (await client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sig})).status_code == 200

    # Idempotent ACCEPTED -> ACCEPTED returns 200
    acc_again = await client.post(
        f"/api/orders/{oid}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "ACCEPTED"},
    )
    assert acc_again.status_code == 200

    # Customer can cancel before pickup
    cancel = await client.post(
        f"/api/orders/{oid}/status",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"status": "CANCELLED", "reason": "Changed mind"},
    )
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "CANCELLED"

    # Terminal state cannot be reopened
    reopen = await client.post(
        f"/api/orders/{oid}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    assert reopen.status_code == 409
    assert reopen.json()["error"]["code"] == "ILLEGAL_STATE_TRANSITION"
