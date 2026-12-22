from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE,
    password_hash TEXT,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('customer', 'restaurant', 'rider', 'admin')),
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY,
    owner_user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    address TEXT DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS riders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 2 CHECK (capacity >= 1),
    active_orders_count INTEGER NOT NULL DEFAULT 0 CHECK (active_orders_count >= 0),
    is_online INTEGER NOT NULL DEFAULT 0,
    lat REAL,
    lng REAL,
    speed_kmh REAL,
    heading_deg REAL,
    last_seen_at REAL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    rider_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED')),
    dispatch_state TEXT NOT NULL DEFAULT 'NONE' CHECK (dispatch_state IN ('NONE', 'QUEUED', 'OFFERING', 'ASSIGNED', 'UNFULFILLED')),
    payment_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (payment_status IN ('PENDING', 'PAID', 'FAILED', 'REFUNDED')),
    total REAL NOT NULL CHECK (total >= 0),
    currency TEXT NOT NULL DEFAULT 'INR',
    items_json TEXT NOT NULL DEFAULT '[]',
    pickup_lat REAL NOT NULL,
    pickup_lng REAL NOT NULL,
    dropoff_lat REAL NOT NULL,
    dropoff_lng REAL NOT NULL,
    delivery_address TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    surge_multiplier REAL NOT NULL DEFAULT 1.0,
    is_batched INTEGER NOT NULL DEFAULT 0,
    dispatch_attempts INTEGER NOT NULL DEFAULT 0,
    delay_reason TEXT,
    created_at REAL NOT NULL,
    accepted_at REAL,
    ready_at REAL,
    assigned_at REAL,
    picked_up_at REAL,
    delivered_at REAL,
    cancelled_at REAL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_restaurant ON orders(restaurant_id);
CREATE INDEX IF NOT EXISTS idx_orders_rider ON orders(rider_id);

-- Defense-in-depth invariant: at the database engine level, one order can have at most ONE assignment row.
CREATE TABLE IF NOT EXISTS order_assignments (
    order_id TEXT PRIMARY KEY,
    rider_id TEXT NOT NULL,
    offer_id TEXT NOT NULL,
    is_batched INTEGER NOT NULL DEFAULT 0,
    assigned_at REAL NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id)
);

CREATE TABLE IF NOT EXISTS order_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    actor_id TEXT,
    actor_role TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id)
);

CREATE INDEX IF NOT EXISTS idx_order_events_order ON order_events(order_id, created_at);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    scope_key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    order_id TEXT NOT NULL,
    response_json TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS offers (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    rider_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'CANCELLED')),
    distance_km REAL NOT NULL DEFAULT 0.0,
    score REAL NOT NULL DEFAULT 0.0,
    is_batched INTEGER NOT NULL DEFAULT 0,
    surge_multiplier REAL NOT NULL DEFAULT 1.0,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    responded_at REAL,
    FOREIGN KEY (order_id) REFERENCES orders(id),
    FOREIGN KEY (rider_id) REFERENCES riders(id)
);

CREATE INDEX IF NOT EXISTS idx_offers_rider_status ON offers(rider_id, status, expires_at);
CREATE INDEX IF NOT EXISTS idx_offers_order_status ON offers(order_id, status);
CREATE INDEX IF NOT EXISTS idx_offers_expiry ON offers(status, expires_at);

CREATE TABLE IF NOT EXISTS dispatch_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'PROCESSING', 'DONE', 'FAILED')),
    attempt INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    last_error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id)
);

CREATE INDEX IF NOT EXISTS idx_dispatch_jobs_pending ON dispatch_jobs(status, available_at);

CREATE TABLE IF NOT EXISTS webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    order_id TEXT,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    processed_at REAL NOT NULL
);
"""


class Database:
    """Thread-safe SQLite (WAL) database wrapper with atomic BEGIN IMMEDIATE write transactions."""

    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute an atomic write transaction serialized with BEGIN IMMEDIATE."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def serialize_order(row: sqlite3.Row | dict[str, Any], eta: Optional[dict[str, Any]] = None, rider_location: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    data = dict(row)
    items = json.loads(data.get("items_json") or "[]")
    result: dict[str, Any] = {
        "id": data["id"],
        "status": data["status"],
        "total": round(float(data["total"]), 2),
        "currency": data.get("currency", "INR"),
        "customer_id": data["customer_id"],
        "restaurant_id": data["restaurant_id"],
        "rider_id": data.get("rider_id"),
        "dispatch_state": data.get("dispatch_state", "NONE"),
        "payment_status": data.get("payment_status", "PENDING"),
        "items": items,
        "pickup": {"lat": data["pickup_lat"], "lng": data["pickup_lng"]},
        "dropoff": {"lat": data["dropoff_lat"], "lng": data["dropoff_lng"]},
        "delivery_address": data.get("delivery_address", ""),
        "notes": data.get("notes", ""),
        "surge_multiplier": round(float(data.get("surge_multiplier", 1.0)), 2),
        "is_batched": bool(data.get("is_batched", 0)),
        "dispatch_attempts": int(data.get("dispatch_attempts", 0)),
        "delay_reason": data.get("delay_reason"),
        "created_at": data["created_at"],
        "accepted_at": data.get("accepted_at"),
        "ready_at": data.get("ready_at"),
        "assigned_at": data.get("assigned_at"),
        "picked_up_at": data.get("picked_up_at"),
        "delivered_at": data.get("delivered_at"),
        "cancelled_at": data.get("cancelled_at"),
        "updated_at": data["updated_at"],
    }
    if eta is not None:
        result["eta"] = eta
    if rider_location is not None:
        result["rider_location"] = rider_location
    return result


def record_order_event(
    conn: sqlite3.Connection,
    order_id: str,
    event_type: str,
    from_status: Optional[str] = None,
    to_status: Optional[str] = None,
    actor_id: Optional[str] = None,
    actor_role: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    created_at: Optional[float] = None,
) -> None:
    conn.execute(
        """
        INSERT INTO order_events (order_id, event_type, from_status, to_status, actor_id, actor_role, metadata_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id,
            event_type,
            from_status,
            to_status,
            actor_id,
            actor_role,
            json.dumps(metadata or {}),
            created_at if created_at is not None else time.time(),
        ),
    )
