"""Data-preserving identity migration (idempotent).

Brings any existing Agentix database to the owner/admin/user model without
deleting or recreating accounts:

1. unknown role strings are normalised to ``user`` (row kept);
2. if no active ``owner`` exists, exactly one is promoted:
   the oldest active ``admin``, otherwise the oldest active real user;
3. the development demo admin (``default-user`` / admin@agentix.com, whose
   password is public) is disabled outside development;
4. before the first change a consistent SQLite backup is written.

Safe to run on every startup: when nothing needs changing it does nothing
(and writes no backup).
"""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

KNOWN_ROLES = ("guest", "viewer", "analyst", "data_scientist", "user", "admin", "owner")
PLACEHOLDERS = ("guest_user", "default-user")


def _backup_sqlite(db_file: str, backup_dir: str) -> str:
    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = str(Path(backup_dir) / f"pre-identity-migration-{stamp}.db")
    src = sqlite3.connect(db_file)
    try:
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return dest


def _plan(conn, allow_user_promotion: bool = True) -> dict:
    rows = conn.execute(
        text("SELECT id, email, role, is_active, created_at FROM users")
    ).mappings().all()
    real = [r for r in rows if r["id"] not in PLACEHOLDERS and (r["role"] or "").lower() != "guest"]
    normalise = [r["id"] for r in real if (r["role"] or "").lower() not in KNOWN_ROLES]

    def _active(r):
        return bool(r["is_active"]) if r["is_active"] is not None else True

    def _key(r):
        return (str(r["created_at"] or ""), r["id"])

    has_owner = any((r["role"] or "").lower() == "owner" and _active(r) for r in real)
    owner_id: Optional[str] = None
    if not has_owner:
        admins = sorted([r for r in real if (r["role"] or "").lower() == "admin" and _active(r)], key=_key)
        # A plain user is only promoted on a single-operator desktop install;
        # on a web deployment that would hand ownership to whoever registered first.
        others = sorted([r for r in real if _active(r)], key=_key) if allow_user_promotion else []
        pick = (admins or others or [None])[0]
        owner_id = pick["id"] if pick else None
    demo = next((r for r in rows if r["id"] == "default-user" and _active(r)), None)
    return {"normalise": normalise, "owner_id": owner_id, "demo_active": demo is not None}


def migrate_identity_engine(
    engine: Engine,
    backup_dir: Optional[str] = None,
    disable_demo_admin: bool = True,
    allow_user_promotion: bool = True,
) -> dict:
    report = {"changed": False, "owner_id": None, "normalised": [], "backup_path": None, "demo_admin_disabled": False}
    with engine.connect() as conn:
        try:
            plan = _plan(conn, allow_user_promotion=allow_user_promotion)
        except Exception as exc:  # table missing on a brand-new DB etc.
            logger.info("identity migration skipped: %s", exc)
            return report
    need = bool(plan["normalise"] or plan["owner_id"] or (disable_demo_admin and plan["demo_active"]))
    if not need:
        # report the current owner for visibility
        with engine.connect() as conn:
            row = conn.execute(text("SELECT id FROM users WHERE role='owner' AND is_active=TRUE ORDER BY created_at LIMIT 1")).first()
            report["owner_id"] = row[0] if row else None
        return report

    if engine.url.get_backend_name() == "sqlite" and engine.url.database and backup_dir:
        report["backup_path"] = _backup_sqlite(engine.url.database, backup_dir)

    with engine.begin() as conn:
        for uid in plan["normalise"]:
            conn.execute(text("UPDATE users SET role='user' WHERE id=:i"), {"i": uid})
        if plan["owner_id"]:
            conn.execute(text("UPDATE users SET role='owner' WHERE id=:i"), {"i": plan["owner_id"]})
        if disable_demo_admin and plan["demo_active"]:
            conn.execute(text("UPDATE users SET is_active=FALSE WHERE id='default-user'"))
            report["demo_admin_disabled"] = True
    report.update(changed=True, owner_id=plan["owner_id"], normalised=plan["normalise"])
    logger.warning(
        "Identity migration applied: owner=%s normalised=%d demo_admin_disabled=%s backup=%s",
        plan["owner_id"], len(plan["normalise"]), report["demo_admin_disabled"], report["backup_path"],
    )
    return report


def migrate_identity(db_path: str, backup_dir: Optional[str] = None, disable_demo_admin: bool = True) -> dict:
    """Convenience wrapper for a SQLite file path (used by tests and the recovery CLI)."""
    eng = create_engine(f"sqlite:///{db_path}")
    try:
        return migrate_identity_engine(eng, backup_dir=backup_dir, disable_demo_admin=disable_demo_admin)
    finally:
        eng.dispose()
