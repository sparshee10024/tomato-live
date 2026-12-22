from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, List, Optional, Set

from app.config import Settings
from app.db import Database, record_order_event, serialize_order
from app.errors import AppError
from app.eta import estimate_eta
from app.geo import (
    SpatialLocationStore,
    bearing_diff_deg,
    estimate_batch_detour_km,
    haversine_km,
    initial_bearing_deg,
)
from app.realtime import RealtimeBroker

logger = logging.getLogger("tomato.dispatch")


class DispatchEngine:
    """Queue-driven async dispatch worker pool, offer expiry sweeper, surge scorer, and route batcher.

    Guarantees:
    - Dispatch NEVER runs synchronously inside an HTTP request handler.
    - At most one rider can ever be assigned to an order (atomic transaction + UNIQUE order_assignments.order_id).
    - No rider can ever exceed `capacity` (guarded inside the same atomic transaction).
    - Expired or rejected offers immediately re-enqueue the order for the next best available rider.
    - Riders silent for > `rider_offline_seconds` (60s) are swept offline and excluded from dispatch.
    """

    def __init__(
        self,
        db: Database,
        location_store: SpatialLocationStore,
        realtime: RealtimeBroker,
        settings: Settings,
    ) -> None:
        self.db = db
        self.locations = location_store
        self.realtime = realtime
        self.settings = settings
        self._wakeup = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._tasks: List[asyncio.Task[None]] = []
        self._running = False
        self._stats_lock = asyncio.Lock()
        self.stats = {
            "jobs_enqueued": 0,
            "jobs_processed": 0,
            "offers_created": 0,
            "offers_accepted": 0,
            "offers_expired": 0,
            "offers_rejected": 0,
            "batched_assignments": 0,
            "no_rider_retries": 0,
        }

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self._hydrate_locations_from_db()
        self._requeue_stale_processing_jobs()

        for i in range(max(1, self.settings.dispatch_workers)):
            self._tasks.append(asyncio.create_task(self._worker_loop(i), name=f"dispatch-worker-{i}"))
        self._tasks.append(asyncio.create_task(self._offer_sweeper_loop(), name="offer-expiry-sweeper"))
        self._tasks.append(asyncio.create_task(self._location_maintenance_loop(), name="location-maintenance"))
        logger.info("DispatchEngine started with %d workers", max(1, self.settings.dispatch_workers))

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        self._wakeup.set()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self.flush_locations_sync()
        logger.info("DispatchEngine stopped")

    def _hydrate_locations_from_db(self) -> None:
        """Warm the in-memory spatial grid from persisted rider positions on boot."""
        now = time.time()
        cutoff = now - self.settings.rider_offline_seconds
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT id, lat, lng, last_seen_at, speed_kmh, heading_deg FROM riders WHERE lat IS NOT NULL AND lng IS NOT NULL AND last_seen_at >= ?",
                (cutoff,),
            ).fetchall()
        for row in rows:
            state = self.locations.update(
                rider_id=row["id"],
                lat=row["lat"],
                lng=row["lng"],
                ts=row["last_seen_at"],
                speed_kmh=row["speed_kmh"],
                heading_deg=row["heading_deg"],
            )
            state.dirty = False

    def _requeue_stale_processing_jobs(self) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE dispatch_jobs SET status = 'PENDING', available_at = ?, updated_at = ? WHERE status = 'PROCESSING'",
                (now, now),
            )

    def enqueue_order(self, order_id: str, delay_seconds: float = 0.0) -> None:
        """Persist a dispatch job and wake an async worker immediately (O(1), non-blocking)."""
        now = time.time()
        available_at = now + max(0.0, delay_seconds)
        with self.db.transaction() as conn:
            order = conn.execute("SELECT status, rider_id FROM orders WHERE id = ?", (order_id,)).fetchone()
            if order is None or order["status"] != "READY" or order["rider_id"] is not None:
                return
            # Avoid piling duplicate pending jobs for the same order.
            existing = conn.execute(
                "SELECT id FROM dispatch_jobs WHERE order_id = ? AND status IN ('PENDING', 'PROCESSING') LIMIT 1",
                (order_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO dispatch_jobs (order_id, status, attempt, available_at, created_at, updated_at)
                    VALUES (?, 'PENDING', 0, ?, ?, ?)
                    """,
                    (order_id, available_at, now, now),
                )
                conn.execute(
                    "UPDATE orders SET dispatch_state = CASE WHEN rider_id IS NULL THEN 'QUEUED' ELSE dispatch_state END, updated_at = ? WHERE id = ?",
                    (now, order_id),
                )
                self.stats["jobs_enqueued"] += 1
        self._wakeup.set()

    def compute_surge_metrics(self) -> dict[str, Any]:
        """Compute live citywide demand/supply surge multiplier (Bonus)."""
        now = time.time()
        cutoff = now - self.settings.rider_offline_seconds
        with self.db.read() as conn:
            demand = conn.execute(
                "SELECT COUNT(*) AS c FROM orders WHERE status = 'READY' AND rider_id IS NULL"
            ).fetchone()["c"]
            supply = conn.execute(
                """
                SELECT COUNT(*) AS c FROM riders
                WHERE active_orders_count < capacity
                  AND last_seen_at IS NOT NULL
                  AND last_seen_at >= ?
                """,
                (cutoff,),
            ).fetchone()["c"]
            active_deliveries = conn.execute(
                "SELECT COUNT(*) AS c FROM orders WHERE status IN ('READY', 'PICKED_UP') AND rider_id IS NOT NULL"
            ).fetchone()["c"]

        ratio = demand / max(1, supply)
        if ratio <= 0.7:
            multiplier = 1.0
        else:
            multiplier = min(2.5, round(1.0 + (ratio - 0.7) * 0.5, 2))
        level = "NORMAL" if multiplier < 1.25 else ("MODERATE" if multiplier < 1.75 else "HIGH")
        return {
            "surge_multiplier": multiplier,
            "surge_level": level,
            "pending_ready_orders": int(demand),
            "available_online_riders": int(supply),
            "active_deliveries": int(active_deliveries),
            "demand_supply_ratio": round(ratio, 2),
        }

    def _claim_next_job(self) -> Optional[dict[str, Any]]:
        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT id, order_id, attempt FROM dispatch_jobs
                WHERE status = 'PENDING' AND available_at <= ?
                ORDER BY available_at ASC, id ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE dispatch_jobs SET status = 'PROCESSING', attempt = attempt + 1, updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            return dict(row)

    def _finish_job(self, job_id: int, status: str = "DONE", error: Optional[str] = None) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE dispatch_jobs SET status = ?, last_error = ?, updated_at = ? WHERE id = ?",
                (status, error, now, job_id),
            )

    async def _worker_loop(self, worker_idx: int) -> None:
        while not self._stop_event.is_set():
            job = self._claim_next_job()
            if job is None:
                self._wakeup.clear()
                try:
                    await asyncio.wait_for(self._wakeup.wait(), timeout=self.settings.dispatch_poll_interval_seconds)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                await self._process_job(job)
                self._finish_job(job["id"], "DONE")
                self.stats["jobs_processed"] += 1
            except Exception as exc:
                logger.exception("Worker %d failed on dispatch job %s", worker_idx, job)
                self._finish_job(job["id"], "FAILED", str(exc))

    def _is_batch_compatible(
        self,
        conn,
        rider_id: str,
        pickup_lat: float,
        pickup_lng: float,
        dropoff_lat: float,
        dropoff_lng: float,
    ) -> bool:
        """Check whether a new order can be batched onto a rider's active order route."""
        if not self.settings.enable_batching:
            return False
        active_orders = conn.execute(
            """
            SELECT pickup_lat, pickup_lng, dropoff_lat, dropoff_lng
            FROM orders
            WHERE rider_id = ? AND status IN ('READY', 'PICKED_UP')
            """,
            (rider_id,),
        ).fetchall()
        if not active_orders:
            return False
        if len(active_orders) > 1:
            return False
        existing = active_orders[0]
        pickup_dist = haversine_km(existing["pickup_lat"], existing["pickup_lng"], pickup_lat, pickup_lng)
        if pickup_dist > self.settings.batch_max_pickup_distance_km:
            return False

        b1 = initial_bearing_deg(existing["pickup_lat"], existing["pickup_lng"], existing["dropoff_lat"], existing["dropoff_lng"])
        b2 = initial_bearing_deg(pickup_lat, pickup_lng, dropoff_lat, dropoff_lng)
        if bearing_diff_deg(b1, b2) > self.settings.batch_max_bearing_diff_deg:
            return False

        detour = estimate_batch_detour_km(
            (existing["pickup_lat"], existing["pickup_lng"]),
            (existing["dropoff_lat"], existing["dropoff_lng"]),
            (pickup_lat, pickup_lng),
            (dropoff_lat, dropoff_lng),
        )
        return detour <= self.settings.batch_max_detour_km

    async def _process_job(self, job: dict[str, Any]) -> None:
        order_id = job["order_id"]
        now = time.time()
        surge = self.compute_surge_metrics()
        surge_multiplier = surge["surge_multiplier"]

        offer_event_payload: Optional[dict[str, Any]] = None
        should_retry = False

        with self.db.transaction() as conn:
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if order is None or order["status"] != "READY" or order["rider_id"] is not None:
                return

            # If there is already a live pending offer for this order, do not create a competing one.
            live_offer = conn.execute(
                "SELECT id, expires_at FROM offers WHERE order_id = ? AND status = 'PENDING' AND expires_at > ? LIMIT 1",
                (order_id, now),
            ).fetchone()
            if live_offer is not None:
                return

            # Riders who already expired or rejected this order shouldn't immediately get it again
            # unless we've exhausted every other eligible rider.
            prior_rows = conn.execute(
                "SELECT rider_id FROM offers WHERE order_id = ? AND status IN ('REJECTED', 'EXPIRED', 'CANCELLED')",
                (order_id,),
            ).fetchall()
            tried_riders: Set[str] = {r["rider_id"] for r in prior_rows}

            # Snapshot eligible riders from DB (capacity & active counts).
            rider_rows = {
                r["id"]: dict(r)
                for r in conn.execute(
                    "SELECT id, capacity, active_orders_count, last_seen_at FROM riders WHERE active_orders_count < capacity"
                ).fetchall()
            }

            pending_offer_counts: dict[str, int] = {
                r["rider_id"]: int(r["c"])
                for r in conn.execute(
                    "SELECT rider_id, COUNT(*) AS c FROM offers WHERE status = 'PENDING' AND expires_at > ? GROUP BY rider_id",
                    (now,),
                ).fetchall()
            }

            chosen = None
            pickup_lat = float(order["pickup_lat"])
            pickup_lng = float(order["pickup_lng"])
            dropoff_lat = float(order["dropoff_lat"])
            dropoff_lng = float(order["dropoff_lng"])

            for pass_idx in range(2):
                # Pass 0: avoid riders who already timed out / rejected this order.
                # Pass 1: if no fresh rider exists anywhere, allow retrying previously tried riders.
                exclude = tried_riders if pass_idx == 0 else set()
                for radius_km in self.settings.search_radii_km:
                    nearby = self.locations.find_nearby(
                        pickup_lat,
                        pickup_lng,
                        radius_km=radius_km,
                        now=now,
                        exclude_rider_ids=exclude,
                    )
                    candidates: list[tuple[float, str, float, bool]] = []
                    for loc_state, dist_km in nearby:
                        rider = rider_rows.get(loc_state.rider_id)
                        if rider is None:
                            continue
                        active_cnt = int(rider["active_orders_count"])
                        capacity = int(rider["capacity"])
                        if active_cnt >= capacity:
                            continue
                        is_batched = False
                        if active_cnt > 0:
                            if not self._is_batch_compatible(conn, loc_state.rider_id, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng):
                                continue
                            is_batched = True

                        # Lower score is better: distance + pending offer spread penalty + batch load adjustment.
                        pending_cnt = pending_offer_counts.get(loc_state.rider_id, 0)
                        load_penalty = 0.0 if active_cnt == 0 else (0.35 if surge_multiplier >= 1.3 else 0.9)
                        pending_penalty = pending_cnt * 1.5
                        # Under surge, batching slightly improves rider utilization score.
                        score = dist_km + load_penalty + pending_penalty
                        candidates.append((score, loc_state.rider_id, dist_km, is_batched))

                    if candidates:
                        candidates.sort(key=lambda item: (item[0], item[2], item[1]))
                        chosen = candidates[0]
                        break
                if chosen is not None:
                    break

            if chosen is None:
                conn.execute(
                    "UPDATE orders SET dispatch_state = 'UNFULFILLED', dispatch_attempts = dispatch_attempts + 1, updated_at = ? WHERE id = ?",
                    (now, order_id),
                )
                self.stats["no_rider_retries"] += 1
                should_retry = True
            else:
                score, rider_id, dist_km, is_batched = chosen
                offer_id = f"off_{uuid.uuid4().hex[:12]}"
                expires_at = now + self.settings.offer_ttl_seconds
                conn.execute(
                    """
                    INSERT INTO offers (id, order_id, rider_id, status, distance_km, score, is_batched, surge_multiplier, created_at, expires_at)
                    VALUES (?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?)
                    """,
                    (offer_id, order_id, rider_id, round(dist_km, 3), round(score, 3), 1 if is_batched else 0, surge_multiplier, now, expires_at),
                )
                conn.execute(
                    """
                    UPDATE orders
                    SET dispatch_state = 'OFFERING',
                        surge_multiplier = ?,
                        dispatch_attempts = dispatch_attempts + 1,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (surge_multiplier, now, order_id),
                )
                record_order_event(
                    conn,
                    order_id,
                    "offer.created",
                    from_status="READY",
                    to_status="READY",
                    actor_id="dispatch-worker",
                    actor_role="system",
                    metadata={
                        "offer_id": offer_id,
                        "rider_id": rider_id,
                        "distance_km": round(dist_km, 3),
                        "is_batched": is_batched,
                        "surge_multiplier": surge_multiplier,
                        "expires_at": expires_at,
                    },
                    created_at=now,
                )
                self.stats["offers_created"] += 1
                offer_event_payload = {
                    "order_id": order_id,
                    "status": "READY",
                    "dispatch_state": "OFFERING",
                    "offer_id": offer_id,
                    "rider_id": rider_id,
                    "distance_km": round(dist_km, 3),
                    "is_batched": is_batched,
                    "surge_multiplier": surge_multiplier,
                    "expires_at": expires_at,
                }

        if offer_event_payload is not None:
            await self.realtime.publish(order_id, "dispatch.offering", offer_event_payload)
        elif should_retry:
            await self.realtime.publish(
                order_id,
                "dispatch.searching",
                {"order_id": order_id, "status": "READY", "dispatch_state": "UNFULFILLED", "surge_multiplier": surge_multiplier},
            )
            self.enqueue_order(order_id, delay_seconds=self.settings.dispatch_retry_delay_seconds)

    async def accept_offer(self, rider_id: str, offer_id: str) -> dict[str, Any]:
        """Atomically assign an order to a rider upon accepting a valid, unexpired offer."""
        now = time.time()
        requeue_order_id: Optional[str] = None
        error_to_raise: Optional[AppError] = None
        serialized_order: Optional[dict[str, Any]] = None
        eta_info: Optional[dict[str, Any]] = None
        rider_loc_dict: Optional[dict[str, Any]] = None

        with self.db.transaction() as conn:
            offer = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
            if offer is None:
                raise AppError("OFFER_NOT_FOUND", f"Offer '{offer_id}' does not exist.", status_code=404)

            if offer["rider_id"] != rider_id:
                raise AppError("OFFER_FORBIDDEN", "This offer belongs to a different rider.", status_code=403)

            order_id = offer["order_id"]

            if offer["status"] == "EXPIRED":
                raise AppError("OFFER_EXPIRED", "Offer has expired and was reassigned.", status_code=409)
            if offer["status"] == "CANCELLED":
                raise AppError("ORDER_ALREADY_ASSIGNED", "Offer is no longer active because the order was already assigned or cancelled.", status_code=409)
            if offer["status"] == "REJECTED":
                raise AppError("OFFER_REJECTED", "Offer was already rejected.", status_code=409)
            if offer["status"] == "ACCEPTED":
                # Check idempotent repeat by the same winning rider
                order_row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
                if order_row and order_row["rider_id"] == rider_id:
                    return {
                        "offer_id": offer_id,
                        "status": "ACCEPTED",
                        "order": serialize_order(order_row),
                        "replayed": True,
                    }
                raise AppError("ORDER_ALREADY_ASSIGNED", "Order has already been assigned.", status_code=409)

            # Check timeout strictly before mutating assignment
            if float(offer["expires_at"]) <= now:
                conn.execute(
                    "UPDATE offers SET status = 'EXPIRED', responded_at = ? WHERE id = ? AND status = 'PENDING'",
                    (now, offer_id),
                )
                record_order_event(
                    conn,
                    order_id,
                    "offer.expired_on_accept",
                    actor_id=rider_id,
                    actor_role="rider",
                    metadata={"offer_id": offer_id},
                    created_at=now,
                )
                self.stats["offers_expired"] += 1
                requeue_order_id = order_id
                error_to_raise = AppError(
                    "OFFER_EXPIRED",
                    "Offer accept arrived after the 30-second timeout; order has been re-queued.",
                    status_code=409,
                )
            else:
                order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
                if order is None or order["status"] != "READY":
                    conn.execute(
                        "UPDATE offers SET status = 'CANCELLED', responded_at = ? WHERE id = ? AND status = 'PENDING'",
                        (now, offer_id),
                    )
                    error_to_raise = AppError(
                        "ORDER_NOT_DISPATCHABLE",
                        "Order is no longer available for assignment.",
                        status_code=409,
                    )
                elif order["rider_id"] is not None:
                    conn.execute(
                        "UPDATE offers SET status = 'CANCELLED', responded_at = ? WHERE id = ? AND status = 'PENDING'",
                        (now, offer_id),
                    )
                    error_to_raise = AppError(
                        "ORDER_ALREADY_ASSIGNED",
                        "Order has already been assigned to another rider.",
                        status_code=409,
                    )
                else:
                    # Atomic capacity guard on rider row
                    rider = conn.execute(
                        "SELECT id, capacity, active_orders_count FROM riders WHERE id = ?",
                        (rider_id,),
                    ).fetchone()
                    if rider is None:
                        raise AppError("RIDER_NOT_FOUND", f"Rider '{rider_id}' not found.", status_code=404)
                    if int(rider["active_orders_count"]) >= int(rider["capacity"]):
                        conn.execute(
                            "UPDATE offers SET status = 'CANCELLED', responded_at = ? WHERE id = ? AND status = 'PENDING'",
                            (now, offer_id),
                        )
                        requeue_order_id = order_id
                        error_to_raise = AppError(
                            "RIDER_AT_CAPACITY",
                            "Rider is already carrying the maximum number of orders.",
                            status_code=409,
                            details={"capacity": rider["capacity"], "active_orders": rider["active_orders_count"]},
                        )
                    else:
                        is_batched = 1 if int(rider["active_orders_count"]) > 0 else int(offer["is_batched"])

                        # Step 1: Claim order atomically (WHERE rider_id IS NULL)
                        cur = conn.execute(
                            """
                            UPDATE orders
                            SET rider_id = ?, dispatch_state = 'ASSIGNED', is_batched = ?, assigned_at = ?, updated_at = ?
                            WHERE id = ? AND rider_id IS NULL AND status = 'READY'
                            """,
                            (rider_id, is_batched, now, now, order_id),
                        )
                        if cur.rowcount != 1:
                            raise AppError("ORDER_ALREADY_ASSIGNED", "Order was claimed concurrently by another rider.", status_code=409)

                        # Step 2: Increment rider load atomically (WHERE active_orders_count < capacity)
                        cur_rider = conn.execute(
                            """
                            UPDATE riders
                            SET active_orders_count = active_orders_count + 1
                            WHERE id = ? AND active_orders_count < capacity
                            """,
                            (rider_id,),
                        )
                        if cur_rider.rowcount != 1:
                            # Transaction rolls back automatically on AppError
                            raise AppError("RIDER_AT_CAPACITY", "Rider reached capacity concurrently.", status_code=409)

                        # Step 3: Insert defense-in-depth unique assignment row
                        conn.execute(
                            """
                            INSERT INTO order_assignments (order_id, rider_id, offer_id, is_batched, assigned_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (order_id, rider_id, offer_id, is_batched, now),
                        )

                        # Step 4: Mark accepted offer and cancel any other pending offers for this order
                        conn.execute(
                            "UPDATE offers SET status = 'ACCEPTED', responded_at = ? WHERE id = ?",
                            (now, offer_id),
                        )
                        conn.execute(
                            "UPDATE offers SET status = 'CANCELLED', responded_at = ? WHERE order_id = ? AND id != ? AND status = 'PENDING'",
                            (now, order_id, offer_id),
                        )
                        conn.execute(
                            "UPDATE dispatch_jobs SET status = 'DONE', updated_at = ? WHERE order_id = ? AND status IN ('PENDING', 'PROCESSING')",
                            (now, order_id),
                        )

                        record_order_event(
                            conn,
                            order_id,
                            "order.assigned",
                            from_status="READY",
                            to_status="READY",
                            actor_id=rider_id,
                            actor_role="rider",
                            metadata={"offer_id": offer_id, "rider_id": rider_id, "is_batched": bool(is_batched)},
                            created_at=now,
                        )
                        self.stats["offers_accepted"] += 1
                        if is_batched:
                            self.stats["batched_assignments"] += 1

                        updated_order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
                        loc = self.locations.get(rider_id)
                        rider_loc_dict = (
                            {"lat": loc.lat, "lng": loc.lng, "speed_kmh": loc.speed_kmh, "updated_at": loc.updated_at}
                            if loc
                            else None
                        )
                        eta_info = estimate_eta(
                            order_status=updated_order["status"],
                            rider_lat=loc.lat if loc else None,
                            rider_lng=loc.lng if loc else None,
                            pickup_lat=updated_order["pickup_lat"],
                            pickup_lng=updated_order["pickup_lng"],
                            dropoff_lat=updated_order["dropoff_lat"],
                            dropoff_lng=updated_order["dropoff_lng"],
                            rider_speed_kmh=loc.speed_kmh if loc else None,
                        )
                        serialized_order = serialize_order(updated_order, eta=eta_info, rider_location=rider_loc_dict)

        if requeue_order_id is not None:
            self.enqueue_order(requeue_order_id)
        if error_to_raise is not None:
            raise error_to_raise

        assert serialized_order is not None
        await self.realtime.publish(
            serialized_order["id"],
            "status",
            {
                "order_id": serialized_order["id"],
                "status": serialized_order["status"],
                "dispatch_state": "ASSIGNED",
                "rider_id": rider_id,
                "is_batched": serialized_order["is_batched"],
                "eta": eta_info,
                "rider_location": rider_loc_dict,
            },
        )
        return {
            "offer_id": offer_id,
            "status": "ACCEPTED",
            "order": serialized_order,
        }

    async def reject_offer(self, rider_id: str, offer_id: str) -> dict[str, Any]:
        now = time.time()
        requeue_order_id: Optional[str] = None
        with self.db.transaction() as conn:
            offer = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
            if offer is None:
                raise AppError("OFFER_NOT_FOUND", f"Offer '{offer_id}' does not exist.", status_code=404)
            if offer["rider_id"] != rider_id:
                raise AppError("OFFER_FORBIDDEN", "This offer belongs to a different rider.", status_code=403)
            if offer["status"] != "PENDING":
                return {"offer_id": offer_id, "status": offer["status"]}

            conn.execute(
                "UPDATE offers SET status = 'REJECTED', responded_at = ? WHERE id = ?",
                (now, offer_id),
            )
            record_order_event(
                conn,
                offer["order_id"],
                "offer.rejected",
                actor_id=rider_id,
                actor_role="rider",
                metadata={"offer_id": offer_id},
                created_at=now,
            )
            self.stats["offers_rejected"] += 1
            requeue_order_id = offer["order_id"]

        if requeue_order_id:
            self.enqueue_order(requeue_order_id)
        return {"offer_id": offer_id, "status": "REJECTED", "order_id": requeue_order_id}

    def release_rider_order(self, conn, rider_id: Optional[str]) -> None:
        if not rider_id:
            return
        conn.execute(
            "UPDATE riders SET active_orders_count = MAX(0, active_orders_count - 1) WHERE id = ?",
            (rider_id,),
        )

    def sweep_expired_offers_sync(self, now: Optional[float] = None) -> List[str]:
        current = now if now is not None else time.time()
        requeue_orders: List[str] = []
        with self.db.transaction() as conn:
            expired = conn.execute(
                "SELECT id, order_id, rider_id FROM offers WHERE status = 'PENDING' AND expires_at <= ?",
                (current,),
            ).fetchall()
            for row in expired:
                conn.execute(
                    "UPDATE offers SET status = 'EXPIRED', responded_at = ? WHERE id = ? AND status = 'PENDING'",
                    (current, row["id"]),
                )
                record_order_event(
                    conn,
                    row["order_id"],
                    "offer.expired",
                    actor_id="offer-sweeper",
                    actor_role="system",
                    metadata={"offer_id": row["id"], "rider_id": row["rider_id"]},
                    created_at=current,
                )
                self.stats["offers_expired"] += 1
                requeue_orders.append(row["order_id"])
        return requeue_orders

    async def _offer_sweeper_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                expired_orders = self.sweep_expired_offers_sync()
                for oid in expired_orders:
                    self.enqueue_order(oid)
            except Exception:
                logger.exception("Offer sweeper iteration failed")
            await asyncio.sleep(self.settings.offer_sweep_interval_seconds)

    def flush_locations_sync(self) -> int:
        dirty = self.locations.drain_dirty()
        if not dirty:
            return 0
        with self.db.transaction() as conn:
            conn.executemany(
                """
                UPDATE riders
                SET lat = ?, lng = ?, speed_kmh = ?, heading_deg = ?, last_seen_at = ?, is_online = 1
                WHERE id = ?
                """,
                [(s.lat, s.lng, s.speed_kmh, s.heading_deg, s.updated_at, s.rider_id) for s in dirty],
            )
        return len(dirty)

    def sweep_offline_riders_sync(self, now: Optional[float] = None) -> List[str]:
        current = now if now is not None else time.time()
        cutoff = current - self.settings.rider_offline_seconds
        requeue_orders: List[str] = []
        with self.db.transaction() as conn:
            stale_riders = conn.execute(
                "SELECT id FROM riders WHERE is_online = 1 AND (last_seen_at IS NULL OR last_seen_at < ?)",
                (cutoff,),
            ).fetchall()
            if not stale_riders:
                return []
            stale_ids = [r["id"] for r in stale_riders]
            placeholders = ",".join("?" for _ in stale_ids)
            conn.execute(
                f"UPDATE riders SET is_online = 0 WHERE id IN ({placeholders})",
                stale_ids,
            )
            # Expire any pending offers held by newly offline riders so orders reassign immediately.
            stale_offers = conn.execute(
                f"SELECT id, order_id FROM offers WHERE status = 'PENDING' AND rider_id IN ({placeholders})",
                stale_ids,
            ).fetchall()
            for row in stale_offers:
                conn.execute(
                    "UPDATE offers SET status = 'EXPIRED', responded_at = ? WHERE id = ?",
                    (current, row["id"]),
                )
                self.stats["offers_expired"] += 1
                requeue_orders.append(row["order_id"])
        return requeue_orders

    async def _location_maintenance_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.flush_locations_sync()
                requeue = self.sweep_offline_riders_sync()
                for oid in requeue:
                    self.enqueue_order(oid)
            except Exception:
                logger.exception("Location maintenance iteration failed")
            await asyncio.sleep(self.settings.location_flush_interval_seconds)
