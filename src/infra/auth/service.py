from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from src.infra.auth.models import AuthTokenBundle, PublicUser, UserRecord
from src.infra.storage.local_mongo import get_local_mongo_store
from src.kernel.config import settings


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class AuthenticationError(Exception):
    pass


class AuthService:
    def __init__(self) -> None:
        self.store = get_local_mongo_store()

    @property
    def users(self):
        return self.store.collection("local_users")

    def ensure_default_user(self) -> None:
        username = getattr(settings, "DEFAULT_ADMIN_USERNAME", "demo").strip().lower()
        if not username:
            return
        if self.get_user_by_username(username) is not None:
            return
        self.create_user(
            username=username,
            password=getattr(settings, "DEFAULT_ADMIN_PASSWORD", "demo12345"),
            display_name=getattr(settings, "DEFAULT_ADMIN_DISPLAY_NAME", "Demo User"),
        )

    def _default_roles_for_new_user(self) -> list[str]:
        if self.users.find_one({}) is None:
            return ["admin"]
        default_role = str(getattr(settings, "DEFAULT_USER_ROLE", "user") or "user").strip()
        return [default_role or "user"]

    def _roles_for_loaded_user(self, username: str, roles: list[str] | None) -> list[str]:
        if roles:
            return roles
        default_admin = str(getattr(settings, "DEFAULT_ADMIN_USERNAME", "demo") or "demo").strip().lower()
        if username.strip().lower() == default_admin:
            return ["admin"]
        default_role = str(getattr(settings, "DEFAULT_USER_ROLE", "user") or "user").strip()
        return [default_role or "user"]

    def create_user(
        self,
        *,
        username: str,
        password: str,
        display_name: str | None = None,
        roles: list[str] | None = None,
    ) -> UserRecord:
        normalized = username.strip().lower()
        if len(normalized) < 3:
            raise AuthenticationError("Username must be at least 3 characters.")
        if len(password) < 8:
            raise AuthenticationError("Password must be at least 8 characters.")
        if self.get_user_by_username(normalized) is not None:
            raise AuthenticationError("Username already exists.")

        now = _utc_now()
        user = UserRecord(
            id=uuid4().hex,
            username=normalized,
            password_hash=self.hash_password(password),
            display_name=(display_name or normalized).strip() or normalized,
            roles=roles or self._default_roles_for_new_user(),
            created_at=now,
            updated_at=now,
        )
        self.users.insert_one({**user.model_dump(), "_id": user.id})
        return user

    def authenticate(self, *, username: str, password: str) -> UserRecord:
        user = self.get_user_by_username(username.strip().lower())
        if user is None or not self.verify_password(password, user.password_hash):
            raise AuthenticationError("Invalid username or password.")
        return user

    def get_user_by_username(self, username: str) -> UserRecord | None:
        row = self.users.find_one({"username": username})
        if row:
            row.pop("_id", None)
            row["roles"] = self._roles_for_loaded_user(row.get("username", ""), row.get("roles"))
        return UserRecord(**row) if row else None

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        row = self.users.find_one({"id": user_id})
        if row:
            row.pop("_id", None)
            row["roles"] = self._roles_for_loaded_user(row.get("username", ""), row.get("roles"))
        return UserRecord(**row) if row else None

    def issue_token_bundle(self, user: UserRecord) -> AuthTokenBundle:
        expire_minutes = getattr(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", None)
        if expire_minutes is None:
            expire_minutes = settings.ACCESS_TOKEN_EXPIRE_HOURS * 60
        expires_in = expire_minutes * 60
        payload = {
            "sub": user.id,
            "username": user.username,
            "exp": int((datetime.now(UTC) + timedelta(seconds=expires_in)).timestamp()),
        }
        token = self.encode_token(payload)
        return AuthTokenBundle(
            access_token=token,
            expires_in=expires_in,
            user=self.to_public_user(user),
        )

    def get_current_user(self, token: str) -> UserRecord:
        payload = self.decode_token(token)
        user_id = payload.get("sub")
        if not isinstance(user_id, str) or not user_id:
            raise AuthenticationError("Invalid token payload.")
        user = self.get_user_by_id(user_id)
        if user is None:
            raise AuthenticationError("User no longer exists.")
        return user

    def to_public_user(self, user: UserRecord) -> PublicUser:
        return PublicUser(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            roles=list(user.roles or []),
        )

    def hash_password(self, password: str) -> str:
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            120000,
        )
        return f"pbkdf2_sha256$120000${salt}${digest.hex()}"

    def verify_password(self, password: str, password_hash: str) -> bool:
        try:
            scheme, iterations, salt, expected = password_hash.split("$", 3)
        except ValueError as exc:  # pragma: no cover - defensive path
            raise AuthenticationError("Stored password hash is invalid.") from exc
        if scheme != "pbkdf2_sha256":
            raise AuthenticationError("Unsupported password hash scheme.")
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            int(iterations),
        )
        return hmac.compare_digest(digest.hex(), expected)

    def encode_token(self, payload: dict[str, Any]) -> str:
        header = {"alg": settings.JWT_ALGORITHM, "typ": "JWT"}
        encoded_header = self._b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        encoded_payload = self._b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{encoded_header}.{encoded_payload}".encode("utf-8")
        signature = hmac.new(
            settings.JWT_SECRET_KEY.encode("utf-8"),
            signing_input,
            hashlib.sha256,
        ).digest()
        return f"{encoded_header}.{encoded_payload}.{self._b64url_encode(signature)}"

    def decode_token(self, token: str) -> dict[str, Any]:
        try:
            encoded_header, encoded_payload, encoded_signature = token.split(".")
        except ValueError as exc:
            raise AuthenticationError("Invalid token format.") from exc

        signing_input = f"{encoded_header}.{encoded_payload}".encode("utf-8")
        expected_signature = hmac.new(
            settings.JWT_SECRET_KEY.encode("utf-8"),
            signing_input,
            hashlib.sha256,
        ).digest()
        provided_signature = self._b64url_decode(encoded_signature)
        if not hmac.compare_digest(expected_signature, provided_signature):
            raise AuthenticationError("Token signature is invalid.")

        payload = json.loads(self._b64url_decode(encoded_payload).decode("utf-8"))
        exp = payload.get("exp")
        if not isinstance(exp, int):
            raise AuthenticationError("Token expiration is missing.")
        if datetime.now(UTC).timestamp() >= exp:
            raise AuthenticationError("Token has expired.")
        return payload

    def _b64url_encode(self, value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("utf-8")

    def _b64url_decode(self, value: str) -> bytes:
        padding = "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode(f"{value}{padding}".encode("utf-8"))


_service = AuthService()


def get_auth_service() -> AuthService:
    return _service
