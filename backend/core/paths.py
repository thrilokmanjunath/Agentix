"""Centralized OS-aware data and runtime path resolution for Agentix.

All persisted artifacts (SQLite databases, uploaded datasets, document ingestion
files, chat attachments, downloaded OCR/AutoML models, exported reports, logs,
and backups) MUST resolve through this module so PyInstaller one-file binaries
never write state into ephemeral ``sys._MEIPASS`` extraction folders.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional


def _default_os_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Agentix"
    if sys.platform.startswith("win"):
        appdata = os.getenv("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Agentix"
    xdg_data = os.getenv("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg_data) / "Agentix"


def get_data_root() -> Path:
    """Resolve the writable root directory for persisted Agentix state."""
    override = (os.getenv("AGENTIX_DATA_DIR") or "").strip()
    if override:
        root = Path(override).expanduser().resolve()
    elif os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true" or getattr(sys, "frozen", False):
        root = _default_os_data_dir().resolve()
    else:
        # Local repository development backend fallback: backend/data
        root = (Path(__file__).resolve().parent.parent / "data").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _ensure_subdir(*parts: str) -> Path:
    target = get_data_root().joinpath(*parts)
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def get_db_path() -> Path:
    return get_data_root() / "agentix.db"


def get_temp_uploads_dir() -> Path:
    return _ensure_subdir("temp")


def get_datasets_dir() -> Path:
    return _ensure_subdir("datasets")


def get_documents_dir() -> Path:
    return _ensure_subdir("documents")


def get_attachments_dir() -> Path:
    return _ensure_subdir("attachments")


def get_models_dir() -> Path:
    return _ensure_subdir("models")


def get_paddleocr_models_dir() -> Path:
    return _ensure_subdir("models", "paddleocr")


def get_automl_models_dir() -> Path:
    return _ensure_subdir("models", "automl")


def get_reports_dir() -> Path:
    return _ensure_subdir("reports")


def get_backups_dir() -> Path:
    return _ensure_subdir("backups")


def get_logs_dir() -> Path:
    return _ensure_subdir("logs")


def get_config_dir() -> Path:
    return _ensure_subdir("config")


def get_runtime_config_path() -> Path:
    return get_config_dir() / "ai_runtime_config.json"


def configure_runtime_env() -> None:
    """Point OCR and model cache libraries cleanly into OS persistent storage."""
    ocr_dir = str(get_paddleocr_models_dir())
    os.environ.setdefault("PADDLE_PDX_CACHE_HOME", ocr_dir)
    os.environ.setdefault("PADDLEX_HOME", ocr_dir)
    os.environ.setdefault("HF_HOME", str(get_models_dir() / "hf_cache"))
    os.environ.setdefault("MODELSCOPE_CACHE", str(get_models_dir() / "modelscope"))
    # Prevent slow remote hoster checks on every desktop launch
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")


def is_safe_subpath(root: Path, candidate: Path) -> bool:
    """Return True strictly if candidate resolves inside root."""
    try:
        resolved_root = root.resolve()
        resolved_candidate = candidate.resolve()
        return resolved_candidate == resolved_root or resolved_root in resolved_candidate.parents
    except Exception:
        return False


def get_directory_size_bytes(path: Optional[Path] = None) -> int:
    target = path or get_data_root()
    total = 0
    if not target.exists():
        return 0
    for item in target.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total
