from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse

from app.db import record_order_event, serialize_order
from app.errors import AppError
from app.eta import estimate_eta
from app.realtime import format_sse
from app.schemas import CreateOrderRequest, UpdateOrderStatusRequest
from app.security import AuthUser, decode_access_token, get_current_user
from app.state_machine import validate_transition

router = APIRouter(tags=["Orders & Tracking"])


def _canonical_hash(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _order_with_tracking(order_row, locations) -> dict:
    rider_id = order_row["rider_id"]
    loc = locations.get(rider_id, include_offline=True) if rider_id else None
    rider_loc = (
        {
            "lat": loc.lat,
            "lng": loc.lng,
            "speed_kmh": round(loc.speed_kmh, 1) if loc.speed_kmh is not None else None,
            "heading_deg": round(loc.heading_deg, 1) if loc.heading_deg is not None else None,
            "online": locations.is_online(rider_id),
            "updated_at": loc.updated_at,
        }
        if loc
        else None
    )
    eta = estimate_eta(
        order_status=order_row["status"],
        rider_lat=loc.lat if loc else None,
        rider_lng=loc.lng if loc else None,
        pickup_lat=order_row["pickup_lat"],
        pickup_lng=order_row["pickup_lng"],
        dropoff_lat=order_row["dropoff_lat"],
        dropoff_lng=order_row["dropoff_lng"],
        rider_speed_kmh=loc.speed_kmh if loc else None,
    )
    return serialize_order(order_row, eta=eta, rider_location=rider_loc)


def _check_order_read_access(order_row, user: AuthUser) -> None:
    if user.role == "admin":
        return
    if user.role == "customer" and order_row["customer_id"] == user.id:
        return
    if user.role == "restaurant" and order_row["restaurant_id"] == user.id:
        return
    if user.role == "rider" and order_row["rider_id"] == user.id:
        return
    raise AppError("FORBIDDEN", "You do not have access to this order.", status_code=403)


@router.post("/api/orders", status_code=201)
async def create_order(
    payload: CreateOrderRequest,
    request: Request,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: AuthUser = Depends(get_current_user),
):
    if user.role not in {"customer", "admin"}:
        raise AppError("FORBIDDEN", "Only customers or admins can create orders.", status_code=403)

    db = request.app.state.db
    locations = request.app.state.locations
    settings = request.app.state.settings
    dispatch = request.app.state.dispatch

    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise AppError("INVALID_IDEMPOTENCY_KEY", "Idempotency-Key header cannot be empty.", status_code=400)

    req_dict = payload.model_dump(mode="json")
    req_hash = _canonical_hash(req_dict)
    scope_key = f"{user.id}:{idempotency_key}" if idempotency_key else None

    # Compute total server-side from items when provided; otherwise accept provided total.
    if payload.items:
        computed_total = sum(item.price * item.quantity for item in payload.items)
        total = round(computed_total, 2)
    elif payload.total is not None:
        total = round(float(payload.total), 2)
    else:
        raise AppError("VALIDATION_ERROR", "Provide either 'items' or 'total' when creating an order.", status_code=422)

    surge = dispatch.compute_surge_metrics()
    now = time.time()

    with db.transaction() as conn:
        if scope_key is not None:
            existing_key = conn.execute(
                "SELECT request_hash, response_json, status_code, order_id FROM idempotency_keys WHERE scope_key = ?",
                (scope_key,),
            ).fetchone()
            if existing_key is not None:
                if existing_key["request_hash"] != req_hash:
                    raise AppError(
                        "IDEMPOTENCY_KEY_CONFLICT",
                        "Idempotency-Key was already used with a different request payload.",
                        status_code=409,
                    )
                stored_order = conn.execute("SELECT * FROM orders WHERE id = ?", (existing_key["order_id"],)).fetchone()
                body = _order_with_tracking(stored_order, locations) if stored_order else json.loads(existing_key["response_json"])
                return JSONResponse(
                    status_code=200,
                    content=body,
                    headers={"X-Idempotency-Replayed": "true"},
                )

        # Resolve restaurant & coordinates
        restaurant_id = payload.restaurant_id
        rest_row = None
        if restaurant_id:
            rest_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
        else:
            rest_row = conn.execute("SELECT * FROM restaurants ORDER BY created_at DESC LIMIT 1").fetchone()
            if rest_row:
                restaurant_id = rest_row["id"]
            else:
                restaurant_id = f"rst_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO restaurants (id, owner_user_id, name, lat, lng, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        restaurant_id,
                        restaurant_id,
                        "Tomato Kitchen",
                        payload.pickup.lat if payload.pickup else settings.default_lat,
                        payload.pickup.lng if payload.pickup else settings.default_lng,
                        now,
                    ),
                )
                rest_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()

        pickup_lat = payload.pickup.lat if payload.pickup else (float(rest_row["lat"]) if rest_row else settings.default_lat)
        pickup_lng = payload.pickup.lng if payload.pickup else (float(rest_row["lng"]) if rest_row else settings.default_lng)
        dropoff_lat = payload.dropoff.lat if payload.dropoff else (pickup_lat + 0.015)
        dropoff_lng = payload.dropoff.lng if payload.dropoff else (pickup_lng + 0.012)

        order_id = f"ord_{uuid.uuid4().hex[:12]}"
        items_json = json.dumps([item.model_dump() for item in payload.items])

        conn.execute(
            """
            INSERT INTO orders (
                id, customer_id, restaurant_id, status, dispatch_state, payment_status,
                total, currency, items_json, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng,
                delivery_address, notes, surge_multiplier, created_at, updated_at
            )
            VALUES (?, ?, ?, 'PLACED', 'NONE', 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_id,
                user.id,
                restaurant_id,
                total,
                payload.currency,
                items_json,
                pickup_lat,
                pickup_lng,
                dropoff_lat,
                dropoff_lng,
                payload.delivery_address,
                payload.notes,
                surge["surge_multiplier"],
                now,
                now,
            ),
        )
        record_order_event(
            conn,
            order_id,
            "order.placed",
            from_status=None,
            to_status="PLACED",
            actor_id=user.id,
            actor_role=user.role,
            metadata={"total": total, "surge_multiplier": surge["surge_multiplier"]},
            created_at=now,
        )
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        response_body = _order_with_tracking(row, locations)

        if scope_key is not None:
            conn.execute(
                """
                INSERT INTO idempotency_keys (scope_key, request_hash, order_id, response_json, status_code, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (scope_key, req_hash, order_id, json.dumps(response_body), 201, now),
            )

    return JSONResponse(status_code=201, content=response_body)


@router.get("/api/orders")
async def list_orders(
    request: Request,
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: AuthUser = Depends(get_current_user),
):
    db = request.app.state.db
    locations = request.app.state.locations
    clauses: list[str] = []
    params: list = []

    if user.role == "customer":
        clauses.append("customer_id = ?")
        params.append(user.id)
    elif user.role == "restaurant":
        clauses.append("restaurant_id = ?")
        params.append(user.id)
    elif user.role == "rider":
        clauses.append("rider_id = ?")
        params.append(user.id)

    if status:
        clauses.append("status = ?")
        params.append(status.upper())

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with db.read() as conn:
        rows = conn.execute(f"SELECT * FROM orders {where} ORDER BY created_at DESC LIMIT ?", params).fetchall()
    return {"orders": [_order_with_tracking(r, locations) for r in rows]}


@router.get("/api/orders/{order_id}")
async def get_order(order_id: str, request: Request, user: AuthUser = Depends(get_current_user)):
    db = request.app.state.db
    locations = request.app.state.locations
    with db.read() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise AppError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)
    _check_order_read_access(row, user)
    return _order_with_tracking(row, locations)


