"""Desktop-first local identity, onboarding, settings, workspaces, diagnostics & telemetry routes."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from core.auth import (
    MIN_PASSWORD_LENGTH,
    PLACEHOLDER_USER_IDS,
    get_current_admin,
    get_current_user,
    get_password_hash,
    is_admin_role,
    is_desktop_mode,
)
from core.api.v1.routes_auth import EMAIL_REGEX, issue_session_token, revoke_user_sessions
from core.hardware.detector import HardwareDetector
from core.hardware.models import ModelRegistry
from core.models.models import (
    ActivityEntry,
    ChatMessage,
    Conversation,
    Dataset,
    DocumentJob,
    DocumentRecord,
    DocumentReport,
    NotificationItem,
    PipelineStage,
    User,
    UserSettings,
    WorkflowRun,
    Workspace,
)
from core.paths import get_data_root, get_db_path, get_directory_size_bytes, get_logs_dir
from core.repositories.database import SessionLocal, check_db_integrity, engine, get_db
from core.security.credentials import credential_store

router = APIRouter()
START_TIME = time.time()


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def log_activity(
    db: Session,
    owner_id: str,
    action: str,
    category: str = "platform",
    detail: Optional[str] = None,
) -> None:
    try:
        db.add(ActivityEntry(owner_id=owner_id, action=action, category=category, detail=detail))
        db.commit()
    except Exception:
        db.rollback()


def add_notification(
    db: Session,
    owner_id: str,
    title: str,
    message: str,
    severity: str = "info",
) -> None:
    try:
        db.add(NotificationItem(owner_id=owner_id, title=title, message=message, severity=severity))
        db.commit()
    except Exception:
        db.rollback()


class OnboardingRequest(BaseModel):
    full_name: str = "Local Operator"
    email: Optional[str] = None
    password: Optional[str] = None
    use_local_operator: bool = True
    ai_provider: Optional[str] = "ollama"
    active_model: Optional[str] = None
    ollama_base_url: Optional[str] = None
    inference_mode: Optional[str] = "local"
    theme: Optional[str] = "alabaster"


class ProfileUpdateRequest(BaseModel):
    firstName: Optional[str] = None
    lastName: Optional[str] = None
    full_name: Optional[str] = None
    aiPersona: Optional[str] = None
    department: Optional[str] = None
    roleTitle: Optional[str] = None


class UserSettingsUpdateRequest(BaseModel):
    llmProvider: Optional[str] = None
    inferenceMode: Optional[str] = None
    theme: Optional[str] = None
    ollamaBaseUrl: Optional[str] = None
    webhookEndpoint: Optional[str] = None


class WorkspaceCreateRequest(BaseModel):
    name: str


_BOOTSTRAP_LOCK = threading.Lock()


def _real_users_query(db: Session):
    return db.query(User).filter(~User.id.in_(PLACEHOLDER_USER_IDS), User.role != "guest")


def _count_real_users(db: Session) -> int:
    return _real_users_query(db).count()


def _find_owner(db: Session):
    return (
        db.query(User)
        .filter(User.role == "owner", User.is_active == True)
        .order_by(User.created_at.asc())
        .first()
    )


def _recovery_code_path() -> Path:
    from core.paths import get_config_dir

    return Path(get_config_dir()) / "owner-recovery.txt"


@router.get("/auth/desktop/status")
def desktop_auth_status(db: Session = Depends(get_db)):
    """Report desktop onboarding & local identity initialization status (zero secrets)."""
    real_users = _count_real_users(db)
    return {
        "desktop_mode": is_desktop_mode(),
        "user_count": real_users,
        "has_registered_operator": real_users > 0,
        "has_owner": _find_owner(db) is not None,
        "requires_first_run_setup": real_users == 0,
        "onboarding_completed": real_users > 0,
        "db_integrity": check_db_integrity(),
    }


@router.post("/auth/desktop/onboarding")
def complete_desktop_onboarding(
    req: OnboardingRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """First-run setup ONLY: creates the local owner account.

    Once any real account exists this returns 409 and never touches existing
    accounts (previously it could overwrite any user's password without auth).
    """
    if not is_desktop_mode():
        raise HTTPException(status_code=403, detail="First-run setup is only available in the desktop app.")
    clean_name = (req.full_name or "Local Operator").strip()[:120]
    clean_email = (req.email or "").strip().lower()
    if not EMAIL_REGEX.match(clean_email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if not req.password or len(req.password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Choose a password of at least {MIN_PASSWORD_LENGTH} characters.")

    with _BOOTSTRAP_LOCK:
        if _count_real_users(db) > 0:
            raise HTTPException(
                status_code=409,
                detail="Agentix is already set up. Sign in with your email and password.",
            )
        user = User(
            email=clean_email,
            full_name=clean_name,
            hashed_password=get_password_hash(req.password),
            role="owner",
            is_active=True,
            onboarding_completed=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    # Ensure primary workspace exists
    ws = db.query(Workspace).filter(Workspace.owner_id == user.id).first()
    if not ws:
        db.add(Workspace(name="Institutional Workspace", owner_id=user.id))
        db.commit()

    # Apply initial AI runtime configuration safely (no plaintext keys here)
    from core.services.llm_service import save_runtime_ai_config

    save_payload: Dict[str, Any] = {}
    if req.ai_provider:
        save_payload["ai_provider"] = req.ai_provider
    if req.active_model:
        save_payload["active_model"] = req.active_model
    if req.ollama_base_url:
        save_payload["ollama_base_url"] = req.ollama_base_url
    if req.inference_mode:
        save_payload["inference_mode"] = req.inference_mode
    if save_payload:
        try:
            save_runtime_ai_config(save_payload)
        except Exception:
            pass

    # Persist theme settings
    us = db.query(UserSettings).filter(UserSettings.user_id == user.id).first()
    if not us:
        us = UserSettings(
            user_id=user.id,
            llm_provider=(req.ai_provider or "ollama").lower(),
            theme=req.theme or "alabaster",
        )
        db.add(us)
    else:
        us.llm_provider = (req.ai_provider or us.llm_provider or "ollama").lower()
        us.theme = req.theme or us.theme or "alabaster"
    db.commit()

    log_activity(db, user.id, f"Completed desktop onboarding as {clean_name}", category="onboarding")
    add_notification(
        db,
        user.id,
        "Workspace Initialized",
        f"Agentix local workspace ready for {clean_name}. All persistent state lives in {get_data_root()}.",
        severity="success",
    )

    access_token = issue_session_token(db, user, request=request)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "full_name": user.full_name,
            "onboarding_completed": True,
        },
    }



@router.post("/auth/desktop/quick-login")
def desktop_quick_login():
    """Removed: issued an admin token without any credential.

    Kept as an explicit 410 so older frontends show a clear message instead of
    silently signing in."""
    raise HTTPException(
        status_code=410,
        detail="Password-less sign-in has been removed. Sign in with your email and password.",
    )


class RecoveryCompleteRequest(BaseModel):
    code: str
    new_password: str


@router.post("/auth/desktop/recovery/request")
def request_owner_recovery(db: Session = Depends(get_db)):
    """Write a one-time recovery code into the local data directory (0600).

    Possession of that file proves control of the machine's Agentix data
    directory - the same trust level as owning the database file - so it can
    reset the owner password without any default or shipped credential."""
    if not is_desktop_mode():
        raise HTTPException(status_code=403, detail="Owner recovery is only available in the desktop app.")
    owner = _find_owner(db)
    if owner is None:
        raise HTTPException(status_code=404, detail="No owner account exists yet; complete first-run setup.")
    code = secrets.token_urlsafe(18)
    path = _recovery_code_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    expires = int(time.time()) + 15 * 60
    content = (
        "Agentix owner recovery code (valid 15 minutes, single use).\n"
        f"expires={expires}\n{code}\n"
    ).encode("utf-8")
    try:
        path.unlink()
    except OSError:
        pass
    # Created 0600 atomically (never briefly world-readable).
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(content)
    return {"status": "ok", "location": str(path), "expires_in_seconds": 900}


@router.post("/auth/desktop/recovery/complete")
def complete_owner_recovery(req: RecoveryCompleteRequest, db: Session = Depends(get_db)):
    if not is_desktop_mode():
        raise HTTPException(status_code=403, detail="Owner recovery is only available in the desktop app.")
    path = _recovery_code_path()
    invalid = HTTPException(status_code=401, detail="Invalid or expired recovery code.")
    if not path.exists():
        raise invalid
    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    expires = next((int(l.split("=", 1)[1]) for l in lines if l.startswith("expires=")), 0)
    expected = lines[-1] if lines else ""
    if time.time() > expires or not expected or not secrets.compare_digest(expected, (req.code or "").strip()):
        raise invalid
    if len(req.new_password or "") < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters long")
    owner = _find_owner(db)
    if owner is None:
        raise invalid
    owner.hashed_password = get_password_hash(req.new_password)
    owner.is_active = True
    owner.two_factor_enabled = False
    owner.two_factor_secret_encrypted = None
    owner.two_factor_confirmed_at = None
    owner.last_totp_time_step = None
    owner.password_reset_token_hash = None
    owner.password_reset_expires_at = None
    db.commit()
    revoke_user_sessions(db, owner.id)
    try:
        path.unlink()
    except OSError:
        path.write_text("used\n", encoding="utf-8")
    try:
        from core.auth.entitlements import record_audit_event
        record_audit_event(
            db,
            actor_user_id=owner.id,
            action="owner_recovery_completed",
            target_user_id=owner.id,
            detail="Owner password and 2FA reset via local recovery code",
            commit=True,
        )
    except Exception:
        db.rollback()
    log_activity(db, owner.id, "Owner password reset via local recovery code", category="security")
    return {"status": "ok", "email": owner.email}


@router.get("/platform/users/profile")
def get_desktop_profile(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == current_user.id).first() or current_user
    prefs = {}
    if getattr(user, "preferences_json", None):
        try:
            prefs = json.loads(user.preferences_json)
        except Exception:
            prefs = {}

    full_name = (user.full_name or prefs.get("firstName") or user.email.split("@")[0]).strip()
    parts = full_name.split(" ", 1)
    first_name = prefs.get("firstName") or parts[0]
    last_name = prefs.get("lastName") if "lastName" in prefs else (parts[1] if len(parts) > 1 else "")

    return {
        "id": user.id,
        "email": user.email,
        "name": full_name,
        "firstName": first_name,
        "lastName": last_name,
        "role": (user.role or "user").upper(),
        "aiPersona": prefs.get("aiPersona", "executive"),
        "department": prefs.get("department", "Applied Intelligence"),
        "roleTitle": prefs.get("roleTitle", "Principal Operator"),
        "onboardingCompleted": bool(getattr(user, "onboarding_completed", False)),
    }


@router.post("/platform/users/profile")
def update_desktop_profile(
    req: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    prefs = {}
    if user.preferences_json:
        try:
            prefs = json.loads(user.preferences_json)
        except Exception:
            prefs = {}

    if req.firstName is not None:
        prefs["firstName"] = req.firstName.strip()[:64]
    if req.lastName is not None:
        prefs["lastName"] = req.lastName.strip()[:64]
    if req.aiPersona is not None:
        prefs["aiPersona"] = req.aiPersona.strip()[:32]
    if req.department is not None:
        prefs["department"] = req.department.strip()[:64]
    if req.roleTitle is not None:
        prefs["roleTitle"] = req.roleTitle.strip()[:64]

    combined = req.full_name or f"{prefs.get('firstName', '')} {prefs.get('lastName', '')}".strip()
    if combined:
        user.full_name = combined[:120]

    user.preferences_json = json.dumps(prefs)
    db.commit()
    return {"success": True, "profile": get_desktop_profile(current_user=user, db=db)}


@router.get("/platform/users/settings")
def get_desktop_user_settings(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from core.services.llm_service import get_masked_ai_config

    us = db.query(UserSettings).filter(UserSettings.user_id == current_user.id).first()
    extra = {}
    if us and us.extra_json:
        try:
            extra = json.loads(us.extra_json)
        except Exception:
            extra = {}

    key_status = credential_store.get_masked_status()
    ai_cfg = get_masked_ai_config()
    return {
        "llmProvider": (us.llm_provider if us and us.llm_provider else ai_cfg.get("ai_provider")) or "ollama",
        "theme": (us.theme if us else "system") or "system",
        "inferenceMode": extra.get("inferenceMode") or ai_cfg.get("inference_mode") or "local",
        "ollamaBaseUrl": extra.get("ollamaBaseUrl") or ai_cfg.get("ollama_base_url") or "http://127.0.0.1:11434",
        "webhookEndpoint": extra.get("webhookEndpoint", ""),
        "apiKey": key_status.get("openai", {}).get("masked", ""),
        "hasKey": bool(key_status.get("openai", {}).get("configured")),
        "keyStorageBackend": credential_store.storage_backend_name(),
    }


@router.post("/platform/users/settings")
def update_desktop_user_settings(
    req: UserSettingsUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from core.services.llm_service import save_runtime_ai_config

    us = db.query(UserSettings).filter(UserSettings.user_id == current_user.id).first()
    if not us:
        us = UserSettings(user_id=current_user.id)
        db.add(us)

    extra = {}
    if us.extra_json:
        try:
            extra = json.loads(us.extra_json)
        except Exception:
            extra = {}

    runtime_updates: Dict[str, Any] = {}
    if req.llmProvider:
        norm_prov = req.llmProvider.strip().lower()
        us.llm_provider = norm_prov
        runtime_updates["ai_provider"] = norm_prov
    if req.theme:
        us.theme = req.theme.strip()
    if req.inferenceMode:
        norm_mode = req.inferenceMode.strip().lower()
        extra["inferenceMode"] = norm_mode
        runtime_updates["inference_mode"] = norm_mode
    if req.ollamaBaseUrl:
        clean_url = req.ollamaBaseUrl.strip()
        try:
            from core.services.llm_service import _validate_local_endpoint
            _validate_local_endpoint(clean_url)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid Ollama base URL: {exc}")
        extra["ollamaBaseUrl"] = clean_url
        runtime_updates["ollama_base_url"] = clean_url
    if req.webhookEndpoint is not None:
        extra["webhookEndpoint"] = req.webhookEndpoint.strip()

    us.extra_json = json.dumps(extra)
    us.openai_api_key = None  # Explicitly clear legacy column; secrets reside solely in OS Keychain
    db.commit()

    # Only administrators may propagate runtime-wide AI endpoint / mode defaults.
    if runtime_updates and is_admin_role(current_user.role):
        try:
            save_runtime_ai_config(runtime_updates)
        except Exception:
            pass
    return {"success": True}


@router.get("/platform/workspaces")
def list_workspaces(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(Workspace).filter(Workspace.owner_id == current_user.id).all()
    if not rows:
        default_ws = Workspace(name="Institutional Workspace", owner_id=current_user.id)
        db.add(default_ws)
        db.commit()
        db.refresh(default_ws)
        rows = [default_ws]
    return {
        "workspaces": [
            {"id": w.id, "name": w.name, "createdAt": w.created_at.isoformat() if w.created_at else None}
            for w in rows
        ]
    }


@router.post("/platform/workspaces")
def create_workspace(
    req: WorkspaceCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    name = (req.name or "").strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Workspace name is required.")
    ws = Workspace(name=name, owner_id=current_user.id)
    db.add(ws)
    db.commit()
    db.refresh(ws)
    return {"workspace": {"id": ws.id, "name": ws.name}}


@router.get("/platform/desktop/dashboard")
def desktop_dashboard_overview(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Real SQLite-backed overview data for desktop mode (zero fabricated placeholders)."""
    is_admin = is_admin_role(current_user.role)
    ds_q = db.query(Dataset)
    doc_q = db.query(DocumentRecord)
    rep_q = db.query(DocumentReport)
    run_q = db.query(WorkflowRun)
    act_q = db.query(ActivityEntry)

    if not is_admin:
        if current_user.id in PLACEHOLDER_USER_IDS:
            ds_q = ds_q.filter(Dataset.owner_id.in_(PLACEHOLDER_USER_IDS))
            run_q = run_q.filter(WorkflowRun.owner_id.in_(PLACEHOLDER_USER_IDS))
        else:
            ds_q = ds_q.filter(Dataset.owner_id == current_user.id)
            run_q = run_q.filter(WorkflowRun.owner_id == current_user.id)
        doc_q = doc_q.filter(DocumentRecord.owner_id == current_user.id)
        rep_q = rep_q.filter(DocumentReport.owner_id == current_user.id)
        act_q = act_q.filter(ActivityEntry.owner_id == current_user.id)

    datasets = ds_q.order_by(Dataset.created_at.desc()).limit(10).all()
    docs = doc_q.order_by(DocumentRecord.created_at.desc()).limit(10).all()
    reports = rep_q.order_by(DocumentReport.created_at.desc()).limit(10).all()
    latest_run = run_q.order_by(WorkflowRun.created_at.desc()).first()
    acts = act_q.order_by(ActivityEntry.created_at.desc()).limit(15).all()

    def _map_status(st: str) -> str:
        return {"completed": "Completed", "running": "In Progress", "failed": "Failed"}.get(st, "Pending")

    workflow_nodes = []
    workflow_state = "IDLE"
    if latest_run:
        workflow_state = {
            "completed": "COMPLETED",
            "failed": "FAILED",
            "running": "PROCESSING",
            "started": "PROCESSING",
        }.get(latest_run.status, "IDLE")
        stages = (
            db.query(PipelineStage)
            .filter_by(run_id=latest_run.id)
            .order_by(PipelineStage.step_order)
            .all()
        )
        workflow_nodes = [
            {
                "id": s.agent_name,
                "label": s.agent_name,
                "status": _map_status(s.status),
                "duration": s.execution_time,
            }
            for s in stages
        ]

    activity_logs = [
        {
            "id": a.id,
            "action": a.action,
            "category": a.category,
            "createdAt": a.created_at.isoformat() if a.created_at else None,
        }
        for a in acts
    ]
    if not activity_logs and datasets:
        for ds in datasets[:5]:
            activity_logs.append(
                {
                    "id": ds.id,
                    "action": f"Dataset ingested: {ds.name}",
                    "category": "dataset",
                    "createdAt": ds.created_at.isoformat() if ds.created_at else None,
                }
            )

    return {
        "data": {
            "recentDatasets": [
                {
                    "id": d.id,
                    "name": d.name,
                    "rows": d.rows,
                    "columns": d.columns,
                    "createdAt": d.created_at.isoformat() if d.created_at else None,
                }
                for d in datasets
            ],
            "recentDocuments": [
                {
                    "id": d.id,
                    "filename": d.filename,
                    "status": d.status,
                    "page_count": d.page_count,
                    "createdAt": d.created_at.isoformat() if d.created_at else None,
                }
                for d in docs
            ],
            "recentReports": [
                {
                    "id": r.id,
                    "title": r.title,
                    "format": r.format,
                    "report_type": r.report_type,
                    "createdAt": r.created_at.isoformat() if r.created_at else None,
                }
                for r in reports
            ],
            "counts": {
                "datasets": ds_q.count(),
                "documents": doc_q.count(),
                "reports": rep_q.count(),
            },
            "workflow": {"state": workflow_state, "nodes": workflow_nodes},
            "activityLogs": activity_logs,
        }
    }


@router.get("/platform/notifications")
def list_notifications(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    items = (
        db.query(NotificationItem)
        .filter(NotificationItem.owner_id == current_user.id)
        .order_by(NotificationItem.created_at.desc())
        .limit(30)
        .all()
    )
    return {
        "notifications": [
            {
                "id": n.id,
                "title": n.title,
                "message": n.message,
                "severity": n.severity,
                "read": bool(n.read),
                "createdAt": n.created_at.isoformat() if n.created_at else None,
            }
            for n in items
        ],
        "unread_count": sum(1 for n in items if not n.read),
    }


@router.post("/platform/notifications/read-all")
def mark_notifications_read(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.query(NotificationItem).filter(
        NotificationItem.owner_id == current_user.id, NotificationItem.read == False
    ).update({"read": True})
    db.commit()
    return {"success": True}


@router.get("/platform/admin/overview")
def admin_platform_overview(admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    """Real multi-table system overview for Application Console & Admin Dashboard."""
    users = db.query(User).order_by(User.created_at.desc()).all()
    table_counts = {
        "users": db.query(User).count(),
        "datasets": db.query(Dataset).count(),
        "documents": db.query(DocumentRecord).count(),
        "document_jobs": db.query(DocumentJob).count(),
        "workflow_runs": db.query(WorkflowRun).count(),
        "pipeline_stages": db.query(PipelineStage).count(),
        "conversations": db.query(Conversation).count(),
        "chat_messages": db.query(ChatMessage).count(),
    }
    return {
        "status": "success",
        "data": {
            "table_counts": table_counts,
            "users": [
                {
                    "id": u.id,
                    "email": u.email,
                    "full_name": u.full_name,
                    "role": u.role,
                    "is_active": bool(u.is_active),
                    "two_factor_enabled": bool(u.two_factor_enabled),
                    "created_at": u.created_at.isoformat() if u.created_at else None,
                }
                for u in users
            ],
            "storage_bytes": get_directory_size_bytes(),
            "db_integrity": check_db_integrity(),
        },
    }


@router.get("/system/diagnostics")
def system_diagnostics(current_user: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    """Real operational diagnostics for Desktop Application Console & Settings DB views."""
    hardware = HardwareDetector.scan()
    registry = ModelRegistry.get_registry()
    db_file = get_db_path()
    db_size_bytes = db_file.stat().st_size if db_file.exists() else 0

    active_doc_jobs = db.query(DocumentJob).filter(DocumentJob.status.in_(["queued", "running"])).count()
    active_ml_jobs = db.query(WorkflowRun).filter(WorkflowRun.status.in_(["started", "running"])).count()
    recent_events = (
        db.query(ActivityEntry)
        .filter(ActivityEntry.owner_id == current_user.id)
        .order_by(ActivityEntry.created_at.desc())
        .limit(20)
        .all()
    )
    failed_doc_jobs = (
        db.query(DocumentJob)
        .filter(DocumentJob.owner_id == current_user.id, DocumentJob.status == "failed")
        .order_by(DocumentJob.updated_at.desc())
        .limit(5)
        .all()
    )

    ocr_ready = False
    ocr_detail = "Not checked"
    try:
        import importlib.util
        has_paddleocr = importlib.util.find_spec("paddleocr") is not None
        has_paddle = importlib.util.find_spec("paddle") is not None
        ocr_ready = has_paddleocr and has_paddle
        ocr_detail = "PaddleOCR installed & ready" if ocr_ready else "PaddleOCR not installed on this architecture"
    except Exception as exc:
        ocr_detail = f"Probe error: {exc}"

    return {
        "status": "ok",
        "backend": {
            "pid": os.getpid(),
            "uptime_seconds": round(time.time() - START_TIME, 1),
            "version": "1.2.0",
            "desktop_mode": os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true",
            "data_dir": str(get_data_root()),
            "logs_dir": str(get_logs_dir()),
        },
        "database": {
            **check_db_integrity(),
            "file_path": str(db_file),
            "size_bytes": db_size_bytes,
            "pool_mode": "SQLite WAL" if str(engine.url).startswith("sqlite") else "PostgreSQL Pool",
        },
        "security": {
            "keychain_backend": credential_store.storage_backend_name(),
            "configured_cloud_providers": [
                p for p, info in credential_store.get_masked_status().items() if info.get("configured")
            ],
            "inference_mode": registry.get("config", {}).get("inference_mode", "local"),
        },
        "ai": {
            "active_provider": registry.get("active_provider"),
            "active_model": registry.get("active_model"),
            "ollama_online": registry.get("has_local_llm", False),
            "local_models_count": len(registry.get("local_models", [])),
        },
        "ocr": {
            "available": ocr_ready,
            "detail": ocr_detail,
        },
        "queues": {
            "active_ingestion_jobs": active_doc_jobs,
            "active_automl_jobs": active_ml_jobs,
            "storage_used_bytes": get_directory_size_bytes(),
        },
        "hardware": hardware,
        "recent_events": [
            {
                "id": e.id,
                "action": e.action,
                "category": e.category,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in recent_events
        ],
        "recent_errors": [
            {
                "job_id": j.id,
                "stage": j.current_stage,
                "error": j.error_message,
                "updated_at": j.updated_at.isoformat() if j.updated_at else None,
            }
            for j in failed_doc_jobs
        ],
    }
