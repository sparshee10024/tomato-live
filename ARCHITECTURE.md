# Tomato Live — Architecture & Design Walkthrough

This document explains how Tomato Live is structured, the invariants it guarantees under concurrency, and how it scales beyond a single node.

---

## 1. System Architecture

```mermaid
flowchart LR
    C[Customer / Restaurant / Rider] --> API[FastAPI Order & Rider API]
    P[Payment Provider] -->|HMAC Webhook| API
    API --> DB[(SQLite WAL / Postgres)]
    API --> GEO[Spatial Grid Index / Redis GEO]
    API -->|Enqueue READY job| Q[(Persistent dispatch_jobs Queue)]
    Q --> W[Async Dispatch Worker Pool]
    W --> GEO
    W --> DB
    S[Offer Expiry & Offline Sweeper] --> DB
    S -->|Re-enqueue expired| Q
    API -->|Publish status & ETA| RT[RealtimeBroker Pub/Sub]
    W -->|Publish dispatch events| RT
    RT --> SSE[SSE & WebSocket Gateway]
    SSE --> C
```

**Single deployable, clear modules:**
- `app/main.py` — FastAPI app, lifespan lifecycle, middleware (`RateLimitMiddleware`, request ID), error handlers.
- `app/security.py` — JWT auth/RBAC, PBKDF2 password hashing, HMAC-SHA256 webhook signature & replay verification.
- `app/state_machine.py` — Strict order state transition graph and role/payment guards.
- `app/geo.py` — O(1) grid spatial index, Haversine distance, compass bearing, batch detour calc, 60s offline detection, dirty-tracking.
- `app/dispatch.py` — Queue-driven async dispatch workers, offer expiry sweeper, location maintenance loop, surge-aware scorer, route batcher, and atomic offer acceptance.
- `app/eta.py` — Road-factor distance (`1.3×`) + smoothed velocity ETA model.
- `app/realtime.py` — Asyncio Pub/Sub hub feeding SSE (`GET /api/orders/:id/track`) and WebSocket (`WS /ws/orders/:id/track`) with slow-consumer drop protection.
- `app/ai_support.py` — Grounded read-only tool-calling assistant and ops delay reason classifier.
- `app/rate_limit.py` — Sliding-window rate limiter returning `429` + `Retry-After`.

---

## 2. How Double Assignment Is Prevented (Walkthrough Question #1)

We use **three layered defenses** so no race condition can ever assign an order to two riders or exceed a rider's capacity:

1. **Single-Offer-Per-Order Dispatch Discipline:** When a dispatch worker processes a `READY` order, it checks inside a `BEGIN IMMEDIATE` transaction whether a live unexpired `PENDING` offer already exists before inserting a new offer. It also spreads concurrent orders across riders by penalizing riders who already hold a pending offer.
2. **Atomic Conditional Updates on Accept (`POST /api/riders/:id/offers/:offerId/accept`):**
   Inside one serialized `BEGIN IMMEDIATE` write transaction:
   - `UPDATE orders SET rider_id = ?, dispatch_state = 'ASSIGNED' WHERE id = ? AND rider_id IS NULL AND status = 'READY'` — must affect exactly **1 row**.
   - `UPDATE riders SET active_orders_count = active_orders_count + 1 WHERE id = ? AND active_orders_count < capacity` — must affect exactly **1 row**.
   - `UPDATE offers SET status = 'ACCEPTED' WHERE id = ? AND status = 'PENDING'` and cancel all competing pending offers for the same order.
   If *any* check fails, the transaction rolls back cleanly and returns `409 Conflict`.
3. **Database-Level Unique Invariant:**
   The `order_assignments` table declares `order_id TEXT PRIMARY KEY`. Even if an application bug bypassed the checks above, the database engine itself rejects a second assignment row.

In a multi-instance Postgres deployment, the exact same SQL runs under `SELECT ... FOR UPDATE` row locks + `UNIQUE (order_id)` index.

---

## 3. What Happens When a Rider Accepts After the 30s Timeout (Walkthrough Question #2)

1. Every offer stores an authoritative server-side `expires_at = created_at + 30s`.
2. **Background Sweeper:** Every `0.5s`, the offer expiry sweeper marks any `PENDING` offer with `expires_at <= now` as `EXPIRED` and immediately re-enqueues the order onto `dispatch_jobs`, excluding previously timed-out riders on pass 0 so the **next nearest available rider** gets the offer.
3. **Defensive Check on Accept:** Even if the rider's accept request arrives *after* `expires_at` and *before* the sweeper tick runs (the sub-second window), `accept_offer` checks `float(offer["expires_at"]) <= now` **inside the atomic transaction**. It atomically marks the offer `EXPIRED`, re-enqueues the order, and returns `409 OFFER_EXPIRED`. The rider is never assigned, and the order moves smoothly to the next rider.

---

## 4. How Location Writes Scale (Walkthrough Question #3)

At 50,000 orders/day (~500–2,000 active riders pinging every 5s = 100–400 pings/sec):

1. **Decoupled Hot Path (`SpatialLocationStore`):** Incoming `POST /api/riders/:id/location` writes go to an O(1) in-memory grid spatial index (`cell_size = 0.01° ≈ 1.1 km`) instead of executing a synchronous database `UPDATE` on every HTTP ping.
2. **Fast Neighborhood Queries:** Nearest-rider search only inspects the grid cells intersecting the search bounding box (e.g., 3×3 or 5×5 cells), followed by exact Haversine sorting — O(k) instead of scanning all riders.
3. **Batched Asynchronous Persistence:** Updated rider states are flagged `dirty = True` and flushed in one batched `executemany` transaction every 2 seconds by the maintenance loop.
4. **Horizontal Scaling Path:** Replace the in-memory `SpatialLocationStore` adapter with **Redis GEO** (`GEOADD` / `GEOSEARCH`) + Redis TTL keys (`SETEX rider:alive:<id> 60 1`) for offline detection, and replace `RealtimeBroker` with **Redis Pub/Sub** while keeping every router and worker interface unchanged.

