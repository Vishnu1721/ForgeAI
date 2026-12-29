"""Request dependencies: database readiness, authentication context and list parameters."""
from __future__ import annotations

import hmac
import os
import threading
from dataclasses import dataclass

from fastapi import Header, HTTPException, Query

from forgeai.bootstrap import init_database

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

    def __iter__(self):  # backwards-compatible tuple unpacking: tenant, role = principal
        return iter((self.tenant, self.role))

    def __getitem__(self, index: int) -> str:
        return (self.tenant, self.role)[index]

    @property
    def is_manager(self) -> bool:
        return self.role in ("manager", "admin")


def _demo_tokens() -> dict[str, tuple[str, str]]:
    return {
        os.getenv("SALES_TOKEN", "demo-sales"): ("demo", "sales"),
        os.getenv("MANAGER_TOKEN", "demo-manager"): ("demo", "manager"),
        os.getenv("OTHER_TOKEN", "other-sales"): ("other", "sales"),
    }


def auth(authorization: str = Header("")) -> Principal:
    ensure_ready()
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Invalid token")
    token = authorization[7:]
    for candidate, (tenant, role) in _demo_tokens().items():
        if hmac.compare_digest(candidate.encode(), token.encode()):
            return Principal(tenant=tenant, role=role, actor=f"{tenant}-{role}")
    raise HTTPException(401, "Invalid token")


def require_manager(p: Principal) -> None:
    if not p.is_manager:
        raise HTTPException(403, "Manager required")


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
