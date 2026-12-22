from __future__ import annotations

import math
import time
import uuid

from fastapi import APIRouter, Request

from app.errors import AppError
from app.schemas import EvalActorsRequest
from app.security import create_access_token

router = APIRouter(tags=["Evaluation Hooks"])


@router.post("/api/eval/actors")
async def create_eval_actors(payload: EvalActorsRequest, request: Request):
    """Exact evaluation test hook enabled via ENABLE_EVAL_HOOKS=true.

    Creates isolated riders, restaurants, and customers near the requested coordinates
    and returns signed JWT tokens matching the evaluator contract.
    """
    settings = request.app.state.settings
    if not settings.enable_eval_hooks:
        raise AppError("EVAL_HOOKS_DISABLED", "Evaluation hooks are disabled in this environment.", status_code=403)

    db = request.app.state.db
    locations = request.app.state.locations
    now = time.time()

    base_lat = payload.near.lat if payload.near else settings.default_lat
    base_lng = payload.near.lng if payload.near else settings.default_lng

    riders_out = []
    restaurants_out = []
    customers_out = []
    rider_locs_to_seed = []

    with db.transaction() as conn:
        for i in range(payload.riders):
            rider_id = f"rdr_{uuid.uuid4().hex[:10]}"
            name = f"Eval Rider {i + 1}"
            # Spread riders slightly around `near` (~50-250m) if coordinates were provided
            angle = (2 * math.pi * i) / max(1, payload.riders)
            ring = 0.0005 + (i % 5) * 0.0004
            lat = base_lat + math.sin(angle) * ring
            lng = base_lng + math.cos(angle) * ring

            conn.execute(
                "INSERT INTO users (id, email, password_hash, name, role, created_at) VALUES (?, NULL, NULL, ?, 'rider', ?)",
                (rider_id, name, now),
            )
            conn.execute(
                """
                INSERT INTO riders (id, user_id, name, capacity, active_orders_count, is_online, lat, lng, last_seen_at, created_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (rider_id, rider_id, name, payload.rider_capacity, 1 if payload.near else 0, lat if payload.near else None, lng if payload.near else None, now if payload.near else None, now),
            )
            if payload.near:
                rider_locs_to_seed.append((rider_id, lat, lng))

            riders_out.append(
                {
                    "id": rider_id,
                    "token": create_access_token(rider_id, "rider", name=name),
                    "capacity": payload.rider_capacity,
                }
            )

        for i in range(payload.restaurants):
            restaurant_id = f"rst_{uuid.uuid4().hex[:10]}"
            name = f"Eval Restaurant {i + 1}"
            angle = (2 * math.pi * i) / max(1, payload.restaurants)
            lat = base_lat + math.sin(angle) * 0.0003
            lng = base_lng + math.cos(angle) * 0.0003

            conn.execute(
                "INSERT INTO users (id, email, password_hash, name, role, created_at) VALUES (?, NULL, NULL, ?, 'restaurant', ?)",
                (restaurant_id, name, now),
            )
            conn.execute(
                "INSERT INTO restaurants (id, owner_user_id, name, lat, lng, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (restaurant_id, restaurant_id, name, lat, lng, now),
            )
            restaurants_out.append(
                {
                    "id": restaurant_id,
                    "token": create_access_token(restaurant_id, "restaurant", name=name),
                }
            )

        for i in range(payload.customers):
            customer_id = f"cst_{uuid.uuid4().hex[:10]}"
            name = f"Eval Customer {i + 1}"
            conn.execute(
                "INSERT INTO users (id, email, password_hash, name, role, created_at) VALUES (?, NULL, NULL, ?, 'customer', ?)",
                (customer_id, name, now),
            )
            customers_out.append(
                {
                    "id": customer_id,
                    "token": create_access_token(customer_id, "customer", name=name),
                }
            )

    for rider_id, lat, lng in rider_locs_to_seed:
        state = locations.update(rider_id, lat, lng, ts=now)
        state.dirty = False

    return {
        "riders": riders_out,
        "restaurants": restaurants_out,
        "customers": customers_out,
    }
