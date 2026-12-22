from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Optional

import jwt
from fastapi import Depends, Header, Query, Request

from app.config import get_settings
from app.errors import AppError

VALID_ROLES = {"customer", "restaurant", "rider", "admin"}


@dataclass(frozen=True)
class AuthUser:
    id: str
    role: str
    name: str = ""


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt, expected_hex = stored_hash.split("$", 2)
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return hmac.compare_digest(actual, expected_hex)


def create_access_token(user_id: str, role: str, name: str = "", expires_hours: Optional[int] = None) -> str:
    settings = get_settings()
    now = int(time.time())
    ttl = (expires_hours if expires_hours is not None else settings.jwt_expire_hours) * 3600
    payload = {
        "sub": user_id,
        "role": role,
        "name": name,
        "iat": now,
        "exp": now + ttl,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> AuthUser:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        raise AppError("TOKEN_EXPIRED", "Authentication token has expired.", status_code=401)
    except jwt.InvalidTokenError:
        raise AppError("INVALID_TOKEN", "Invalid authentication token.", status_code=401)

    role = str(payload.get("role", ""))
    if role not in VALID_ROLES:
        raise AppError("INVALID_ROLE", "Token carries an unrecognized role.", status_code=401)
    return AuthUser(id=str(payload["sub"]), role=role, name=str(payload.get("name", "")))


def _extract_bearer(authorization: Optional[str], token_query: Optional[str]) -> str:
    if authorization:
        parts = authorization.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
        raise AppError("INVALID_AUTH_HEADER", "Authorization header must be 'Bearer <token>'.", status_code=401)
    if token_query:
        return token_query.strip()
    raise AppError("AUTHENTICATION_REQUIRED", "Missing bearer token.", status_code=401)


async def get_current_user(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
) -> AuthUser:
    raw = _extract_bearer(authorization, token)
    user = decode_access_token(raw)
    request.state.user = user
    return user


def require_roles(*allowed_roles: str):
    allowed = set(allowed_roles)

    async def _dependency(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        if user.role not in allowed:
            raise AppError(
                "FORBIDDEN",
                f"Role '{user.role}' is not permitted for this action.",
                status_code=403,
                details={"allowed_roles": sorted(allowed)},
            )
        return user

    return _dependency


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: Optional[str],
    secret: str,
    tolerance_seconds: int = 300,
    now_ts: Optional[int] = None,
) -> int:
    """Verify `X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, '<t>.<raw_body>')>`.

    Returns the verified unix timestamp `t`. Raises AppError(401) on any failure.
    """
    if not signature_header:
        raise AppError("WEBHOOK_SIGNATURE_MISSING", "Missing X-Signature header.", status_code=401)

    t_val: Optional[str] = None
    v1_values: list[str] = []
    for item in signature_header.split(","):
        if "=" not in item:
            continue
        key, val = item.strip().split("=", 1)
        key = key.strip()
        val = val.strip()
        if key == "t":
            t_val = val
        elif key == "v1":
            v1_values.append(val.lower())

    if not t_val or not v1_values:
        raise AppError(
            "WEBHOOK_SIGNATURE_MALFORMED",
            "X-Signature must contain 't=<unix seconds>,v1=<hmac hex>'.",
            status_code=401,
        )

    try:
        timestamp = int(t_val)
    except ValueError:
        raise AppError("WEBHOOK_TIMESTAMP_INVALID", "Signature timestamp 't' must be an integer.", status_code=401)

    current = int(now_ts if now_ts is not None else time.time())
    if abs(current - timestamp) > tolerance_seconds:
        raise AppError(
            "WEBHOOK_SIGNATURE_EXPIRED",
            "Webhook timestamp is outside the allowed replay tolerance window.",
            status_code=401,
            details={"tolerance_seconds": tolerance_seconds},
        )

    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest().lower()

    if not any(hmac.compare_digest(expected, candidate) for candidate in v1_values):
        raise AppError("WEBHOOK_SIGNATURE_INVALID", "Webhook signature verification failed.", status_code=401)

    return timestamp


def sign_webhook_payload(raw_body: bytes, secret: str, timestamp: Optional[int] = None) -> str:
    """Helper used by tests and scripts to compute valid X-Signature headers."""
    ts = int(timestamp if timestamp is not None else time.time())
    signed_payload = f"{ts}.".encode("utf-8") + raw_body
    sig = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"
