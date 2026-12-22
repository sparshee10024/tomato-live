from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, Request

from app.errors import AppError
from app.schemas import AuthResponse, LoginRequest, RegisterRequest
from app.security import AuthUser, create_access_token, get_current_user, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["Auth"])


@router.post("/register", response_model=AuthResponse, status_code=201)
async def register(payload: RegisterRequest, request: Request) -> AuthResponse:
    db = request.app.state.db
    locations = request.app.state.locations
    settings = request.app.state.settings
    now = time.time()
    email = payload.email.strip().lower()
    user_id = f"usr_{uuid.uuid4().hex[:12]}"
    restaurant_id = None
    rider_id = None

    with db.transaction() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing is not None:
            raise AppError("EMAIL_EXISTS", "An account with this email already exists.", status_code=409)

        conn.execute(
            "INSERT INTO users (id, email, password_hash, name, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, email, hash_password(payload.password), payload.name.strip(), payload.role, now),
        )

        lat = payload.lat if payload.lat is not None else settings.default_lat
        lng = payload.lng if payload.lng is not None else settings.default_lng

        if payload.role == "restaurant":
            restaurant_id = f"rst_{uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO restaurants (id, owner_user_id, name, lat, lng, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (restaurant_id, user_id, payload.name.strip(), lat, lng, now),
            )
        elif payload.role == "rider":
            rider_id = f"rdr_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO riders (id, user_id, name, capacity, active_orders_count, is_online, lat, lng, last_seen_at, created_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    rider_id,
                    user_id,
                    payload.name.strip(),
                    payload.capacity,
                    1 if (payload.lat is not None and payload.lng is not None) else 0,
                    payload.lat,
                    payload.lng,
                    now if (payload.lat is not None and payload.lng is not None) else None,
                    now,
                ),
            )

    if rider_id and payload.lat is not None and payload.lng is not None:
        locations.update(rider_id, payload.lat, payload.lng, ts=now)

    # For riders/restaurants, issue token whose sub matches their entity ID so ownership checks stay intuitive.
    token_subject = rider_id or restaurant_id or user_id
    token = create_access_token(token_subject, payload.role, name=payload.name.strip())
    return AuthResponse(
        token=token,
        user_id=token_subject,
        role=payload.role,
        name=payload.name.strip(),
        restaurant_id=restaurant_id,
        rider_id=rider_id,
    )


@router.post("/login", response_model=AuthResponse)
async def login(payload: LoginRequest, request: Request) -> AuthResponse:
    db = request.app.state.db
    email = payload.email.strip().lower()
    with db.read() as conn:
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is None or not user["password_hash"] or not verify_password(payload.password, user["password_hash"]):
            raise AppError("INVALID_CREDENTIALS", "Invalid email or password.", status_code=401)
        restaurant_id = None
        rider_id = None
        if user["role"] == "restaurant":
            r = conn.execute("SELECT id FROM restaurants WHERE owner_user_id = ?", (user["id"],)).fetchone()
            restaurant_id = r["id"] if r else None
        elif user["role"] == "rider":
            r = conn.execute("SELECT id FROM riders WHERE user_id = ?", (user["id"],)).fetchone()
            rider_id = r["id"] if r else None

    token_subject = rider_id or restaurant_id or user["id"]
    token = create_access_token(token_subject, user["role"], name=user["name"])
    return AuthResponse(
        token=token,
        user_id=token_subject,
        role=user["role"],
        name=user["name"],
        restaurant_id=restaurant_id,
        rider_id=rider_id,
    )


@router.get("/me")
async def me(user: AuthUser = Depends(get_current_user)) -> dict:
    return {"id": user.id, "role": user.role, "name": user.name}