---

## 5. Order State Machine & Payment Gate

Legal transitions:
- `PLACED → ACCEPTED` (requires `payment_status == PAID`; triggered automatically by `payment.succeeded` webhook; repeating `ACCEPTED → ACCEPTED` after payment is an idempotent no-op)
- `ACCEPTED → READY` (restaurant/admin; enqueues async dispatch job outside the transaction)
- `READY → PICKED_UP` (assigned rider/admin; requires `rider_id IS NOT NULL`)
- `PICKED_UP → DELIVERED` (assigned rider/admin; releases rider capacity)
- `PLACED | ACCEPTED → CANCELLED` (customer/restaurant/admin)
- `READY → CANCELLED` (restaurant/admin; cancels pending offers & releases rider if assigned)

All skips (`PLACED → READY`, `PLACED → DELIVERED`), backward transitions, and post-pickup cancellations return `409 ILLEGAL_STATE_TRANSITION`.

---

## 6. Payment Webhook Security

- Signature header: `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`.
- Uses raw unparsed request bytes so whitespace/key reordering cannot spoof signatures.
- Verified with constant-time `hmac.compare_digest`.
- Rejects missing, malformed, tampered, or wrong-secret signatures with `401`.
- Rejects timestamps outside `±300s` replay window with `401 WEBHOOK_SIGNATURE_EXPIRED`.
- Deduplicates event IDs via `webhook_events.event_id PRIMARY KEY` so duplicate deliveries return `200 { "duplicate": true }` without mutating state twice.

---

## 7. Grounded AI Support & Delay Classification

`POST /api/support/ask` always executes read-only tools first:
1. `get_order_status(order_id)`
2. `get_rider_location_and_eta(order_id)`
3. `get_order_timeline(order_id)`
4. `classify_delay_reason(order_id)` → deterministic codes (`AWAITING_PAYMENT`, `RESTAURANT_PREP_DELAY`, `OFFER_TIMEOUT_CHURN`, `NO_RIDER_AVAILABLE`, `RIDER_OFFLINE`, `TRAFFIC_OR_SLOW_RIDER`, `CANCELLED`, `ON_TRACK_PREPARING`, `NONE`).

If an order does not exist, it returns a grounded refusal instead of inventing a status. When `OPENAI_API_KEY` is configured, LLM output is also checked to ensure the exact authoritative status token appears verbatim; otherwise the deterministic response formatter answers directly from tool results.

---

## 8. Data Model & Trade-Offs

### Core Data Model
- `users` (`id`, `email`, `password_hash`, `role`) — unified identity table for `customer`, `restaurant`, `rider`, `admin`.
- `restaurants` (`id`, `owner_user_id`, `lat`, `lng`) & `riders` (`id`, `user_id`, `capacity`, `active_orders_count`, `is_online`, `lat`, `lng`, `last_seen_at`).
- `orders` (`id`, `customer_id`, `restaurant_id`, `rider_id`, `status`, `dispatch_state`, `payment_status`, `total`, `pickup_lat/lng`, `dropoff_lat/lng`, `surge_multiplier`, `is_batched`, lifecycle timestamps).
- `order_assignments` (`order_id PRIMARY KEY`, `rider_id`, `offer_id`, `assigned_at`) — DB-level single-assignment invariant.
- `offers` (`id`, `order_id`, `rider_id`, `status`, `distance_km`, `score`, `is_batched`, `expires_at`) — 30s time-boxed dispatch offers.
- `dispatch_jobs` (`id`, `order_id`, `status`, `attempt`, `available_at`) — persistent async queue backing the worker pool.
- `idempotency_keys` (`scope_key PRIMARY KEY`, `request_hash`, `order_id`, `response_json`) & `webhook_events` (`event_id PRIMARY KEY`, `payload_hash`).
- `order_events` (`order_id`, `event_type`, `from_status`, `to_status`, `metadata_json`, `created_at`) — append-only audit timeline.

### Key Trade-Offs
| Decision | Choice Made | Trade-Off / Alternative |
| --- | --- | --- |
| Persistence & Locking | SQLite WAL + `BEGIN IMMEDIATE` | Zero-ops single-node deploy with strict serializability; swap for Postgres `SELECT ... FOR UPDATE` for multi-node writes. |
| Location Store | In-memory 0.01° spatial grid + batched DB flush | O(1) writes & fast radius queries without external Redis; swap for Redis `GEOADD`/`GEOSEARCH` when horizontally scaling. |
| Realtime Transport | SSE primary + WebSocket mirror via asyncio Pub/Sub | Works cleanly over HTTP/2 and proxies (`EventSource` + `?token=`); swap in-process broker for Redis Pub/Sub across pods. |
| AI Support | Deterministic tool-calling + optional OpenAI phrasing | Zero external API failure risk and 100% grounded status reporting even without an LLM key configured. |

---

## 9. What I'd Do Next (Production Evolution)

1. Swap SQLite WAL + in-memory spatial grid/pub-sub for **PostgreSQL/PostGIS + Redis (GEO + Streams + Pub/Sub)** for multi-region high availability and horizontal autoscaling.
2. Add **OpenTelemetry** tracing across API → queue → dispatch worker → SSE fanout, plus Prometheus histograms for dispatch latency and offer expiry rates.
3. Upgrade ETA estimation from fixed road factor (`1.3×`) to historical route-segment speeds and live traffic feeds, and upgrade batching from 2-order heuristic bearing checks to a vehicle-routing solver with prep-time synchronization.
