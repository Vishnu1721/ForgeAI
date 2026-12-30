"""Request dependencies: database readiness, authentication context, RBAC and list parameters."""
from __future__ import annotations

import hmac
import os
import threading
from dataclasses import dataclass

import jwt
from fastapi import Depends, Header, HTTPException, Query, Request

from forgeai.bootstrap import init_database
from forgeai.observability import context as obs_context
from forgeai.security import decode_access_token, demo_auth_enabled, has_permission, rate_limit

_ready = False
_lock = threading.Lock()


def ensure_ready() -> None:
    """Run migrations and seeding once per process, lazily on first request."""
    global _ready
    if _ready:
        return
    with _lock:
        if not _ready:
            init_database()
            _ready = True


def reset_ready() -> None:
    global _ready
    _ready = False


@dataclass(frozen=True)
class Principal:
    tenant: str
    role: str
    actor: str
    user_id: int | None = None
    name: str | None = None
    token_jti: str | None = None
    token_exp: int | None = None
    demo: bool = False

    def __iter__(self):  # backwards-compatible tuple unpacking: tenant, role = principal
        return iter((self.tenant, self.role))

    def __getitem__(self, index: int) -> str:
        return (self.tenant, self.role)[index]

    @property
    def is_manager(self) -> bool:
        return self.role in ("manager", "admin")

    def can(self, permission: str) -> bool:
        return has_permission(self.role, permission)


def _demo_tokens() -> dict[str, tuple[str, str]]:
    return {
        os.getenv("SALES_TOKEN", "demo-sales"): ("demo", "sales"),
        os.getenv("MANAGER_TOKEN", "demo-manager"): ("demo", "manager"),
        os.getenv("OTHER_TOKEN", "other-sales"): ("other", "sales"),
    }


def _principal_from_jwt(token: str) -> Principal:
    from forgeai import models as m
    from forgeai.db import session_scope

    try:
        claims = decode_access_token(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"}) from exc
    # Re-check the user on every request so deactivation and role changes apply immediately.
    with session_scope() as session:
        user = session.get(m.User, claims.user_id)
        if user is None or not user.active or not user.tenant.active or user.tenant.slug != claims.tenant:
            raise HTTPException(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
        return Principal(tenant=user.tenant.slug, role=user.role, actor=user.email, user_id=user.id, name=user.name,
                         token_jti=claims.jti, token_exp=claims.exp)


def resolve_principal(authorization: str) -> Principal:
    """Authenticate an ``Authorization`` header value (JWT or development demo token) and apply the rate limit.

    Shared by the REST API and the MCP HTTP transport. Raises HTTPException(401/429).
    """
    ensure_ready()
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})
    token = authorization[7:].strip()
    principal: Principal | None = None
    if token.count(".") == 2:
        principal = _principal_from_jwt(token)
    elif demo_auth_enabled():
        for candidate, (tenant, role) in _demo_tokens().items():
            if hmac.compare_digest(candidate.encode(), token.encode()):
                principal = Principal(tenant=tenant, role=role, actor=f"{tenant}-{role}", demo=True)
                break
    if principal is None:
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})
    obs_context.bind(tenant=principal.tenant, actor=principal.actor, role=principal.role)
    try:
        from opentelemetry import trace

        trace.get_current_span().set_attributes({"forgeai.tenant": principal.tenant, "forgeai.role": principal.role})
    except Exception:  # pragma: no cover
        pass
    allowed, retry = rate_limit(f"user:{principal.tenant}:{principal.actor}", int(os.getenv("FORGE_RATE_LIMIT_PER_MINUTE", "600")), 60)
    if not allowed:
        raise HTTPException(429, "Rate limit exceeded", headers={"Retry-After": str(retry)})
    return principal


def auth(request: Request, authorization: str = Header("")) -> Principal:
    principal = resolve_principal(authorization)
    request.state.principal = principal
    return principal


def require_manager(p: Principal) -> None:
    if not p.is_manager:
        raise HTTPException(403, "Manager required")


def require(permission: str):
    """Dependency factory enforcing an RBAC permission."""

    def checker(p: Principal = Depends(auth)) -> Principal:
        if not p.can(permission):
            raise HTTPException(403, f"Missing permission: {permission}")
        return p

    return checker


def can_view_cost(p: Principal) -> bool:
    return p.can("cost:read")


@dataclass
class ListParams:
    q: str
    status: str
    sort: str
    page: int
    page_size: int


def list_params(
    q: str = Query("", max_length=200),
    status: str = Query("", max_length=40),
    sort: str = Query("", max_length=40, pattern=r"^-?[a-z_]*$"),
    page: int = Query(1, ge=1, le=100000),
    page_size: int = Query(1000, ge=1, le=1000),
) -> ListParams:
    return ListParams(q=q, status=status, sort=sort, page=page, page_size=page_size)
