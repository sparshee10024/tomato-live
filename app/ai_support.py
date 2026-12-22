from __future__ import annotations

import json
import re
import time
from typing import Any, Optional

import httpx

from app.config import Settings
from app.db import Database
from app.eta import estimate_eta
from app.geo import SpatialLocationStore

ORDER_ID_PATTERN = re.compile(r"\b(ord_[a-zA-Z0-9]+)\b")


class SupportTools:
    """Read-only grounded tools that query live database and spatial state."""

    def __init__(self, db: Database, locations: SpatialLocationStore, offline_seconds: float = 60.0) -> None:
        self.db = db
        self.locations = locations
        self.offline_seconds = offline_seconds

    def get_order_status(self, order_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            return {"found": False, "order_id": order_id}
        return {
            "found": True,
            "order_id": row["id"],
            "status": row["status"],
            "dispatch_state": row["dispatch_state"],
            "payment_status": row["payment_status"],
            "total": round(float(row["total"]), 2),
            "rider_id": row["rider_id"],
            "is_batched": bool(row["is_batched"]),
            "surge_multiplier": round(float(row["surge_multiplier"]), 2),
            "dispatch_attempts": int(row["dispatch_attempts"]),
            "created_at": row["created_at"],
            "accepted_at": row["accepted_at"],
            "ready_at": row["ready_at"],
            "assigned_at": row["assigned_at"],
            "picked_up_at": row["picked_up_at"],
            "delivered_at": row["delivered_at"],
            "cancelled_at": row["cancelled_at"],
            "pickup_lat": row["pickup_lat"],
            "pickup_lng": row["pickup_lng"],
            "dropoff_lat": row["dropoff_lat"],
            "dropoff_lng": row["dropoff_lng"],
        }

    def get_rider_location_and_eta(self, order_id: str) -> dict[str, Any]:
        order = self.get_order_status(order_id)
        if not order.get("found"):
            return {"found": False, "order_id": order_id}
        rider_id = order.get("rider_id")
        loc = self.locations.get(rider_id, include_offline=True) if rider_id else None
        online = self.locations.is_online(rider_id) if rider_id else False
        eta = estimate_eta(
            order_status=order["status"],
            rider_lat=loc.lat if loc else None,
            rider_lng=loc.lng if loc else None,
            pickup_lat=order["pickup_lat"],
            pickup_lng=order["pickup_lng"],
            dropoff_lat=order["dropoff_lat"],
            dropoff_lng=order["dropoff_lng"],
            rider_speed_kmh=loc.speed_kmh if loc else None,
        )
        return {
            "found": True,
            "order_id": order_id,
            "rider_id": rider_id,
            "rider_online": online,
            "rider_location": (
                {"lat": round(loc.lat, 5), "lng": round(loc.lng, 5), "last_seen_seconds_ago": round(time.time() - loc.updated_at, 1)}
                if loc
                else None
            ),
            "eta": eta,
        }

    def get_order_timeline(self, order_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            events = conn.execute(
                "SELECT event_type, from_status, to_status, metadata_json, created_at FROM order_events WHERE order_id = ? ORDER BY created_at ASC",
                (order_id,),
            ).fetchall()
            expired_offers = conn.execute(
                "SELECT COUNT(*) AS c FROM offers WHERE order_id = ? AND status = 'EXPIRED'",
                (order_id,),
            ).fetchone()["c"]
            rejected_offers = conn.execute(
                "SELECT COUNT(*) AS c FROM offers WHERE order_id = ? AND status = 'REJECTED'",
                (order_id,),
            ).fetchone()["c"]
        return {
            "order_id": order_id,
            "event_count": len(events),
            "expired_offers": int(expired_offers),
            "rejected_offers": int(rejected_offers),
            "events": [
                {
                    "event_type": e["event_type"],
                    "from_status": e["from_status"],
                    "to_status": e["to_status"],
                    "metadata": json.loads(e["metadata_json"] or "{}"),
                    "created_at": e["created_at"],
                }
                for e in events[-15:]
            ],
        }

    def classify_delay_reason(self, order_id: str, now: Optional[float] = None) -> dict[str, Any]:
        """Classify ops delay reason strictly from real timestamps, offers, and rider telemetry."""
        current = now if now is not None else time.time()
        order = self.get_order_status(order_id)
        if not order.get("found"):
            return {"code": "ORDER_NOT_FOUND", "severity": "none", "reason": "Order not found.", "evidence": {}}

        timeline = self.get_order_timeline(order_id)
        status = order["status"]

        if status == "CANCELLED":
            return {"code": "CANCELLED", "severity": "info", "reason": "Order was cancelled.", "evidence": {"status": status}}
        if status == "DELIVERED":
            total_sec = (order["delivered_at"] - order["created_at"]) if order["delivered_at"] else 0
            return {
                "code": "NONE" if total_sec <= 2700 else "DELIVERED_LATE",
                "severity": "none" if total_sec <= 2700 else "low",
                "reason": "Order has already been delivered." if total_sec <= 2700 else f"Delivered in {round(total_sec / 60, 1)} min.",
                "evidence": {"total_duration_seconds": round(total_sec, 1)},
            }

        if status == "PLACED" and order["payment_status"] != "PAID":
            wait_sec = current - order["created_at"]
            return {
                "code": "AWAITING_PAYMENT",
                "severity": "medium" if wait_sec > 120 else "low",
                "reason": f"Order is waiting for payment confirmation ({order['payment_status']}).",
                "evidence": {"payment_status": order["payment_status"], "waiting_seconds": round(wait_sec, 1)},
            }

        if status == "ACCEPTED":
            prep_sec = current - (order["accepted_at"] or order["created_at"])
            if prep_sec > 900:
                return {
                    "code": "RESTAURANT_PREP_DELAY",
                    "severity": "high",
                    "reason": f"Restaurant has been preparing this order for {round(prep_sec / 60, 1)} minutes.",
                    "evidence": {"prep_seconds": round(prep_sec, 1)},
                }
            return {
                "code": "ON_TRACK_PREPARING",
                "severity": "none",
                "reason": "Order is currently being prepared by the restaurant.",
                "evidence": {"prep_seconds": round(prep_sec, 1)},
            }

        if status == "READY" and not order["rider_id"]:
            wait_sec = current - (order["ready_at"] or order["created_at"])
            if timeline["expired_offers"] >= 2 or timeline["rejected_offers"] >= 2:
                return {
                    "code": "OFFER_TIMEOUT_CHURN",
                    "severity": "high",
                    "reason": f"Dispatch offers expired/rejected ({timeline['expired_offers']} expired, {timeline['rejected_offers']} rejected) while finding a rider.",
                    "evidence": {
                        "expired_offers": timeline["expired_offers"],
                        "rejected_offers": timeline["rejected_offers"],
                        "waiting_for_rider_seconds": round(wait_sec, 1),
                    },
                }
            if order["dispatch_state"] == "UNFULFILLED" or wait_sec > 60:
                return {
                    "code": "NO_RIDER_AVAILABLE",
                    "severity": "high",
                    "reason": f"No available online rider has accepted the order yet ({round(wait_sec, 1)}s since READY).",
                    "evidence": {"dispatch_state": order["dispatch_state"], "waiting_for_rider_seconds": round(wait_sec, 1)},
                }
            return {
                "code": "DISPATCH_IN_PROGRESS",
                "severity": "none",
                "reason": "Order is ready and actively being offered to a nearby rider.",
                "evidence": {"dispatch_state": order["dispatch_state"], "waiting_for_rider_seconds": round(wait_sec, 1)},
            }

        # Rider is assigned (READY with rider or PICKED_UP)
        rider_info = self.get_rider_location_and_eta(order_id)
        if not rider_info["rider_online"]:
            return {
                "code": "RIDER_OFFLINE",
                "severity": "high",
                "reason": "Assigned rider has stopped sending location pings (>60s silence).",
                "evidence": {"rider_id": order["rider_id"], "rider_location": rider_info["rider_location"]},
            }

        eta_sec = (rider_info["eta"] or {}).get("eta_seconds")
        elapsed_since_assign = current - (order["assigned_at"] or order["ready_at"] or order["created_at"])
        if status == "PICKED_UP" and elapsed_since_assign > 1200:
            return {
                "code": "TRAFFIC_OR_SLOW_RIDER",
                "severity": "medium",
                "reason": f"Order has been in transit for {round(elapsed_since_assign / 60, 1)} minutes.",
                "evidence": {"transit_seconds": round(elapsed_since_assign, 1), "eta_seconds": eta_sec},
            }

        return {
            "code": "NONE",
            "severity": "none",
            "reason": "Order is progressing normally.",
            "evidence": {"status": status, "eta_seconds": eta_sec, "rider_online": True},
        }


def _persist_delay_classification(db: Database, order_id: str, classification: dict[str, Any]) -> None:
    code = classification.get("code")
    if not code or code == "ORDER_NOT_FOUND":
        return
    with db.transaction() as conn:
        conn.execute(
            "UPDATE orders SET delay_reason = ?, updated_at = ? WHERE id = ?",
            (code, time.time(), order_id),
        )


def _format_grounded_answer(question: str, order: dict[str, Any], rider_info: dict[str, Any], delay: dict[str, Any]) -> str:
    status = order["status"]
    oid = order["order_id"]
    eta = rider_info.get("eta") or {}
    eta_min = eta.get("eta_minutes")
    dist_km = eta.get("distance_km")
    q_low = question.lower()

    if any(k in q_low for k in ("why", "late", "delay", "slow", "taking long", "stuck")):
        eta_part = f" Current estimated ETA is {eta_min} min ({dist_km} km away)." if eta_min is not None and status not in ("DELIVERED", "CANCELLED") else ""
        return (
            f"Order {oid} is currently {status} (dispatch: {order['dispatch_state']}, payment: {order['payment_status']}). "
            f"Delay reason [{delay['code']}]: {delay['reason']}{eta_part}"
        )

    if status == "DELIVERED":
        return f"Order {oid} has status DELIVERED (total {order['total']})."
    if status == "CANCELLED":
        return f"Order {oid} has status CANCELLED."
    if status == "PLACED":
        return (
            f"Order {oid} is currently PLACED and payment status is {order['payment_status']}. "
            f"It will move to ACCEPTED once payment is confirmed."
        )
    if status == "ACCEPTED":
        eta_part = f" Estimated ETA: {eta_min} min." if eta_min is not None else ""
        return f"Order {oid} has status ACCEPTED and is being prepared by the restaurant.{eta_part}"
    if status == "READY":
        if order["rider_id"]:
            rider_state = "online" if rider_info["rider_online"] else "offline"
            eta_part = f" ETA: {eta_min} min ({dist_km} km)." if eta_min is not None else ""
            return f"Order {oid} is READY and assigned to rider {order['rider_id']} ({rider_state}).{eta_part}"
        return f"Order {oid} is READY (dispatch state: {order['dispatch_state']}) and waiting for a nearby rider to accept."
    if status == "PICKED_UP":
        rider_state = "online" if rider_info["rider_online"] else "offline"
        eta_part = f" ETA: {eta_min} min ({dist_km} km remaining)." if eta_min is not None else ""
        return f"Order {oid} is PICKED_UP and on the way with rider {order['rider_id']} ({rider_state}).{eta_part}"

    return f"Order {oid} has status {status}."


async def _try_openai_tool_answer(
    settings: Settings,
    question: str,
    order: dict[str, Any],
    rider_info: dict[str, Any],
    timeline: dict[str, Any],
    delay: dict[str, Any],
) -> Optional[str]:
    if not settings.openai_api_key:
        return None
    system_prompt = (
        "You are Tomato Live customer support. Answer ONLY using the verified tool outputs provided. "
        "Never invent, guess, or alter an order status, ETA, or payment state. Be concise (2-3 sentences)."
    )
    tool_context = json.dumps(
        {
            "get_order_status": order,
            "get_rider_location_and_eta": rider_info,
            "get_order_timeline": {"expired_offers": timeline["expired_offers"], "rejected_offers": timeline["rejected_offers"]},
            "classify_delay_reason": delay,
        }
    )
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                json={
                    "model": settings.openai_model,
                    "temperature": 0.0,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"Question: {question}\n\nVerified tool data:\n{tool_context}"},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"].strip()
            # Guardrail: make sure the real status token appears verbatim so LLM never drifts.
            if order["status"] in text.upper():
                return text
    except Exception:
        return None
    return None


async def answer_support_question(
    db: Database,
    locations: SpatialLocationStore,
    settings: Settings,
    question: str,
    order_id: Optional[str],
    requester_id: str,
    requester_role: str,
) -> dict[str, Any]:
    tools = SupportTools(db=db, locations=locations, offline_seconds=settings.rider_offline_seconds)

    resolved_order_id = order_id
    if not resolved_order_id:
        match = ORDER_ID_PATTERN.search(question)
        if match:
            resolved_order_id = match.group(1)
        elif requester_role == "customer":
            with db.read() as conn:
                latest = conn.execute(
                    "SELECT id FROM orders WHERE customer_id = ? ORDER BY created_at DESC LIMIT 1",
                    (requester_id,),
                ).fetchone()
                if latest:
                    resolved_order_id = latest["id"]

    if not resolved_order_id:
        return {
            "answer": "Please provide your order ID so I can look up its real-time status from our system.",
            "order_id": None,
            "status": None,
            "grounded": True,
            "mode": "tool-calling-deterministic",
            "tool_calls": [],
            "delay_classification": None,
        }

    order_status = tools.get_order_status(resolved_order_id)
    tool_calls = [{"tool": "get_order_status", "arguments": {"order_id": resolved_order_id}, "result": order_status}]

    if not order_status.get("found"):
        return {
            "answer": f"I could not find an order with ID '{resolved_order_id}'. I cannot report a status for an unknown order.",
            "order_id": resolved_order_id,
            "status": None,
            "grounded": True,
            "mode": "tool-calling-deterministic",
            "tool_calls": tool_calls,
            "delay_classification": {"code": "ORDER_NOT_FOUND", "severity": "none", "reason": "Order not found.", "evidence": {}},
        }

    # Verify customer ownership if not admin/ops
    with db.read() as conn:
        owner_row = conn.execute(
            "SELECT customer_id, restaurant_id, rider_id FROM orders WHERE id = ?",
            (resolved_order_id,),
        ).fetchone()
    if requester_role == "customer" and owner_row["customer_id"] != requester_id:
        return {
            "answer": "You do not have permission to view details for that order.",
            "order_id": resolved_order_id,
            "status": None,
            "grounded": True,
            "mode": "tool-calling-deterministic",
            "tool_calls": [{"tool": "get_order_status", "arguments": {"order_id": resolved_order_id}, "result": {"found": True, "authorized": False}}],
            "delay_classification": None,
        }

    rider_info = tools.get_rider_location_and_eta(resolved_order_id)
    timeline = tools.get_order_timeline(resolved_order_id)
    delay = tools.classify_delay_reason(resolved_order_id)
    _persist_delay_classification(db, resolved_order_id, delay)

    tool_calls.extend(
        [
            {"tool": "get_rider_location_and_eta", "arguments": {"order_id": resolved_order_id}, "result": rider_info},
            {
                "tool": "get_order_timeline",
                "arguments": {"order_id": resolved_order_id},
                "result": {
                    "event_count": timeline["event_count"],
                    "expired_offers": timeline["expired_offers"],
                    "rejected_offers": timeline["rejected_offers"],
                },
            },
            {"tool": "classify_delay_reason", "arguments": {"order_id": resolved_order_id}, "result": delay},
        ]
    )

    llm_answer = await _try_openai_tool_answer(settings, question, order_status, rider_info, timeline, delay)
    if llm_answer is not None:
        answer = llm_answer
        mode = f"llm:{settings.openai_model}+tools"
    else:
        answer = _format_grounded_answer(question, order_status, rider_info, delay)
        mode = "tool-calling-deterministic"

    return {
        "answer": answer,
        "order_id": resolved_order_id,
        "status": order_status["status"],
        "payment_status": order_status["payment_status"],
        "dispatch_state": order_status["dispatch_state"],
        "eta": rider_info.get("eta"),
        "grounded": True,
        "mode": mode,
        "tool_calls": tool_calls,
        "delay_classification": delay,
    }