@router.post("/api/orders/{order_id}/status")
async def update_order_status(
    order_id: str,
    payload: UpdateOrderStatusRequest,
    request: Request,
    user: AuthUser = Depends(get_current_user),
):
    db = request.app.state.db
    locations = request.app.state.locations
    dispatch = request.app.state.dispatch
    realtime = request.app.state.realtime

    now = time.time()
    target = payload.status.upper().strip()
    enqueue_dispatch = False
    should_publish = False
    previous_status = None
    response_body = None

    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise AppError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)

        # Ownership checks
        if user.role == "customer" and row["customer_id"] != user.id:
            raise AppError("FORBIDDEN", "Customers can only update their own orders.", status_code=403)
        if user.role == "restaurant" and row["restaurant_id"] != user.id:
            raise AppError("FORBIDDEN", "Restaurants can only update their own orders.", status_code=403)
        if user.role == "rider" and row["rider_id"] != user.id:
            raise AppError("FORBIDDEN", "Riders can only update orders assigned to them.", status_code=403)

        previous_status = row["status"]
        changed = validate_transition(
            current_status=row["status"],
            target_status=target,
            actor_role=user.role,
            payment_status=row["payment_status"],
            has_assigned_rider=row["rider_id"] is not None,
        )

        if not changed:
            response_body = _order_with_tracking(row, locations)
        else:
            ts_column_map = {
                "ACCEPTED": "accepted_at",
                "READY": "ready_at",
                "PICKED_UP": "picked_up_at",
                "DELIVERED": "delivered_at",
                "CANCELLED": "cancelled_at",
            }
            ts_col = ts_column_map.get(target)
            if ts_col:
                conn.execute(
                    f"UPDATE orders SET status = ?, {ts_col} = ?, updated_at = ? WHERE id = ?",
                    (target, now, now, order_id),
                )
            else:
                conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (target, now, order_id))

            # Release rider capacity on completion or cancellation
            if target in ("DELIVERED", "CANCELLED") and row["rider_id"]:
                dispatch.release_rider_order(conn, row["rider_id"])

            if target == "CANCELLED":
                conn.execute(
                    "UPDATE offers SET status = 'CANCELLED', responded_at = ? WHERE order_id = ? AND status = 'PENDING'",
                    (now, order_id),
                )
                conn.execute(
                    "UPDATE dispatch_jobs SET status = 'DONE', updated_at = ? WHERE order_id = ? AND status IN ('PENDING', 'PROCESSING')",
                    (now, order_id),
                )

            if target == "READY":
                enqueue_dispatch = True

            record_order_event(
                conn,
                order_id,
                f"order.{target.lower()}",
                from_status=previous_status,
                to_status=target,
                actor_id=user.id,
                actor_role=user.role,
                metadata={"reason": payload.reason} if payload.reason else {},
                created_at=now,
            )
            updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            response_body = _order_with_tracking(updated, locations)
            should_publish = True

    # Enqueue dispatch strictly OUTSIDE the DB transaction and NEVER run dispatch inline.
    if enqueue_dispatch:
        dispatch.enqueue_order(order_id)

    if should_publish and response_body is not None:
        await realtime.publish(
            order_id,
            "status",
            {
                "order_id": order_id,
                "from_status": previous_status,
                "status": response_body["status"],
                "dispatch_state": response_body["dispatch_state"],
                "rider_id": response_body["rider_id"],
                "eta": response_body.get("eta"),
                "rider_location": response_body.get("rider_location"),
            },
        )

    return response_body


