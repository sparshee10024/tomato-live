from __future__ import annotations

import json
import time
import pytest

from app.security import sign_webhook_payload


@pytest.mark.asyncio
async def test_webhook_rejects_forged_tampered_and_stale_replays(client_and_app):
    client, _ = client_and_app
    actors = (await client.post("/api/eval/actors", json={"riders": 1, "restaurants": 1, "customers": 1})).json()
    cust, rest = actors["customers"][0], actors["restaurants"][0]
    order = (
        await client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={"restaurant_id": rest["id"], "items": [{"name": "Thali", "quantity": 1, "price": 200.0}]},
        )
    ).json()
    oid = order["id"]

    body = json.dumps({"id": "evt_sec_1", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 200.0}}).encode()

    # 1. Missing signature
    assert (await client.post("/api/payments/webhook", content=body)).status_code == 401

    # 2. Wrong secret (forged)
    bad_sig = sign_webhook_payload(body, "whsec_wrong_secret")
    assert (await client.post("/api/payments/webhook", content=body, headers={"X-Signature": bad_sig})).status_code == 401

    # 3. Tampered body with valid signature for original body
    good_sig = sign_webhook_payload(body, "whsec_aiopen_r2_test")
    tampered = json.dumps({"id": "evt_sec_1", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 1.0}}).encode()
    assert (await client.post("/api/payments/webhook", content=tampered, headers={"X-Signature": good_sig})).status_code == 401

    # 4. Stale timestamp replay (>300s old)
    stale_sig = sign_webhook_payload(body, "whsec_aiopen_r2_test", timestamp=int(time.time()) - 900)
    stale_resp = await client.post("/api/payments/webhook", content=body, headers={"X-Signature": stale_sig})
    assert stale_resp.status_code == 401
    assert stale_resp.json()["error"]["code"] == "WEBHOOK_SIGNATURE_EXPIRED"

    # Order must still be PLACED / PENDING after all rejected attacks
    check = (await client.get(f"/api/orders/{oid}", headers={"Authorization": f"Bearer {cust['token']}"})).json()
    assert check["status"] == "PLACED"
    assert check["payment_status"] == "PENDING"

    # 5. Valid webhook succeeds & duplicate event ID is processed idempotently
    ok1 = await client.post("/api/payments/webhook", content=body, headers={"X-Signature": good_sig})
    assert ok1.status_code == 200
    assert ok1.json()["duplicate"] is False
    assert ok1.json()["order_status"] == "ACCEPTED"

    ok2 = await client.post("/api/payments/webhook", content=body, headers={"X-Signature": good_sig})
    assert ok2.status_code == 200
    assert ok2.json()["duplicate"] is True
