from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, Request

from app.ai_support import SupportTools, answer_support_question
from app.schemas import SupportAskRequest
from app.security import AuthUser, get_current_user, require_roles

router = APIRouter(tags=["AI Support & Ops"])


@router.post("/api/support/ask")
async def support_ask(
    payload: SupportAskRequest,
    request: Request,
    user: AuthUser = Depends(get_current_user),
):
    return await answer_support_question(
        db=request.app.state.db,
        locations=request.app.state.locations,
        settings=request.app.state.settings,
        question=payload.question,
        order_id=payload.order_id,
        requester_id=user.id,
        requester_role=user.role,
    )


@router.get("/api/ops/delays")
async def ops_delays(
    request: Request,
    user: AuthUser = Depends(require_roles("admin", "restaurant")),
):
    db = request.app.state.db
    locations = request.app.state.locations
    settings = request.app.state.settings
    tools = SupportTools(db=db, locations=locations, offline_seconds=settings.rider_offline_seconds)

    with db.read() as conn:
        if user.role == "restaurant":
            rows = conn.execute(
                "SELECT id FROM orders WHERE restaurant_id = ? AND status NOT IN ('DELIVERED', 'CANCELLED') ORDER BY created_at DESC LIMIT 200",
                (user.id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id FROM orders WHERE status NOT IN ('DELIVERED', 'CANCELLED') ORDER BY created_at DESC LIMIT 200"
            ).fetchall()

    counts: Counter[str] = Counter()
    items = []
    for row in rows:
        delay = tools.classify_delay_reason(row["id"])
        counts[delay["code"]] += 1
        items.append({"order_id": row["id"], **delay})

    return {
        "total_active_orders": len(items),
        "breakdown": dict(counts),
        "orders": items,
    }


@router.get("/api/metrics/surge")
async def get_surge_metrics(request: Request):
    return request.app.state.dispatch.compute_surge_metrics()


@router.get("/api/metrics/dispatch")
async def get_dispatch_metrics(request: Request):
    db = request.app.state.db
    with db.read() as conn:
        assignments = conn.execute("SELECT COUNT(*) AS c FROM order_assignments").fetchone()["c"]
        dup_assignments = conn.execute(
            "SELECT COUNT(*) AS c FROM (SELECT order_id FROM order_assignments GROUP BY order_id HAVING COUNT(*) > 1)"
        ).fetchone()["c"]
        over_capacity = conn.execute(
            "SELECT COUNT(*) AS c FROM riders WHERE active_orders_count > capacity"
        ).fetchone()["c"]
        pending_jobs = conn.execute("SELECT COUNT(*) AS c FROM dispatch_jobs WHERE status = 'PENDING'").fetchone()["c"]
        pending_offers = conn.execute("SELECT COUNT(*) AS c FROM offers WHERE status = 'PENDING'").fetchone()["c"]

    return {
        "dispatch": request.app.state.dispatch.stats,
        "locations": request.app.state.locations.stats(),
        "surge": request.app.state.dispatch.compute_surge_metrics(),
        "invariants": {
            "total_assignments": int(assignments),
            "double_assignments": int(dup_assignments),
            "over_capacity_riders": int(over_capacity),
        },
        "queues": {
            "pending_dispatch_jobs": int(pending_jobs),
            "pending_offers": int(pending_offers),
        },
    }
