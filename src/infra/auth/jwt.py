from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from src.kernel.config import settings


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("utf-8")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(f"{value}{padding}".encode("utf-8"))


def _encode(payload: dict[str, Any]) -> str:
    header = {"alg": settings.JWT_ALGORITHM, "typ": "JWT"}
    encoded_header = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    encoded_payload = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{encoded_header}.{encoded_payload}".encode("utf-8")
    signature = hmac.new(
        settings.JWT_SECRET_KEY.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()
    return f"{encoded_header}.{encoded_payload}.{_b64url_encode(signature)}"


def create_access_token(*, user_id: str, username: str | None = None, expires_minutes: int | None = None) -> str:
    expires_minutes = expires_minutes or settings.ACCESS_TOKEN_EXPIRE_MINUTES
    payload: dict[str, Any] = {
        "sub": user_id,
        "typ": "access",
        "exp": int((datetime.now(UTC) + timedelta(minutes=expires_minutes)).timestamp()),
    }
    if username:
        payload["username"] = username
    return _encode(payload)


def create_refresh_token(*, user_id: str, username: str | None = None, expires_days: int | None = None) -> str:
    expires_days = expires_days or max(1, settings.ACCESS_TOKEN_EXPIRE_MINUTES // (60 * 24))
    payload: dict[str, Any] = {
        "sub": user_id,
        "typ": "refresh",
        "exp": int((datetime.now(UTC) + timedelta(days=expires_days)).timestamp()),
    }
    if username:
        payload["username"] = username
    return _encode(payload)