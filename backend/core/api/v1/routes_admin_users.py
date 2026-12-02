"""Administrator account management (mounted under /api/v1/admin, admin-gated).

Rules:
* admin and owner may list users, enable/disable accounts, change roles
  between ``user`` and ``admin`` and reset passwords;
* nobody can grant ``owner`` through the API (bootstrap/migration only);
* only the owner may modify another admin; nobody but the owner may modify the owner;
* an administrator cannot disable or demote themselves (prevents lock-out);
* disabling an account or resetting its password revokes all its sessions.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.api.v1.routes_auth import revoke_user_sessions
from core.auth import (
    ASSIGNABLE_ROLES,
    MIN_PASSWORD_LENGTH,
    PLACEHOLDER_USER_IDS,
    get_current_admin,
    get_password_hash,
    role_rank,
)
from core.models.models import User, UserSession
from core.repositories.database import get_db

router = APIRouter()


class UserUpdateRequest(BaseModel):
    role: Optional[str] = None
    is_active: Optional[bool] = None
    full_name: Optional[str] = None


class PasswordResetRequest(BaseModel):
    new_password: str


def _public(u: User, active_sessions: int = 0) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "full_name": u.full_name,
        "role": u.role,
        "is_active": bool(u.is_active),
        "two_factor_enabled": bool(u.two_factor_enabled),
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "active_sessions": active_sessions,
    }


def _target(db: Session, user_id: str, actor: User) -> User:
    target = db.query(User).filter(User.id == user_id).first()
    if target is None or target.id in PLACEHOLDER_USER_IDS:
        raise HTTPException(status_code=404, detail="User not found")
    if target.id != actor.id and role_rank(target.role) >= role_rank(actor.role):
        raise HTTPException(status_code=403, detail="You can only manage accounts with a lower role than yours.")
    return target


@router.get("/users")
def list_users(actor: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    from sqlalchemy import func

    counts = dict(
        db.query(UserSession.user_id, func.count(UserSession.id))
        .filter(UserSession.revoked == False)  # noqa: E712
        .group_by(UserSession.user_id)
        .all()
    )
    users = (
        db.query(User)
        .filter(~User.id.in_(PLACEHOLDER_USER_IDS), User.role != "guest")
        .order_by(User.created_at.asc())
        .all()
    )
    return {"users": [_public(u, counts.get(u.id, 0)) for u in users]}


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    req: UserUpdateRequest,
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    target = _target(db, user_id, actor)
    if target.id == actor.id and (req.is_active is False or (req.role and role_rank(req.role) < role_rank(actor.role))):
        raise HTTPException(status_code=400, detail="You cannot disable or demote your own account.")
    if req.role is not None:
        new_role = req.role.strip().lower()
        if new_role not in ASSIGNABLE_ROLES:
            raise HTTPException(status_code=400, detail=f"Role must be one of {list(ASSIGNABLE_ROLES)}")
        if role_rank(new_role) >= role_rank(actor.role):
            raise HTTPException(status_code=403, detail="You cannot grant a role equal to or above your own.")
        target.role = new_role
    if req.full_name is not None:
        target.full_name = req.full_name.strip()[:120]
    revoke = False
    if req.is_active is not None:
        target.is_active = bool(req.is_active)
        revoke = not target.is_active
    db.commit()
    if revoke:
        revoke_user_sessions(db, target.id)
    db.refresh(target)
    return {"status": "success", "user": _public(target)}


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: str,
    req: PasswordResetRequest,
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    target = _target(db, user_id, actor)
    if len(req.new_password or "") < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters long")
    target.hashed_password = get_password_hash(req.new_password)
    db.commit()
    revoked = revoke_user_sessions(db, target.id)
    return {"status": "success", "revoked_sessions": revoked}


@router.post("/users/{user_id}/revoke-sessions")
def revoke_sessions(user_id: str, actor: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    target = _target(db, user_id, actor)
    return {"status": "success", "revoked_sessions": revoke_user_sessions(db, target.id)}
