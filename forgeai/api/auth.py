"""Authentication (login, refresh rotation, logout) and admin user management."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Cookie, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, update

from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import Principal, auth, ensure_ready, require
from forgeai.db import session_scope
from forgeai.security import (
    ROLES,
    create_access_token,
    demo_auth_enabled,
    hash_password,
    needs_rehash,
    new_refresh_token,
    rate_limit,
    refresh_ttl,
    revoke_access,
    token_digest,
    validate_password_strength,
    verify_password,
)

router = APIRouter(prefix="/api")
REFRESH_COOKIE = "forgeai_refresh"
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15


def _cookie_secure() -> bool:
    from forgeai.config import get_settings

    return get_settings().is_production or os.getenv("FORGE_COOKIE_SECURE", "false").lower() == "true"


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


def _user_view(u: m.User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "tenant": u.tenant.slug, "active": u.active,
            "last_login_at": s.ts(u.last_login_at)}


def _issue(session, response: Response, user: m.User, request: Request, family: str | None = None) -> dict:
    token, exp = create_access_token(user.id, user.tenant.slug, user.role, user.email)
    refresh = new_refresh_token()
    row = m.RefreshToken(user_id=user.id, tenant_id=user.tenant_id, token_hash=token_digest(refresh), family_id=family or uuid.uuid4().hex,
                         expires_at=datetime.now(timezone.utc) + timedelta(seconds=refresh_ttl()),
                         user_agent=(request.headers.get("user-agent") or "")[:300], ip=_client_ip(request))
    session.add(row)
    session.flush()
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=refresh_ttl(), httponly=True, secure=_cookie_secure(), samesite="strict", path="/api/auth")
    return {"access_token": token, "token_type": "bearer", "expires_at": exp, "user": _user_view(user)}, row


@router.get("/auth/config")
def auth_config():
    """Public: tells the login page whether development demo accounts are available."""
    return {"demo_accounts": demo_auth_enabled(), "password_min_length": 12}


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response):
    ensure_ready()
    email = body.email.lower()
    ip = _client_ip(request)
    limits = ((f"login-ip:{ip}", int(os.getenv("FORGE_LOGIN_RATE_PER_IP", "30"))), (f"login-email:{email}", int(os.getenv("FORGE_LOGIN_RATE_PER_EMAIL", "10"))))
    for key, limit in limits:
        allowed, retry = rate_limit(key, limit, 60)
        if not allowed:
            raise HTTPException(429, "Too many login attempts; try again later", headers={"Retry-After": str(retry)})
    with session_scope() as session:
        user = session.scalar(select(m.User).where(m.User.email == email))
        now = datetime.now(timezone.utc)
        locked = user is not None and user.locked_until is not None and _aware(user.locked_until) > now
        valid = verify_password(body.password, user.password_hash if user else None)
        if user is None or not valid or locked or not user.active or not user.tenant.active:
            if user is not None:
                if valid is False and not locked:
                    user.failed_logins += 1
                    if user.failed_logins >= MAX_FAILED_LOGINS:
                        user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
                        user.failed_logins = 0
                s.audit(session, user.tenant_id, "login_failed", str(user.id), email, user.role, "user",
                        {"reason": "locked" if locked else "inactive" if not user.active else "bad_password"}, ip)
            # Same response for unknown user, bad password, locked or inactive accounts (no enumeration).
            session.commit()
            raise HTTPException(401, "Invalid email or password")
        user.failed_logins = 0
        user.locked_until = None
        user.last_login_at = now
        if needs_rehash(user.password_hash):
            user.password_hash = hash_password(body.password)
        payload, _ = _issue(session, response, user, request)
        s.audit(session, user.tenant_id, "login", str(user.id), email, user.role, "user", {}, ip)
        return payload


@router.post("/auth/refresh")
def refresh(request: Request, response: Response, forgeai_refresh: str | None = Cookie(None)):
    ensure_ready()
    if not forgeai_refresh:
        raise HTTPException(401, "No refresh token")
    with session_scope() as session:
        row = session.scalar(select(m.RefreshToken).where(m.RefreshToken.token_hash == token_digest(forgeai_refresh)))
        now = datetime.now(timezone.utc)
        if row is None:
            raise HTTPException(401, "Invalid refresh token")
        if row.revoked_at is not None:
            # A rotated token was replayed: assume theft and revoke the whole family.
            session.execute(update(m.RefreshToken).where(m.RefreshToken.family_id == row.family_id, m.RefreshToken.revoked_at.is_(None)).values(revoked_at=now))
            s.audit(session, row.tenant_id, "refresh_token_reuse", str(row.user_id), None, None, "user", {"family": row.family_id}, _client_ip(request))
            session.commit()
            response.delete_cookie(REFRESH_COOKIE, path="/api/auth")
            raise HTTPException(401, "Refresh token reuse detected; please sign in again")
        user = session.get(m.User, row.user_id)
        if _aware(row.expires_at) < now or user is None or not user.active or not user.tenant.active:
            row.revoked_at = now
            session.commit()
            raise HTTPException(401, "Refresh token expired")
        payload, new_row = _issue(session, response, user, request, family=row.family_id)
        row.revoked_at = now
        row.replaced_by_id = new_row.id
        return payload


@router.post("/auth/logout")
def logout(request: Request, response: Response, forgeai_refresh: str | None = Cookie(None), p: Principal = Depends(auth)):
    with session_scope() as session:
        if forgeai_refresh:
            row = session.scalar(select(m.RefreshToken).where(m.RefreshToken.token_hash == token_digest(forgeai_refresh)))
            if row is not None and row.user_id == p.user_id:
                session.execute(update(m.RefreshToken).where(m.RefreshToken.family_id == row.family_id, m.RefreshToken.revoked_at.is_(None))
                                .values(revoked_at=datetime.now(timezone.utc)))
        if p.token_jti and p.token_exp:
            revoke_access(p.token_jti, p.token_exp)
        s.audit(session, s.tenant_id(session, p.tenant), "logout", str(p.user_id) if p.user_id else p.actor, p.actor, p.role, "user", {}, _client_ip(request))
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")
    return {"status": "signed_out"}


@router.get("/me")
def me(p: Principal = Depends(auth)):
    from forgeai.security import PERMISSIONS

    return {"tenant": p.tenant, "role": p.role, "email": p.actor if p.user_id else None, "name": p.name, "user_id": p.user_id,
            "demo": p.demo, "permissions": sorted(PERMISSIONS.get(p.role, set()))}


# ---------------------------------------------------------------- admin: users

class UserCreate(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=200)
    role: str
    password: str = Field(min_length=12, max_length=256)

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v not in ROLES:
            raise ValueError("Unknown role")
        return v

    @field_validator("password")
    @classmethod
    def _strength(cls, v):
        validate_password_strength(v)
        return v


class UserUpdate(BaseModel):
    role: str | None = None
    active: bool | None = None
    name: str | None = Field(None, min_length=1, max_length=200)

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v is not None and v not in ROLES:
            raise ValueError("Unknown role")
        return v


@router.get("/users")
def list_users(p: Principal = Depends(require("user:manage"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        return [_user_view(u) for u in session.scalars(select(m.User).where(m.User.tenant_id == tid).order_by(m.User.email))]


@router.post("/users", status_code=201)
def create_user(body: UserCreate, request: Request, p: Principal = Depends(require("user:manage"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        if session.scalar(select(m.User.id).where(m.User.email == body.email.lower())):
            raise HTTPException(409, "Email already registered")
        user = m.User(tenant_id=tid, email=body.email.lower(), name=body.name, role=body.role, password_hash=hash_password(body.password))
        session.add(user)
        session.flush()
        s.audit(session, tid, "user_create", str(user.id), p.actor, p.role, "user", {"email": user.email, "role": user.role}, _client_ip(request))
        return _user_view(user)


@router.patch("/users/{user_id}")
def update_user(body: UserUpdate, request: Request, user_id: int = Path(..., ge=1), p: Principal = Depends(require("user:manage"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        user = session.get(m.User, user_id)
        if user is None or user.tenant_id != tid:  # never reveal users of other tenants
            raise HTTPException(404, "users record not found")
        if user.id == p.user_id and (body.role not in (None, user.role) or body.active is False):
            raise HTTPException(403, "Administrators cannot change their own role or deactivate themselves")
        changes = body.model_dump(exclude_none=True)
        role_changed = body.role is not None and body.role != user.role
        for k, v in changes.items():
            setattr(user, k, v)
        if body.active is False or role_changed:
            session.execute(update(m.RefreshToken).where(m.RefreshToken.user_id == user.id, m.RefreshToken.revoked_at.is_(None))
                            .values(revoked_at=datetime.now(timezone.utc)))
        s.audit(session, tid, "user_update", str(user.id), p.actor, p.role, "user", changes, _client_ip(request))
        return _user_view(user)
