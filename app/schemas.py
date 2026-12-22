from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, Field


class GeoPoint(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)


# --- Auth ---

class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=6, max_length=128)
    name: str = Field(..., min_length=1, max_length=120)
    role: str = Field(..., pattern="^(customer|restaurant|rider|admin)$")
    lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    lng: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    capacity: int = Field(default=2, ge=1, le=10)


class LoginRequest(BaseModel):
    email: str
    password: str


class AuthResponse(BaseModel):
    token: str
    user_id: str
    role: str
    name: str
    restaurant_id: Optional[str] = None
    rider_id: Optional[str] = None


# --- Orders ---

class OrderItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    quantity: int = Field(default=1, ge=1, le=100)
    price: float = Field(..., ge=0.0)


class CreateOrderRequest(BaseModel):
    restaurant_id: Optional[str] = None
    items: List[OrderItem] = Field(default_factory=list)
    total: Optional[float] = Field(default=None, ge=0.0)
    currency: str = Field(default="INR", max_length=10)
    pickup: Optional[GeoPoint] = None
    dropoff: Optional[GeoPoint] = None
    delivery_address: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=500)


class UpdateOrderStatusRequest(BaseModel):
    status: str = Field(..., min_length=1, max_length=32)
    reason: Optional[str] = Field(default=None, max_length=300)


# --- Riders ---

class RiderLocationRequest(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    speed_kmh: Optional[float] = Field(default=None, ge=0.0, le=120.0)
    heading_deg: Optional[float] = Field(default=None, ge=0.0, lt=360.0)
    timestamp: Optional[float] = None


# --- Eval hook ---

class EvalActorsRequest(BaseModel):
    riders: int = Field(default=0, ge=0, le=500)
    restaurants: int = Field(default=0, ge=0, le=100)
    customers: int = Field(default=0, ge=0, le=500)
    near: Optional[GeoPoint] = None
    rider_capacity: int = Field(default=2, ge=1, le=10)


# --- Support ---

class SupportAskRequest(BaseModel):
    order_id: Optional[str] = None
    question: str = Field(..., min_length=2, max_length=1000)


class PaymentWebhookPayload(BaseModel):
    id: str = Field(..., min_length=1, max_length=200)
    type: str = Field(..., min_length=1, max_length=100)
    data: dict[str, Any] = Field(default_factory=dict)
