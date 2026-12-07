"""Administrator account & entitlement management (mounted under /api/v1/admin).

Rules:
* admin and owner may list users, enable/disable accounts, manage standard/pro tiers,
  change user roles and reset passwords;
* nobody can grant ``owner`` through the API (bootstrap/migration only);
* only the owner may modify another admin or reconcile admin entitlement entries;
* an administrator cannot disable or demote themselves (prevents lock-out);
* disabling an account, suspending entitlement, or resetting password revokes sessions;
* every role, entitlement, status, and recovery mutation writes an immutable audit entry.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_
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
from core.auth.entitlements import (
    VALID_ENTITLEMENT_STATUSES,
    VALID_USER_TIERS,
    get_registry_summary,
    get_user_entitlement_summary,
    reconcile_company_registry,
    record_audit_event,
)
from core.models.models import EntitlementAuditLog, EntitlementEntry, User, UserSession
from core.repositories.database import get_db

router = APIRouter()


class UserUpdateRequest(BaseModel):
    role: Optional[str] = None
    is_active: Optional[bool] = None
    full_name: Optional[str] = None
    entitlement_tier: Optional[str] = None
    company_account_id: Optional[str] = None


class PasswordResetRequest(BaseModel):
    new_password: str


class EntitlementReconcileRequest(BaseModel):
    records: List[Dict[str, Any]]
    require_exact_69: bool = True
    source: str = "admin_api"


class EntitlementEntryUpdateRequest(BaseModel):
    status: Optional[str] = None
    account_email: Optional[str] = None
    linked_user_id: Optional[str] = None
    notes: Optional[str] = None


def _require_owner(actor: User) -> User:
    if (actor.role or "").lower() != "owner":
        raise HTTPException(
            status_code=403,
            detail="Only the institutional root owner may perform this administrative entitlement action.",
        )
    return actor


def _public(u: User, active_sessions: int = 0) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "full_name": u.full_name,
        "role": u.role,
        "entitlement_tier": getattr(u, "entitlement_tier", "standard") or "standard",
        "company_account_id": getattr(u, "company_account_id", None),
        "email_verified": bool(getattr(u, "email_verified", False)),
        "entitlement": get_user_entitlement_summary(u),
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
def list_users(
    q: Optional[str] = Query(default=None),
    role: Optional[str] = Query(default=None),
    entitlement_tier: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    counts = dict(
        db.query(UserSession.user_id, func.count(UserSession.id))
        .filter(UserSession.revoked == False)  # noqa: E712
        .group_by(UserSession.user_id)
        .all()
    )
    query = db.query(User).filter(~User.id.in_(PLACEHOLDER_USER_IDS), User.role != "guest")
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                User.email.ilike(like),
                User.full_name.ilike(like),
                User.company_account_id.ilike(like),
                User.id.ilike(like),
            )
        )
    if role and role.strip():
        query = query.filter(User.role == role.strip().lower())
    if entitlement_tier and entitlement_tier.strip():
        query = query.filter(User.entitlement_tier == entitlement_tier.strip().lower())
    if status == "active":
        query = query.filter(User.is_active == True)  # noqa: E712
    elif status == "suspended":
        query = query.filter(User.is_active == False)  # noqa: E712

    total = query.count()
    users = (
        query.order_by(User.created_at.asc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return {
        "users": [_public(u, counts.get(u.id, 0)) for u in users],
        "total": total,
        "page": page,
        "limit": limit,
        "registry": get_registry_summary(db),
    }


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    req: UserUpdateRequest,
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    target = _target(db, user_id, actor)
    before = {
        "role": target.role,
        "is_active": bool(target.is_active),
        "entitlement_tier": getattr(target, "entitlement_tier", "standard"),
        "company_account_id": getattr(target, "company_account_id", None),
        "full_name": target.full_name,
    }
    if target.id == actor.id and (req.is_active is False or (req.role and role_rank(req.role) < role_rank(actor.role))):
        raise HTTPException(status_code=400, detail="You cannot disable or demote your own account.")
    if req.role is not None:
        new_role = req.role.strip().lower()
        if new_role not in ASSIGNABLE_ROLES:
            raise HTTPException(status_code=400, detail=f"Role must be one of {list(ASSIGNABLE_ROLES)}")
        if role_rank(new_role) >= role_rank(actor.role):
            raise HTTPException(status_code=403, detail="You cannot grant a role equal to or above your own.")
        if new_role == "pro":
            # "pro" is a customer entitlement tier, never an administrative role.
            target.role = "user"
            target.entitlement_tier = "pro"
        else:
            target.role = new_role
    if req.entitlement_tier is not None:
        new_tier = req.entitlement_tier.strip().lower()
        if new_tier not in VALID_USER_TIERS:
            raise HTTPException(status_code=400, detail=f"Entitlement tier must be one of {sorted(VALID_USER_TIERS)}")
        target.entitlement_tier = new_tier
    if req.company_account_id is not None:
        target.company_account_id = req.company_account_id.strip()[:128] or None
    if req.full_name is not None:
        target.full_name = req.full_name.strip()[:120]
    revoke = False
    if req.is_active is not None:
        target.is_active = bool(req.is_active)
        revoke = not target.is_active

    after = {
        "role": target.role,
        "is_active": bool(target.is_active),
        "entitlement_tier": getattr(target, "entitlement_tier", "standard"),
        "company_account_id": getattr(target, "company_account_id", None),
        "full_name": target.full_name,
    }
    record_audit_event(
        db,
        actor_user_id=actor.id,
        action="admin_user_updated",
        target_user_id=target.id,
        company_account_id=target.company_account_id,
        before_state=before,
        after_state=after,
        detail=f"Updated by {actor.email}",
        commit=False,
    )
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
    record_audit_event(
        db,
        actor_user_id=actor.id,
        action="admin_password_reset",
        target_user_id=target.id,
        detail=f"Password reset by {actor.email}",
        commit=False,
    )
    db.commit()
    revoked = revoke_user_sessions(db, target.id)
    return {"status": "success", "revoked_sessions": revoked}


@router.post("/users/{user_id}/revoke-sessions")
def revoke_sessions(user_id: str, actor: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    target = _target(db, user_id, actor)
    revoked = revoke_user_sessions(db, target.id)
    record_audit_event(
        db,
        actor_user_id=actor.id,
        action="admin_sessions_revoked",
        target_user_id=target.id,
        after_state={"revoked_sessions": revoked},
        detail=f"Sessions revoked by {actor.email}",
        commit=True,
    )
    return {"status": "success", "revoked_sessions": revoked}


@router.get("/entitlements")
def list_entitlements(
    q: Optional[str] = Query(default=None),
    entitlement_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = db.query(EntitlementEntry)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                EntitlementEntry.company_account_id.ilike(like),
                EntitlementEntry.account_email.ilike(like),
                EntitlementEntry.assigned_user_id.ilike(like),
            )
        )
    if entitlement_type and entitlement_type.strip():
        query = query.filter(EntitlementEntry.entitlement_type == entitlement_type.strip().lower())
    if status and status.strip():
        query = query.filter(EntitlementEntry.status == status.strip().lower())

    total = query.count()
    entries = (
        query.order_by(EntitlementEntry.entitlement_type.asc(), EntitlementEntry.company_account_id.asc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return {
        "summary": get_registry_summary(db),
        "entries": [
            {
                "id": e.id,
                "company_account_id": e.company_account_id,
                "entitlement_type": e.entitlement_type,
                "status": e.status,
                "account_email": e.account_email,
                "linked_user_id": e.assigned_user_id,
                "assigned_user_id": e.assigned_user_id,
                "source": e.source,
                "notes": e.notes,
                "reconciled_at": e.updated_at.isoformat() if e.updated_at else None,
            }
            for e in entries
        ],
        "total": total,
        "page": page,
        "limit": limit,
    }


@router.post("/entitlements/reconcile")
def reconcile_entitlements(
    req: EntitlementReconcileRequest,
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    _require_owner(actor)
    try:
        report = reconcile_company_registry(
            db,
            req.records,
            actor_user_id=actor.id,
            source=req.source,
            require_exact_69=req.require_exact_69,
        )
        return {"status": "success", "report": report, "summary": get_registry_summary(db)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/entitlements/{entry_id}")
def update_entitlement_entry(
    entry_id: str,
    req: EntitlementEntryUpdateRequest,
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    entry = db.query(EntitlementEntry).filter(EntitlementEntry.id == entry_id).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Entitlement entry not found")
    if entry.entitlement_type == "admin":
        _require_owner(actor)

    before = {
        "status": entry.status,
        "account_email": entry.account_email,
        "assigned_user_id": entry.assigned_user_id,
        "notes": entry.notes,
    }
    if req.status is not None:
        clean_status = req.status.strip().lower()
        if clean_status not in VALID_ENTITLEMENT_STATUSES:
            raise HTTPException(status_code=400, detail=f"Status must be one of {sorted(VALID_ENTITLEMENT_STATUSES)}")
        entry.status = clean_status
    if req.account_email is not None:
        entry.account_email = req.account_email.strip().lower() or None
    if req.linked_user_id is not None:
        if req.linked_user_id:
            target = db.query(User).filter(User.id == req.linked_user_id).first()
            if not target:
                raise HTTPException(status_code=404, detail="Linked user not found")
            entry.assigned_user_id = target.id
            target.company_account_id = entry.company_account_id
            target.entitlement_tier = "pro" if entry.status == "active" else "standard"
        else:
            entry.assigned_user_id = None
    if req.notes is not None:
        entry.notes = req.notes.strip()[:500] or None

    if entry.assigned_user_id:
        linked = db.query(User).filter(User.id == entry.assigned_user_id).first()
        if linked:
            linked.entitlement_tier = "pro" if entry.status == "active" else "standard"
            if entry.status in {"suspended", "revoked"} and (linked.role or "").lower() != "owner":
                revoke_user_sessions(db, linked.id)

    record_audit_event(
        db,
        actor_user_id=actor.id,
        action="entitlement_entry_updated",
        target_user_id=entry.assigned_user_id,
        company_account_id=entry.company_account_id,
        before_state=before,
        after_state={
            "status": entry.status,
            "account_email": entry.account_email,
            "assigned_user_id": entry.assigned_user_id,
            "notes": entry.notes,
        },
        detail=f"Entry updated by {actor.email}",
        commit=False,
    )
    db.commit()
    db.refresh(entry)
    return {
        "status": "success",
        "entry": {
            "id": entry.id,
            "company_account_id": entry.company_account_id,
            "entitlement_type": entry.entitlement_type,
            "status": entry.status,
            "account_email": entry.account_email,
            "linked_user_id": entry.assigned_user_id,
            "assigned_user_id": entry.assigned_user_id,
            "source": entry.source,
            "notes": entry.notes,
        },
        "summary": get_registry_summary(db),
    }


@router.get("/audit-logs")
def list_audit_logs(
    action: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    actor: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = db.query(EntitlementAuditLog)
    if action and action.strip():
        query = query.filter(EntitlementAuditLog.action == action.strip())
    rows = query.order_by(EntitlementAuditLog.created_at.desc()).limit(limit).all()
    return {
        "logs": [
            {
                "id": r.id,
                "actor_user_id": r.actor_user_id,
                "target_user_id": r.target_user_id,
                "company_account_id": r.company_account_id,
                "action": r.action,
                "before_state": json.loads(r.before_state) if r.before_state else None,
                "after_state": json.loads(r.after_state) if r.after_state else None,
                "detail": r.detail,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }
