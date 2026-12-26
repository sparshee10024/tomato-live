# Tomato Live — Order Dispatch & Live Tracking Backend

High-concurrency food delivery dispatch and realtime tracking backend built with **FastAPI**, **SQLite (WAL)**, an in-memory **grid spatial index**, a **queue-driven async dispatch worker pool**, **SSE + WebSocket tracking**, **HMAC-SHA256 webhook verification**, and a **grounded tool-calling AI support assistant**.

- **Interactive OpenAPI Docs:** `/docs`
- **Health Check:** `/health`
- **Deep Design Walkthrough:** [ARCHITECTURE.md](./ARCHITECTURE.md)

---

## Features

### Mandatory (M1–M7)
- **M1 Auth & Roles:** JWT bearer auth (`customer`, `restaurant`, `rider`, `admin`), ownership checks, Pydantic v2 validation, consistent `{ "error": { "code", "message", "details", "request_id" } }` envelope.
- **M2 Order State Machine & Idempotency:** Strict transitions (`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`, with pre-pickup `CANCELLED`), payment gate before accept, and `Idempotency-Key` replay/conflict protection.
- **M3 Rider Locations:** O(1) grid spatial index for high-frequency 5s pings, O(k) radius queries with exact Haversine filtering, batched async DB persistence, and automatic offline detection after 60s of silence.
- **M4 Async Dispatch & Concurrency Safety:** `ACCEPTED → READY` enqueues a persistent job onto the async dispatch worker pool (never inside the HTTP request). Nearest eligible riders receive 30s time-boxed offers; expired/rejected offers immediately re-enqueue for the next rider. Atomic `BEGIN IMMEDIATE` transactions + `UNIQUE(order_id)` on `order_assignments` guarantee **zero double assignment** and **zero capacity violations**.
- **M5 Live Tracking & ETA:** Server-Sent Events (`GET /api/orders/:id/track`) and WebSocket (`WS /ws/orders/:id/track`) streaming initial snapshot, status transitions, live rider coordinates, and recalculated road-factor ETA.
- **M6 Payment Webhooks:** `POST /api/payments/webhook` verifies `X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw_body>")>`, enforces a replay timestamp window (300s), deduplicates event IDs idempotently, and transitions `PLACED → ACCEPTED` on `payment.succeeded`.
- **M7 Grounded AI Support:** `POST /api/support/ask` calls read-only tools (`get_order_status`, `get_rider_location_and_eta`, `get_order_timeline`, `classify_delay_reason`) against live state — never inventing a status. Optional `OPENAI_API_KEY` enables LLM phrasing constrained to tool outputs; otherwise runs deterministically with the same tools. Ops summary at `GET /api/ops/delays`.

### Bonus (+30)
- **Route Batching:** Riders with `capacity >= 2` carrying 1 active order can receive a compatible 2nd order when pickup distance (`<= 1.5 km`), dropoff bearing alignment (`<= 50°`), and detour (`<= 2.0 km`) fit.
- **Surge-Aware Assignment:** Live demand/supply multiplier (`1.0×`–`2.5×`) at `GET /api/metrics/surge`, recorded on orders and offers and factored into dispatch scoring.
- **Rate Limiting:** Sliding-window middleware returning `429 Too Many Requests` with `Retry-After`, tuned so high-frequency rider pings stay unblocked.

---

## API Contract

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `POST /api/auth/register` | Public | Register `customer`, `restaurant`, `rider`, or `admin` |
| `POST /api/auth/login` | Public | Obtain JWT token |
| `GET /api/auth/me` | Bearer | Current authenticated actor |
| `POST /api/orders` | customer, admin | Create order (supports `Idempotency-Key` header); returns `id`, `status`, `total` |
| `GET /api/orders/:id` | Owner / admin | Fetch order with live `eta` and `rider_location` |
| `POST /api/orders/:id/status` | Role-gated | Transition status (`ACCEPTED`, `READY`, `PICKED_UP`, `DELIVERED`, `CANCELLED`) |
| `GET /api/orders/:id/track` | Owner / admin | SSE stream (`?token=<jwt>` supported for `EventSource`) |
| `WS /ws/orders/:id/track` | `?token=<jwt>` | WebSocket mirror of the live tracking stream |
| `POST /api/riders/:id/location` | rider, admin | Ingest GPS ping every 5s, broadcast live ETA updates |
| `GET /api/riders/nearby` | Bearer | Spatial radius query of online riders |
| `GET /api/riders/:id/offers` | rider, admin | Active offers: `{"offers": [{"offer_id", "order_id", ...}]}` |
| `POST /api/riders/:id/offers/:offerId/accept` | rider, admin | Atomic single-assignment accept |
| `POST /api/riders/:id/offers/:offerId/reject` | rider, admin | Reject offer & re-enqueue order immediately |
| `POST /api/payments/webhook` | `X-Signature` | Signed payment event (`whsec_aiopen_r2_test`) |
| `POST /api/support/ask` | Bearer | Grounded AI support Q&A + delay classification |
| `GET /api/ops/delays` | restaurant, admin | Active order delay breakdown for ops |
| `GET /api/metrics/surge` | Public | Live surge multiplier & demand/supply ratio |
| `GET /api/metrics/dispatch` | Public | Dispatch stats & invariant checks |
| `POST /api/eval/actors` | Env-flagged | Eval hook (`ENABLE_EVAL_HOOKS=true`) |
| `GET /docs` | Public | Swagger / OpenAPI documentation |
| `GET /health` | Public | Health check |

---

## Live Tracking (SSE & WebSocket)

**SSE:**
```bash
curl -N "http://127.0.0.1:8000/api/orders/<ORDER_ID>/track?token=<CUSTOMER_JWT>"
```
Emits:
- `event: snapshot` — full order state, rider location, and ETA immediately on connect
- `event: status` — order transitions and rider assignment
- `event: location` — live rider coordinates and updated `eta`
- `: ping` heartbeat every 15 seconds

**WebSocket:**
Connect to `ws://127.0.0.1:8000/ws/orders/<ORDER_ID>/track?token=<CUSTOMER_JWT>`. Receives JSON frames matching the same event names (`snapshot`, `status`, `location`, `ping`).

---

## Local Setup

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000/docs`.

---

## Running Tests & Simulator

```bash
# Full test suite (auth, state machine, idempotency, races, timeouts, webhooks, AI support, bonuses)
pytest -v

# Load & concurrency simulator (default: 100 moving riders, 200 orders)
python scripts/simulate.py --base-url http://127.0.0.1:8000 --riders 100 --orders 200
```

---

## Deployment

### Render (Blueprint — recommended)
1. Push this repo to a public GitHub repository.
2. In Render, choose **New → Blueprint** and select the repo (`render.yaml` is pre-configured with `ENABLE_EVAL_HOOKS=true` and `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`).
3. Verify `https://<your-service>.onrender.com/health` and `/docs`.

### Docker
```bash
docker compose up --build
```

---

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `JWT_SECRET` | dev secret | Signing key for JWT tokens (set strong value in prod) |
| `PAYMENT_WEBHOOK_SECRET` | `whsec_aiopen_r2_test` | HMAC-SHA256 secret for payment webhooks |
| `ENABLE_EVAL_HOOKS` | `true` | Enables `POST /api/eval/actors` |
| `RIDER_OFFLINE_SECONDS` | `60` | Silence threshold before rider goes offline |
| `OFFER_TTL_SECONDS` | `30` | Timeout before an unaccepted offer reassigns |
| `DISPATCH_WORKERS` | `4` | Concurrent async dispatch worker coroutines |
| `ENABLE_BATCHING` | `true` | Enable 2-order route batching |
| `RATE_LIMIT_ENABLED` | `true` | Enable sliding-window rate limiting |
| `OPENAI_API_KEY` | empty | Optional LLM key for AI support phrasing |

---

## Test Logins & Quick Verification

No hardcoded privileged passwords are shipped; create any role via `POST /api/auth/register` or `POST /api/eval/actors`:

```bash
# 1. Spawn test actors (customer, restaurant, rider) and get JWT tokens
curl -X POST https://tomato-live-r9kp.onrender.com/api/eval/actors \
  -H "Content-Type: application/json" \
  -d '{"riders": 2, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2}'

# 2. Or register a customer account directly
curl -X POST https://tomato-live-r9kp.onrender.com/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "demo.customer@example.com", "password": "password123", "name": "Demo Customer", "role": "customer"}'
```

---

## Feature Status

| Requirement | Status | Notes |
| --- | --- | --- |
| M1 Auth, roles, validation, error format | ✅ Complete | JWT RBAC (`customer`, `restaurant`, `rider`, `admin`), unified error envelope |
| M2 Order state machine & idempotency | ✅ Complete | `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`, `Idempotency-Key` |
| M3 Rider locations & 60s offline | ✅ Complete | O(1) spatial grid, batched DB flushes, 60s offline sweep |
| M4 Async dispatch & concurrency safety | ✅ Complete | Queue + worker pool, 30s offer TTL, `BEGIN IMMEDIATE` + `UNIQUE(order_id)` |
| M5 Live tracking & ETA | ✅ Complete | SSE (`/api/orders/:id/track`) + WebSocket (`/ws/orders/:id/track`) |
| M6 Payment webhook security | ✅ Complete | HMAC-SHA256 `X-Signature`, 300s replay window, idempotent event dedup |
| M7 Grounded AI support & delay ops | ✅ Complete | Tool-calling (`get_order_status`, `get_rider_location_and_eta`, `classify_delay_reason`) |
| G1 Integration & race tests | ✅ Complete | 13/13 `pytest` tests passing (25-way race, capacity, timeout, webhooks) |
| G2 Load & concurrency simulator | ✅ Complete | `scripts/simulate.py` verified 200 orders / 100 riders with 0 double-assigns |
| Bonus: Route batching, Surge, Rate limit | ✅ Complete | 2-order route batching, live surge multiplier, 429 sliding-window limiter |

---

## AI Usage Log

- Used an AI coding assistant to scaffold FastAPI boilerplate, Pydantic schemas, pytest race/webhook test cases, documentation (`README.md`, `ARCHITECTURE.md`), and the `/` live telemetry dashboard.
- Manually reviewed and verified all concurrency invariants (`BEGIN IMMEDIATE` transactions, `order_assignments` unique constraint, offer timeout handling), HMAC-SHA256 signature verification, and end-to-end live deployment behavior.
