from __future__ import annotations

import time
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from app.errors import AppError
from app.eta import estimate_eta
from app.schemas import RiderLocationRequest
from app.security import AuthUser, get_current_user

router = APIRouter(tags=["Riders & Dispatch"])


@router.post("/api/riders/{rider_id}/location")
async def update_rider_location(
    rider_id: str,
    payload: RiderLocationRequest,
    request: Request,
    user: AuthUser = Depends(get_current_user),
):
    if user.role not in {"rider", "admin"}:
        raise AppError("FORBIDDEN", "Only riders or admins can post rider locations.", status_code=403)
    if user.role == "rider" and user.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only update their own location.", status_code=403)

    db = request.app.state.db
    locations = request.app.state.locations
    realtime = request.app.state.realtime

    with db.read() as conn:
        rider = conn.execute("SELECT id FROM riders WHERE id = ?", (rider_id,)).fetchone()
        if rider is None:
            raise AppError("RIDER_NOT_FOUND", f"Rider '{rider_id}' not found.", status_code=404)
        active_orders = conn.execute(
            """
            SELECT id, status, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng
            FROM orders
            WHERE rider_id = ? AND status IN ('READY', 'PICKED_UP')
            """,
            (rider_id,),
        ).fetchall()

    now = payload.timestamp if payload.timestamp is not None else time.time()
    state = locations.update(
        rider_id=rider_id,
        lat=payload.lat,
        lng=payload.lng,
        ts=now,
        speed_kmh=payload.speed_kmh,
        heading_deg=payload.heading_deg,
    )

    # Publish realtime location + recalculated ETA to every active order assigned to this rider.
    published_orders = 0
    for order in active_orders:
        eta = estimate_eta(
            order_status=order["status"],
            rider_lat=state.lat,
            rider_lng=state.lng,
            pickup_lat=order["pickup_lat"],
            pickup_lng=order["pickup_lng"],
            dropoff_lat=order["dropoff_lat"],
            dropoff_lng=order["dropoff_lng"],
            rider_speed_kmh=state.speed_kmh,
        )
        await realtime.publish(
            order["id"],
            "location",
            {
                "order_id": order["id"],
                "rider_id": rider_id,
                "status": order["status"],
                "lat": state.lat,
                "lng": state.lng,
                "speed_kmh": round(state.speed_kmh, 1) if state.speed_kmh is not None else None,
                "heading_deg": round(state.heading_deg, 1) if state.heading_deg is not None else None,
                "eta": eta,
                "updated_at": state.updated_at,
            },
        )
        published_orders += 1

    return {
        "rider_id": rider_id,
        "lat": state.lat,
        "lng": state.lng,
        "speed_kmh": round(state.speed_kmh, 1) if state.speed_kmh is not None else None,
        "heading_deg": round(state.heading_deg, 1) if state.heading_deg is not None else None,
        "online": locations.is_online(rider_id),
        "updated_at": state.updated_at,
        "notified_orders": published_orders,
    }


@router.get("/api/riders/nearby")
async def get_nearby_riders(
    request: Request,
    lat: float = Query(..., ge=-90.0, le=90.0),
    lng: float = Query(..., ge=-180.0, le=180.0),
    radius_km: float = Query(default=5.0, gt=0.0, le=100.0),
    user: AuthUser = Depends(get_current_user),
):
    locations = request.app.state.locations
    nearby = locations.find_nearby(lat, lng, radius_km=radius_km)
    return {
        "count": len(nearby),
        "radius_km": radius_km,
        "riders": [
            {
                "rider_id": state.rider_id,
                "lat": state.lat,
                "lng": state.lng,
                "distance_km": round(dist, 3),
                "speed_kmh": round(state.speed_kmh, 1) if state.speed_kmh is not None else None,
                "updated_at": state.updated_at,
            }
            for state, dist in nearby
        ],
    }


@router.get("/api/riders/{rider_id}/offers")
async def list_rider_offers(
    rider_id: str,
    request: Request,
    include_history: bool = Query(default=False),
    user: AuthUser = Depends(get_current_user),
):
    """Test hook contract: returns `{"offers": [{"offer_id", "order_id", ...}]}`."""
    if user.role not in {"rider", "admin"}:
        raise AppError("FORBIDDEN", "Only riders or admins can inspect rider offers.", status_code=403)
    if user.role == "rider" and user.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only view their own offers.", status_code=403)

    db = request.app.state.db
    now = time.time()
    with db.read() as conn:
        if include_history:
            rows = conn.execute(
                "SELECT * FROM offers WHERE rider_id = ? ORDER BY created_at DESC LIMIT 50",
                (rider_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM offers
                WHERE rider_id = ? AND status = 'PENDING' AND expires_at > ?
                ORDER BY created_at ASC
                """,
                (rider_id, now),
            ).fetchall()

    return {
        "offers": [
            {
                "offer_id": r["id"],
                "order_id": r["order_id"],
                "status": r["status"],
                "distance_km": r["distance_km"],
                "is_batched": bool(r["is_batched"]),
                "surge_multiplier": r["surge_multiplier"],
                "expires_at": r["expires_at"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    }


@router.post("/api/riders/{rider_id}/offers/{offer_id}/accept")
async def accept_rider_offer(
    rider_id: str,
    offer_id: str,
    request: Request,
    user: AuthUser = Depends(get_current_user),
):
    if user.role not in {"rider", "admin"}:
        raise AppError("FORBIDDEN", "Only riders or admins can accept offers.", status_code=403)
    if user.role == "rider" and user.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only accept their own offers.", status_code=403)

    dispatch = request.app.state.dispatch
    return await dispatch.accept_offer(rider_id=rider_id, offer_id=offer_id)


@router.post("/api/riders/{rider_id}/offers/{offer_id}/reject")
async def reject_rider_offer(
    rider_id: str,
    offer_id: str,
    request: Request,
    user: AuthUser = Depends(get_current_user),
):
    if user.role not in {"rider", "admin"}:
        raise AppError("FORBIDDEN", "Only riders or admins can reject offers.", status_code=403)
    if user.role == "rider" and user.id != rider_id:
        raise AppError("FORBIDDEN", "Riders can only reject their own offers.", status_code=403)

    dispatch = request.app.state.dispatch
    return await dispatch.reject_offer(rider_id=rider_id, offer_id=offer_id)
