from __future__ import annotations

from app.errors import AppError

ORDER_STATUSES = ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED")
TERMINAL_STATUSES = {"DELIVERED", "CANCELLED"}

# Strict legal transitions:
# PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED
# CANCELLED is allowed before PICKED_UP.
LEGAL_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}

# Roles permitted to perform each target transition
TRANSITION_ROLES: dict[tuple[str, str], set[str]] = {
    ("PLACED", "ACCEPTED"): {"restaurant", "admin"},
    ("ACCEPTED", "READY"): {"restaurant", "admin"},
    ("READY", "PICKED_UP"): {"rider", "admin"},
    ("PICKED_UP", "DELIVERED"): {"rider", "admin"},
    ("PLACED", "CANCELLED"): {"customer", "restaurant", "admin"},
    ("ACCEPTED", "CANCELLED"): {"customer", "restaurant", "admin"},
    ("READY", "CANCELLED"): {"restaurant", "admin"},
}


def validate_transition(
    current_status: str,
    target_status: str,
    actor_role: str,
    payment_status: str,
    has_assigned_rider: bool,
) -> bool:
    """Validate an order state transition.

    Returns True if the transition changes state, False if it is a safe idempotent no-op
    (currently only ACCEPTED -> ACCEPTED after payment succeeded).
    Raises AppError on any illegal or unauthorized transition.
    """
    target = target_status.upper().strip()
    if target not in ORDER_STATUSES:
        raise AppError(
            "INVALID_STATUS",
            f"Unknown order status '{target_status}'.",
            status_code=422,
            details={"allowed_statuses": list(ORDER_STATUSES)},
        )

    # Idempotent no-op for ACCEPTED after payment webhook already transitioned the order.
    if current_status == "ACCEPTED" and target == "ACCEPTED" and payment_status == "PAID":
        if actor_role not in {"restaurant", "admin"}:
            raise AppError("FORBIDDEN", "Only the restaurant or admin can accept an order.", status_code=403)
        return False

    allowed_targets = LEGAL_TRANSITIONS.get(current_status, set())
    if target not in allowed_targets:
        raise AppError(
            "ILLEGAL_STATE_TRANSITION",
            f"Cannot transition order from '{current_status}' to '{target}'.",
            status_code=409,
            details={"from": current_status, "to": target, "allowed_next": sorted(allowed_targets)},
        )

    allowed_roles = TRANSITION_ROLES.get((current_status, target), set())
    if actor_role not in allowed_roles:
        raise AppError(
            "FORBIDDEN_TRANSITION",
            f"Role '{actor_role}' cannot transition order from '{current_status}' to '{target}'.",
            status_code=403,
            details={"allowed_roles": sorted(allowed_roles)},
        )

    if current_status == "PLACED" and target == "ACCEPTED" and payment_status != "PAID":
        raise AppError(
            "PAYMENT_REQUIRED",
            "Order cannot be accepted before payment succeeds.",
            status_code=409,
            details={"payment_status": payment_status},
        )

    if current_status == "READY" and target == "PICKED_UP" and not has_assigned_rider:
        raise AppError(
            "RIDER_NOT_ASSIGNED",
            "Order cannot be picked up before a rider is assigned.",
            status_code=409,
        )

    return True
