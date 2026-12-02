"""Desktop-first local identity, onboarding, settings, workspaces, diagnostics & telemetry routes."""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from core.auth import create_access_token, get_current_admin, get_current_user, get_password_hash
from core.api.v1.routes_auth import EMAIL_REGEX, record_user_session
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


@router.get("/auth/desktop/status")
def desktop_auth_status(db: Session = Depends(get_db)):
    """Report desktop onboarding & local identity initialization status (zero secrets)."""
    total_users = (
        db.query(User)
        .filter(~User.id.in_(["guest_user"]))
        .count()
    )
    real_non_default = (
        db.query(User)
        .filter(~User.id.in_(["guest_user", "default-user"]))
        .count()
    )
    onboarded_user = (
        db.query(User)
        .filter(User.onboarding_completed == True)
        .first()
    )
    return {
        "desktop_mode": os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true",
        "user_count": total_users,
        "has_registered_operator": real_non_default > 0,
        "onboarding_completed": bool(onboarded_user is not None),
        "db_integrity": check_db_integrity(),
    }


@router.post("/auth/desktop/onboarding")
def complete_desktop_onboarding(
    req: OnboardingRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Initialize first-launch local operator identity, workspace, AI defaults, and signed JWT."""
    clean_name = (req.full_name or "Local Operator").strip()[:120]
    clean_email = (req.email or "operator@agentix.local").strip().lower()
    if not EMAIL_REGEX.match(clean_email):
        raise HTTPException(status_code=400, detail="Please enter a valid email identifier.")

    existing = db.query(User).filter(User.email == clean_email).first()
    if existing:
        user = existing
        user.full_name = clean_name or user.full_name
        user.onboarding_completed = True
        if req.password and len(req.password) >= 8:
            user.hashed_password = get_password_hash(req.password)
    else:
        raw_pw = req.password.strip() if req.password and len(req.password.strip()) >= 8 else secrets.token_urlsafe(24)
        # First desktop owner receives admin capability for local diagnostics & console management
        user = User(
            email=clean_email,
            full_name=clean_name,
            hashed_password=get_password_hash(raw_pw),
            role="admin" if req.use_local_operator else "user",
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

    record_user_session(db, user.id, request=request)
    log_activity(db, user.id, f"Completed desktop onboarding as {clean_name}", category="onboarding")
    add_notification(
        db,
        user.id,
        "Workspace Initialized",
        f"Agentix local workspace ready for {clean_name}. All persistent state lives in {get_data_root()}.",
        severity="success",
    )

    access_token = create_access_token(data={"sub": user.id, "email": user.email, "role": user.role})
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
def desktop_quick_login(request: Request, db: Session = Depends(get_db)):
    """Seamless local-operator sign-in strictly for native desktop mode protected by X-Agentix-Token."""
    if os.getenv("AGENTIX_DESKTOP_MODE", "").lower() != "true":
        raise HTTPException(status_code=403, detail="Desktop quick login is disabled outside desktop runtime.")

    user = (
        db.query(User)
        .filter(~User.id.in_(["guest_user", "default-user"]), User.is_active == True)
        .order_by((User.role == "admin").desc(), User.created_at.asc())
        .first()
    )
    if not user:
        user = User(
            email="operator@agentix.local",
            full_name="Local Operator",
            hashed_password=get_password_hash(secrets.token_urlsafe(24)),
            role="admin",
            is_active=True,
            onboarding_completed=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    elif not user.onboarding_completed or not db.query(User).filter(User.role == "admin", User.is_active == True).first():
        user.onboarding_completed = True
        if not db.query(User).filter(User.role == "admin", User.is_active == True).first():
            user.role = "admin"
        db.commit()
        db.refresh(user)

    ws = db.query(Workspace).filter(Workspace.owner_id == user.id).first()
    if not ws:
        db.add(Workspace(name="Institutional Workspace", owner_id=user.id))
        db.commit()

    record_user_session(db, user.id, request=request)
    access_token = create_access_token(data={"sub": user.id, "email": user.email, "role": user.role})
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
        extra["ollamaBaseUrl"] = clean_url
        runtime_updates["ollama_base_url"] = clean_url
    if req.webhookEndpoint is not None:
        extra["webhookEndpoint"] = req.webhookEndpoint.strip()

    us.extra_json = json.dumps(extra)
    us.openai_api_key = None  # Explicitly clear legacy column; secrets reside solely in OS Keychain
    db.commit()

    if runtime_updates:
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
    is_admin = (current_user.role or "").lower() == "admin"
    ds_q = db.query(Dataset)
    doc_q = db.query(DocumentRecord)
    rep_q = db.query(DocumentReport)
    run_q = db.query(WorkflowRun)
    act_q = db.query(ActivityEntry)

    if not is_admin:
        ds_q = ds_q.filter(Dataset.owner_id.in_([current_user.id, "guest_user", "default-user"]))
        doc_q = doc_q.filter(DocumentRecord.owner_id == current_user.id)
        rep_q = rep_q.filter(DocumentReport.owner_id == current_user.id)
        run_q = run_q.filter(WorkflowRun.owner_id.in_([current_user.id, "guest_user", "default-user"]))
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
def system_diagnostics(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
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
            "version": "1.0.0",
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
