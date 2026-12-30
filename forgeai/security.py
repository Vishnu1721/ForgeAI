"""Password hashing, JWT access/refresh tokens, RBAC permissions and rate limiting."""
from __future__ import annotations

import hashlib
import os
import secrets
import time
import uuid
from dataclasses import dataclass

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from forgeai import cache
from forgeai.config import get_settings

ISSUER = "forgeai"
AUDIENCE = "forgeai-api"
ALGORITHM = "HS256"

_hasher = PasswordHasher()  # argon2id with library-recommended parameters
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-password")
_dev_secret = secrets.token_urlsafe(48)


def access_ttl() -> int:
    return int(os.getenv("JWT_ACCESS_TTL_SECONDS", "900"))


def refresh_ttl() -> int:
    return int(os.getenv("JWT_REFRESH_TTL_SECONDS", str(7 * 24 * 3600)))


def jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET")
    if secret:
        return secret
    if get_settings().is_production:
        raise RuntimeError("JWT_SECRET is required in production")
    # Development: an ephemeral per-process secret (tokens are invalidated on restart).
    return _dev_secret


def demo_auth_enabled() -> bool:
    if get_settings().is_production:
        return False
    return os.getenv("FORGE_DEMO_AUTH", "true").lower() in {"1", "true", "yes"}


# ---------------------------------------------------------------- passwords

PASSWORD_MIN_LENGTH = 12


def validate_password_strength(password: str) -> None:
    if len(password) < PASSWORD_MIN_LENGTH or len(password) > 256:
        raise ValueError(f"Password must be {PASSWORD_MIN_LENGTH}-256 characters")
    classes = sum(any(f(c) for c in password) for f in (str.islower, str.isupper, str.isdigit, lambda c: not c.isalnum()))
    if classes < 3:
        raise ValueError("Password must mix at least three of: lowercase, uppercase, digits, symbols")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-work verification (a dummy hash is checked when the user does not exist)."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


# ---------------------------------------------------------------- tokens

@dataclass(frozen=True)
class AccessClaims:
    user_id: int
    tenant: str
    role: str
    email: str
    jti: str
    exp: int


def create_access_token(user_id: int, tenant: str, role: str, email: str) -> tuple[str, int]:
    now = int(time.time())
    exp = now + access_ttl()
    payload = {"sub": str(user_id), "tid": tenant, "role": role, "email": email, "jti": uuid.uuid4().hex, "iat": now, "nbf": now,
               "exp": exp, "iss": ISSUER, "aud": AUDIENCE, "typ": "access"}
    return jwt.encode(payload, jwt_secret(), algorithm=ALGORITHM), exp


def decode_access_token(token: str) -> AccessClaims:
    payload = jwt.decode(token, jwt_secret(), algorithms=[ALGORITHM], audience=AUDIENCE, issuer=ISSUER,
                         options={"require": ["sub", "tid", "role", "jti", "exp", "iat", "typ"]})
    if payload.get("typ") != "access":
        raise jwt.InvalidTokenError("wrong token type")
    if is_revoked(payload["jti"]):
        raise jwt.InvalidTokenError("revoked")
    return AccessClaims(int(payload["sub"]), payload["tid"], payload["role"], payload.get("email", ""), payload["jti"], int(payload["exp"]))


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def revoke_access(jti: str, exp: int) -> None:
    """Deny-list an access token id until it would have expired anyway."""
    ttl = max(1, exp - int(time.time()))
    cache.set_json(f"forgeai:revoked:{jti}", 1, ttl=ttl)


def is_revoked(jti: str) -> bool:
    return cache.get_json(f"forgeai:revoked:{jti}") is not None


# ---------------------------------------------------------------- RBAC

ROLES = ("sales", "manager", "admin")
PERMISSIONS: dict[str, set[str]] = {
    "sales": {"rfq:create", "quote:read", "quote:review", "quote:send", "quote:accept", "quote:reject", "catalog:read", "customer:read",
              "policy:read", "audit:read:own", "order:read", "outbox:read"},
    "manager": {"rfq:create", "quote:read", "quote:review", "quote:approve", "quote:send", "quote:accept", "quote:reject", "catalog:read",
                "catalog:write", "customer:read", "policy:read", "policy:write", "audit:read", "order:read", "outbox:read", "cost:read",
                "workflow:operate", "integration:sync", "order:fulfil"},
    "admin": set(),
}
PERMISSIONS["admin"] = PERMISSIONS["manager"] | {"user:manage", "integration:manage"}


def has_permission(role: str, permission: str) -> bool:
    return permission in PERMISSIONS.get(role, set())


# ---------------------------------------------------------------- rate limiting

def rate_limit(key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Fixed-window counter in Redis (or memory). Returns (allowed, retry_after_seconds)."""
    window = int(time.time() // window_seconds)
    bucket = f"forgeai:rl:{key}:{window}"
    try:
        b = cache.backend()
        count = b.incr(bucket)
        if count == 1 and hasattr(b, "client"):
            b.client.expire(bucket, window_seconds + 1)
    except Exception:
        return True, 0  # fail open on cache outage; authentication still applies
    if count > limit:
        return False, window_seconds - int(time.time()) % window_seconds
    return True, 0