@router.get("/api/orders/{order_id}/track")
async def track_order_sse(
    order_id: str,
    request: Request,
    once: bool = Query(default=False, description="Send initial snapshot and close (useful for quick probes)"),
    user: AuthUser = Depends(get_current_user),
):
    db = request.app.state.db
    locations = request.app.state.locations
    realtime = request.app.state.realtime

    with db.read() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise AppError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)
    _check_order_read_access(row, user)

    initial_snapshot = _order_with_tracking(row, locations)

    async def event_stream():
        queue = await realtime.subscribe(order_id)
        try:
            yield format_sse("snapshot", initial_snapshot)
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield format_sse(event["event"], event["data"])
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            await realtime.unsubscribe(order_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.websocket("/ws/orders/{order_id}/track")
async def track_order_ws(websocket: WebSocket, order_id: str):
    token = websocket.query_params.get("token")
    if not token:
        auth = websocket.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth.split(" ", 1)[1].strip()
    if not token:
        await websocket.close(code=4401)
        return

    try:
        user = decode_access_token(token)
    except AppError:
        await websocket.close(code=4401)
        return

    db = websocket.app.state.db
    locations = websocket.app.state.locations
    realtime = websocket.app.state.realtime

    with db.read() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        await websocket.close(code=4404)
        return
    try:
        _check_order_read_access(row, user)
    except AppError:
        await websocket.close(code=4403)
        return

    await websocket.accept()
    queue = await realtime.subscribe(order_id)
    try:
        await websocket.send_json({"event": "snapshot", "data": _order_with_tracking(row, locations)})
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15.0)
                await websocket.send_json(event)
            except asyncio.TimeoutError:
                await websocket.send_json({"event": "ping", "timestamp": time.time()})
    except WebSocketDisconnect:
        pass
    finally:
        await realtime.unsubscribe(order_id, queue)
