from __future__ import annotations

from typing import Optional

from app.geo import haversine_km

ROAD_DISTANCE_FACTOR = 1.3
DEFAULT_URBAN_SPEED_KMH = 22.0
MIN_SPEED_KMH = 10.0
MAX_SPEED_KMH = 45.0
PICKUP_HANDOFF_SECONDS = 90


def estimate_eta(
    order_status: str,
    rider_lat: Optional[float],
    rider_lng: Optional[float],
    pickup_lat: float,
    pickup_lng: float,
    dropoff_lat: float,
    dropoff_lng: float,
    rider_speed_kmh: Optional[float] = None,
) -> dict[str, Optional[float | int | str]]:
    """Estimate live ETA in seconds/minutes based on order stage and rider position."""
    if order_status == "DELIVERED":
        return {"eta_seconds": 0, "eta_minutes": 0.0, "distance_km": 0.0, "speed_kmh": None, "phase": "delivered"}
    if order_status == "CANCELLED":
        return {"eta_seconds": None, "eta_minutes": None, "distance_km": None, "speed_kmh": None, "phase": "cancelled"}

    speed = rider_speed_kmh if (rider_speed_kmh is not None and rider_speed_kmh > 0.5) else DEFAULT_URBAN_SPEED_KMH
    speed = max(MIN_SPEED_KMH, min(MAX_SPEED_KMH, speed))

    restaurant_to_customer = haversine_km(pickup_lat, pickup_lng, dropoff_lat, dropoff_lng) * ROAD_DISTANCE_FACTOR

    if order_status in ("PLACED", "ACCEPTED"):
        # Prep time baseline + travel distance
        prep_seconds = 600 if order_status == "PLACED" else 420
        travel_seconds = (restaurant_to_customer / DEFAULT_URBAN_SPEED_KMH) * 3600
        total = int(round(prep_seconds + travel_seconds))
        return {
            "eta_seconds": total,
            "eta_minutes": round(total / 60.0, 1),
            "distance_km": round(restaurant_to_customer, 2),
            "speed_kmh": round(DEFAULT_URBAN_SPEED_KMH, 1),
            "phase": "preparing",
        }

    if rider_lat is None or rider_lng is None:
        travel_seconds = (restaurant_to_customer / speed) * 3600
        total = int(round(travel_seconds + (PICKUP_HANDOFF_SECONDS if order_status == "READY" else 0)))
        return {
            "eta_seconds": total,
            "eta_minutes": round(total / 60.0, 1),
            "distance_km": round(restaurant_to_customer, 2),
            "speed_kmh": round(speed, 1),
            "phase": "awaiting_rider",
        }

    if order_status == "READY":
        rider_to_pickup = haversine_km(rider_lat, rider_lng, pickup_lat, pickup_lng) * ROAD_DISTANCE_FACTOR
        total_distance = rider_to_pickup + restaurant_to_customer
        total = int(round((total_distance / speed) * 3600 + PICKUP_HANDOFF_SECONDS))
        return {
            "eta_seconds": total,
            "eta_minutes": round(total / 60.0, 1),
            "distance_km": round(total_distance, 2),
            "speed_kmh": round(speed, 1),
            "phase": "en_route_to_pickup",
        }

    # PICKED_UP
    rider_to_dropoff = haversine_km(rider_lat, rider_lng, dropoff_lat, dropoff_lng) * ROAD_DISTANCE_FACTOR
    total = int(round((rider_to_dropoff / speed) * 3600))
    return {
        "eta_seconds": max(30, total) if rider_to_dropoff > 0.05 else 0,
        "eta_minutes": round((max(30, total) if rider_to_dropoff > 0.05 else 0) / 60.0, 1),
        "distance_km": round(rider_to_dropoff, 2),
        "speed_kmh": round(speed, 1),
        "phase": "en_route_to_customer",
    }
