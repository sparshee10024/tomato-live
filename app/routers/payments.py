from __future__ import annotations

import hashlib
import json
import time
from typing import Optional

from fastapi import APIRouter, Header, Request

from app.db import record_order_event
from app.errors import AppError
from app.schemas import PaymentWebhookPayload
from app.security import verify_webhook_signature

router = APIRouter(tags=["Payments"])


@router.post("/api/payments/webhook")
async def payment_webhook(
    request: Request,
    x_signature: Optional[str] = Header(default=None, alias="X-Signature"),
):
    """Verify HMAC-SHA256 webhook signature, deduplicate replays, and transition order on payment success."""
    settings = request.app.state.settings
    db = request.app.state.db
    realtime = request.app.state.realtime

    raw_body = await request.body()
    verify_webhook_signature(
        raw_body=raw_body,
        signature_header=x_signature,
        secret=settings.payment_webhook_secret,
        tolerance_seconds=settings.payment_webhook_tolerance_seconds,
    )

    try:
        parsed = json.loads(raw_body.decode("utf-8"))
        event = PaymentWebhookPayload.model_validate(parsed)
    except Exception as exc:
        raise AppError("INVALID_WEBHOOK_PAYLOAD", "Malformed payment webhook JSON payload.", status_code=400, details=str(exc))

    payload_hash = hashlib.sha256(raw_body).hexdigest()
    now = time.time()
    order_id = event.data.get("order_id")
    published_status: Optional[dict] = None

    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT event_id, status FROM webhook_events WHERE event_id = ?",
            (event.id,),
        ).fetchone()
        if existing is not None:
            # Idempotent ack — never double-process or mutate state on replay.
            return {
                "received": True,
                "duplicate": True,
                "event_id": event.id,
                "order_id": order_id,
            }

        conn.execute(
            """
            INSERT INTO webhook_events (event_id, event_type, order_id, payload_hash, status, processed_at)
            VALUES (?, ?, ?, ?, 'PROCESSED', ?)
            """,
            (event.id, event.type, order_id, payload_hash, now),
        )

        if not order_id:
            return {"received": True, "duplicate": False, "event_id": event.id, "processed": True}

        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise AppError("ORDER_NOT_FOUND", f"Order '{order_id}' referenced in webhook does not exist.", status_code=404)

        if event.type == "payment.succeeded":
            new_status = order["status"]
            accepted_at = order["accepted_at"]
            if order["status"] == "PLACED":
                new_status = "ACCEPTED"
                accepted_at = now

            conn.execute(
                """
                UPDATE orders
                SET payment_status = 'PAID',
                    status = ?,
                    accepted_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_status, accepted_at, now, order_id),
            )
            record_order_event(
                conn,
                order_id,
                "payment.succeeded",
                from_status=order["status"],
                to_status=new_status,
                actor_id="payment-webhook",
                actor_role="system",
                metadata={"event_id": event.id, "amount": event.data.get("amount")},
                created_at=now,
            )
            published_status = {
                "order_id": order_id,
                "from_status": order["status"],
                "status": new_status,
                "payment_status": "PAID",
            }
        elif event.type == "payment.failed":
            conn.execute(
                "UPDATE orders SET payment_status = 'FAILED', updated_at = ? WHERE id = ?",
                (now, order_id),
            )
            record_order_event(
                conn,
                order_id,
                "payment.failed",
                from_status=order["status"],
                to_status=order["status"],
                actor_id="payment-webhook",
                actor_role="system",
                metadata={"event_id": event.id, "amount": event.data.get("amount")},
                created_at=now,
            )
            published_status = {
                "order_id": order_id,
                "status": order["status"],
                "payment_status": "FAILED",
            }

    if published_status is not None:
        await realtime.publish(order_id, "status", published_status)

    return {
        "received": True,
        "duplicate": False,
        "event_id": event.id,
        "order_id": order_id,
        "type": event.type,
        "order_status": published_status["status"] if published_status else None,
        "payment_status": published_status.get("payment_status") if published_status else None,
    }
