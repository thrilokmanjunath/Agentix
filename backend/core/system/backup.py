"""Atomic backup, integrity checking, and safe Zip-Slip-proof restore for Agentix."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from core.paths import (
    get_attachments_dir,
    get_automl_models_dir,
    get_backups_dir,
    get_data_root,
    get_datasets_dir,
    get_db_path,
    get_documents_dir,
    get_runtime_config_path,
    is_safe_subpath,
)
from core.repositories.database import engine, init_db

_SENSITIVE_CONFIG_KEYS = {
    "openai_api_key",
    "gemini_api_key",
    "anthropic_api_key",
    "openrouter_api_key",
    "openai_compatible_api_key",
    "api_key",
    "secret",
    "secret_key",
    "password",
    "token",
}

_SAFE_BACKUP_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,120}\.zip$")
_MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB bomb protection
_MAX_ARCHIVE_ENTRIES = 50_000


def _active_sqlite_path(db_override: Optional[Path] = None) -> Optional[Path]:
    """Resolve the active SQLite database file used by SQLAlchemy or test override."""
    if db_override is not None:
        return Path(db_override).resolve()

    if engine.dialect.name == "sqlite":
        db_url_path = engine.url.database
        if db_url_path and db_url_path != ":memory:":
            candidate = Path(db_url_path)
            if not candidate.is_absolute():
                candidate = (Path.cwd() / candidate).resolve()
            data_db = get_db_path().resolve()
            # If AGENTIX_DATA_DIR is set (desktop / tests) and that DB exists, use it;
            # otherwise fall back to SQLAlchemy's bound SQLite file.
            if os.getenv("AGENTIX_DATA_DIR") and data_db.exists():
                return data_db
            return candidate if candidate.exists() else data_db
    data_db = get_db_path().resolve()
    return data_db if data_db.exists() else None


def _wal_checkpoint_sqlite(db_path: Optional[Path] = None) -> None:
    """Flush SQLite WAL frames into the main database file before snapshot/check."""
    try:
        if engine.dialect.name == "sqlite":
            with engine.connect() as conn:
                conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
                conn.commit()
    except Exception:
        pass

    if db_path and db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path), timeout=10)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
        except Exception:
            pass


def _strip_sensitive_config(raw: Any) -> Any:
    """Recursively strip any credential/secret keys from exported runtime JSON."""
    if isinstance(raw, dict):
        return {
            k: _strip_sensitive_config(v)
            for k, v in raw.items()
            if str(k).strip().lower() not in _SENSITIVE_CONFIG_KEYS
            and not str(k).strip().lower().endswith("_api_key")
        }
    if isinstance(raw, list):
        return [_strip_sensitive_config(item) for item in raw]
    return raw


def _count_files(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for p in path.rglob("*") if p.is_file())


def check_integrity(db_override: Optional[Path] = None) -> Dict[str, Any]:
    """Run SQLite PRAGMA integrity_check (or SELECT 1 on Postgres) plus directory checks."""
    db_path = _active_sqlite_path(db_override)
    _wal_checkpoint_sqlite(db_path)

    integrity_result = "unknown"
    ok = False
    db_size = 0

    try:
        if db_override is not None and db_override.exists():
            conn = sqlite3.connect(str(db_override), timeout=10)
            try:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                integrity_result = str(row[0]) if row else "unknown"
                ok = integrity_result.lower() == "ok"
                db_size = db_override.stat().st_size
            finally:
                conn.close()
        elif engine.dialect.name == "sqlite":
            with engine.connect() as conn:
                row = conn.execute(text("PRAGMA integrity_check")).fetchone()
                integrity_result = str(row[0]) if row else "unknown"
                ok = integrity_result.lower() == "ok"
            if db_path and db_path.exists():
                db_size = db_path.stat().st_size
        else:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            integrity_result = "ok"
            ok = True
    except Exception as exc:
        integrity_result = f"error: {exc}"
        ok = False

    return {
        "ok": ok,
        "integrity": integrity_result,
        "database_dialect": engine.dialect.name,
        "db_path": str(db_path) if db_path else None,
        "db_size_bytes": db_size,
        "data_root": str(get_data_root()),
        "counts": {
            "documents": _count_files(get_documents_dir()),
            "datasets": _count_files(get_datasets_dir()),
            "automl_models": _count_files(get_automl_models_dir()),
            "attachments": _count_files(get_attachments_dir()),
            "backups": _count_files(get_backups_dir()),
        },
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def _sanitized_label(label: Optional[str]) -> str:
    if not label:
        return ""
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", label.strip()).strip("-.")
    return f"-{clean[:40]}" if clean else ""


def resolve_backup_path(filename: str) -> Path:
    """Resolve a backup archive filename strictly inside get_backups_dir()."""
    if not filename or not _SAFE_BACKUP_FILENAME.match(filename):
        raise ValueError("Invalid backup filename.")
    backups_dir = get_backups_dir().resolve()
    candidate = (backups_dir / filename).resolve()
    if not is_safe_subpath(backups_dir, candidate) or candidate.parent != backups_dir:
        raise ValueError("Unsafe backup path rejected.")
    return candidate


def list_backups() -> List[Dict[str, Any]]:
    backups_dir = get_backups_dir()
    items: List[Dict[str, Any]] = []
    for p in sorted(backups_dir.glob("*.zip"), key=lambda f: f.stat().st_mtime, reverse=True):
        if p.is_file() and _SAFE_BACKUP_FILENAME.match(p.name):
            st = p.stat()
            items.append({
                "filename": p.name,
                "size_bytes": st.st_size,
                "created_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            })
    return items


def create_backup(label: Optional[str] = None, db_override: Optional[Path] = None) -> Dict[str, Any]:
    """
    Create a transactionally consistent backup ZIP inside get_backups_dir().
    Strictly excludes OS Keychain / Credential Manager secrets and existing backups.
    """
    backups_dir = get_backups_dir()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_name = f"agentix-backup-{stamp}{_sanitized_label(label)}.zip"
    out_path = resolve_backup_path(out_name)

    db_path = _active_sqlite_path(db_override)
    _wal_checkpoint_sqlite(db_path)

    file_hashes: Dict[str, str] = {}
    archived_entries: List[str] = []

    def _write_bytes_to_zip(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
        zf.writestr(arcname, data, compress_type=zipfile.ZIP_DEFLATED)
        file_hashes[arcname] = hashlib.sha256(data).hexdigest()
        archived_entries.append(arcname)

    tmp_fd, tmp_zip_name = tempfile.mkstemp(prefix=".backup-", suffix=".zip", dir=str(backups_dir))
    os.close(tmp_fd)
    tmp_zip = Path(tmp_zip_name)

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 1. Hot-backup SQLite database into a clean single-file snapshot
            if db_path and db_path.exists():
                snap_fd, snap_name = tempfile.mkstemp(prefix=".snap-", suffix=".db", dir=str(backups_dir))
                os.close(snap_fd)
                snap_path = Path(snap_name)
                try:
                    src_conn = sqlite3.connect(str(db_path), timeout=15)
                    dst_conn = sqlite3.connect(str(snap_path), timeout=15)
                    try:
                        src_conn.backup(dst_conn)
                    finally:
                        dst_conn.close()
                        src_conn.close()
                    db_bytes = snap_path.read_bytes()
                    _write_bytes_to_zip(zf, "agentix.db", db_bytes)
                finally:
                    snap_path.unlink(missing_ok=True)

            # 2. Sanitized AI runtime config (keys stripped unconditionally)
            cfg_path = get_runtime_config_path()
            if cfg_path.exists() and cfg_path.is_file():
                try:
                    cfg_obj = json.loads(cfg_path.read_text(encoding="utf-8"))
                    clean_cfg = _strip_sensitive_config(cfg_obj)
                    _write_bytes_to_zip(
                        zf,
                        "config/ai_runtime_config.json",
                        json.dumps(clean_cfg, indent=2).encode("utf-8"),
                    )
                except Exception:
                    pass

            # 3. Persistent user assets (skip symlinks and unsafe paths)
            asset_dirs = [
                ("documents", get_documents_dir()),
                ("datasets", get_datasets_dir()),
                ("models/automl", get_automl_models_dir()),
                ("attachments", get_attachments_dir()),
            ]
            for prefix, root_dir in asset_dirs:
                if not root_dir.exists():
                    continue
                resolved_root = root_dir.resolve()
                for item in resolved_root.rglob("*"):
                    if item.is_symlink() or not item.is_file():
                        continue
                    resolved_item = item.resolve()
                    if not is_safe_subpath(resolved_root, resolved_item):
                        continue
                    rel = resolved_item.relative_to(resolved_root).as_posix()
                    arcname = f"{prefix}/{rel}"
                    _write_bytes_to_zip(zf, arcname, resolved_item.read_bytes())

            manifest = {
                "format_version": "1.0",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "excludes_secrets": True,
                "entries": archived_entries,
                "sha256": file_hashes,
            }
            zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

        os.replace(tmp_zip, out_path)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise

    zip_sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
    return {
        "filename": out_path.name,
        "path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "sha256": zip_sha,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "entries_count": len(archived_entries),
        "excludes_secrets": True,
    }


def _validate_zip_member_name(name: str) -> str:
    if not name or "\x00" in name:
        raise ValueError(f"Invalid archive entry name: {name!r}")
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Absolute archive entry rejected (Zip Slip protection): {name!r}")
    parts = [p for p in normalized.split("/") if p]
    if any(part in (".", "..") for part in parts):
        raise ValueError(f"Path traversal entry rejected (Zip Slip protection): {name!r}")
    return "/".join(parts)


def _safe_extract_zip(zip_path: Path, staging_dir: Path) -> List[str]:
    """Validate and extract an Agentix backup archive into an isolated staging directory."""
    staging_resolved = staging_dir.resolve()
    extracted: List[str] = []
    total_bytes = 0

    try:
        zf_ctx = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid ZIP backup archive.") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ARCHIVE_ENTRIES:
            raise ValueError("Backup archive exceeds maximum entry limit.")

        for info in infos:
            if info.is_dir():
                continue
            # Reject POSIX symlinks stored in ZIP external_attr
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError(f"Symlink archive entry rejected: {info.filename!r}")

            clean_rel = _validate_zip_member_name(info.filename)
            total_bytes += max(0, info.file_size)
            if total_bytes > _MAX_UNCOMPRESSED_BYTES:
                raise ValueError("Backup archive exceeds maximum allowed uncompressed size.")

            dest = (staging_resolved / clean_rel).resolve()
            if not is_safe_subpath(staging_resolved, dest):
                raise ValueError(f"Unsafe archive destination rejected (Zip Slip): {info.filename!r}")

            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(clean_rel)

    if "agentix.db" not in extracted and "manifest.json" not in extracted:
        raise ValueError("Unrecognized backup archive: missing Agentix manifest.json or agentix.db.")
    return extracted


def _verify_sqlite_integrity(candidate_db: Path) -> None:
    if not candidate_db.exists() or candidate_db.stat().st_size < 100:
        raise ValueError("Corrupted SQLite database in backup archive.")
    header = candidate_db.read_bytes()[:16]
    if header != b"SQLite format 3\x00":
        raise ValueError("Backup database file does not have a valid SQLite header.")
    conn = sqlite3.connect(str(candidate_db), timeout=10)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if not row or str(row[0]).lower() != "ok":
            raise ValueError(f"SQLite integrity_check failed: {row[0] if row else 'empty'}")
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Corrupted SQLite database in backup archive: {exc}") from exc
    finally:
        conn.close()


def _sync_directory_contents(src_dir: Path, dst_dir: Path) -> int:
    if not src_dir.exists():
        return 0
    dst_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in src_dir.rglob("*"):
        if item.is_symlink() or not item.is_file():
            continue
        rel = item.relative_to(src_dir)
        target = (dst_dir.resolve() / rel).resolve()
        if not is_safe_subpath(dst_dir.resolve(), target):
            raise ValueError("Unsafe destination path during restore.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        count += 1
    return count


def restore_backup(
    archive_bytes: Optional[bytes] = None,
    filename: Optional[str] = None,
    db_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Validate and restore an Agentix backup archive.
    Stages + validates SQLite integrity BEFORE touching live database or asset files.
    """
    backups_dir = get_backups_dir()
    stage_root = backups_dir / f".restore-stage-{uuid.uuid4().hex}"
    stage_root.mkdir(parents=True, exist_ok=True)
    tmp_uploaded: Optional[Path] = None

    try:
        if archive_bytes is not None:
            tmp_uploaded = stage_root / "uploaded.zip"
            tmp_uploaded.write_bytes(archive_bytes)
            zip_path = tmp_uploaded
        elif filename:
            zip_path = resolve_backup_path(filename)
            if not zip_path.exists():
                raise FileNotFoundError(f"Backup archive '{filename}' not found.")
        else:
            raise ValueError("Provide a backup archive upload or filename.")

        extracted = _safe_extract_zip(zip_path, stage_root / "unpacked")
        unpacked = stage_root / "unpacked"

        staged_db = unpacked / "agentix.db"
        if staged_db.exists():
            _verify_sqlite_integrity(staged_db)

            target_db = _active_sqlite_path(db_override) or get_db_path().resolve()
            target_db.parent.mkdir(parents=True, exist_ok=True)
            engine.dispose()
            # Clean any leftover WAL/SHM sidecars before replacing DB cleanly
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{target_db}{suffix}")
                if sidecar.exists():
                    sidecar.unlink()
            tmp_db = target_db.with_suffix(".db.restoring")
            shutil.copy2(staged_db, tmp_db)
            os.replace(tmp_db, target_db)
            init_db()

        restored_counts = {
            "documents": _sync_directory_contents(unpacked / "documents", get_documents_dir()),
            "datasets": _sync_directory_contents(unpacked / "datasets", get_datasets_dir()),
            "automl_models": _sync_directory_contents(unpacked / "models" / "automl", get_automl_models_dir()),
            "attachments": _sync_directory_contents(unpacked / "attachments", get_attachments_dir()),
        }

        staged_cfg = unpacked / "config" / "ai_runtime_config.json"
        if staged_cfg.exists() and staged_cfg.is_file():
            try:
                cfg_obj = json.loads(staged_cfg.read_text(encoding="utf-8"))
                clean_cfg = _strip_sensitive_config(cfg_obj)
                cfg_target = get_runtime_config_path()
                cfg_target.parent.mkdir(parents=True, exist_ok=True)
                cfg_target.write_text(json.dumps(clean_cfg, indent=2), encoding="utf-8")
            except Exception:
                pass

        return {
            "status": "restored",
            "db_integrity": "ok" if staged_db.exists() else "skipped",
            "entries_count": len(extracted),
            "restored_counts": restored_counts,
            "restored_at": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)
