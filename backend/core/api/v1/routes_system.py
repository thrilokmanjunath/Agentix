from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text
from core.repositories.database import get_db, engine
from core.auth import get_current_admin
from core.system.backup import (
    check_integrity,
    create_backup,
    list_backups,
    resolve_backup_path,
    restore_backup,
)
import psutil
import time
import os
from typing import Optional

router = APIRouter()
admin_system_router = APIRouter()
START_TIME = time.time()


class BackupRequest(BaseModel):
    label: Optional[str] = None
    download: bool = False

@router.get("/health")
def health_check():
    """General API health check"""
    return {"status": "ok", "message": "Agentix API is healthy"}

@router.get("/liveness")
def liveness_check():
    """Kubernetes liveness probe"""
    return {"status": "alive"}

@router.get("/readiness")
def readiness_check(db: Session = Depends(get_db)):
    """Kubernetes readiness probe checking database & redis"""
    db_status = "ok"
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"

    redis_url = os.getenv("REDIS_URL", "").strip()
    if not redis_url:
        redis_status = "not_configured"
        status = "ready" if db_status == "ok" else "not_ready"
    else:
        redis_status = "ok"
        try:
            import redis
            r = redis.from_url(redis_url, socket_timeout=1)
            r.ping()
        except Exception:
            redis_status = "error"
        status = "ready" if db_status == "ok" and redis_status == "ok" else "not_ready"
    return {
        "status": status,
        "database": db_status,
        "redis": redis_status
    }

@admin_system_router.get("/system")
@router.get("/system")
def system_info(admin = Depends(get_current_admin)):
    """Detailed system performance metrics (admin protected)"""
    uptime = time.time() - START_TIME
    cpu_percent = psutil.cpu_percent(interval=0.1)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage('/')
    
    return {
        "uptime_seconds": uptime,
        "cpu_usage_percent": cpu_percent,
        "memory_usage_percent": memory.percent,
        "memory_available_mb": memory.available / (1024 * 1024),
        "disk_usage_percent": disk.percent,
        "status": "healthy" if cpu_percent < 90 and memory.percent < 90 else "degraded"
    }


@router.get("/integrity")
def integrity_check_endpoint(admin = Depends(get_current_admin)):
    """Verify SQLite/DB integrity and persistent AppData workspace directories."""
    return check_integrity()


@router.get("/backups")
def list_backups_endpoint(admin = Depends(get_current_admin)):
    """List verified local backup ZIP archives stored in the AppData backups directory."""
    return {"status": "success", "backups": list_backups()}


@router.get("/backups/{filename}")
def download_backup_endpoint(filename: str, admin = Depends(get_current_admin)):
    """Safely download a local backup archive by filename."""
    try:
        target = resolve_backup_path(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Backup archive not found.")
    return FileResponse(
        path=str(target),
        media_type="application/zip",
        filename=target.name,
    )


@router.post("/backup")
def create_backup_endpoint(
    download: bool = Query(default=False),
    label: Optional[str] = Query(default=None),
    req: Optional[BackupRequest] = None,
    admin = Depends(get_current_admin),
):
    """
    Create an atomic SQLite WAL-checkpointed + AppData ZIP backup.
    Strictly excludes OS Keychain / Credential Manager secrets.
    """
    eff_label = (req.label if req and req.label else None) or label
    eff_download = bool((req.download if req else False) or download)
    info = create_backup(label=eff_label)
    if eff_download:
        return FileResponse(
            path=info["path"],
            media_type="application/zip",
            filename=info["filename"],
            headers={"X-Agentix-Backup-SHA256": info["sha256"]},
        )
    return {"status": "success", "backup": info}


@router.post("/restore")
async def restore_backup_endpoint(
    file: Optional[UploadFile] = File(default=None),
    filename: Optional[str] = Form(default=None),
    admin = Depends(get_current_admin),
):
    """
    Validate (Zip Slip, symlink, and SQLite PRAGMA integrity_check) and restore
    an Agentix backup archive into the persistent AppData workspace.
    """
    try:
        if file is not None:
            raw = await file.read()
            if not raw:
                raise HTTPException(status_code=400, detail="Uploaded backup archive is empty.")
            result = restore_backup(archive_bytes=raw)
            return result
        if filename:
            result = restore_backup(filename=filename)
            return result
        raise HTTPException(status_code=400, detail="Upload a .zip backup archive or specify a saved filename.")
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
