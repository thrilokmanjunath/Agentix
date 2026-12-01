"""Secure image & attachment ingestion, magic-byte validation, and storage helper."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image
from sqlalchemy.orm import Session

from core.models.models import ChatAttachment
from core.paths import get_attachments_dir, is_safe_subpath

MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB per image attachment

ALLOWED_IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def sanitize_filename(name: str) -> str:
    base = Path(name or "attachment").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return cleaned[:120] or "attachment"


def detect_verified_image_mime(raw: bytes, filename: str) -> str:
    """Validate both filename extension and actual file header magic bytes."""
    if not raw or len(raw) < 12:
        raise ValueError("Empty or malformed image payload.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image exceeds maximum allowed size ({MAX_IMAGE_BYTES // (1024 * 1024)} MB).")

    ext = Path(filename or "").suffix.lower()
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        detected = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        detected = "image/jpeg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        detected = "image/webp"
    else:
        raise ValueError("Unsupported or corrupted image signature. Only valid PNG, JPEG, and WebP images are permitted.")

    if ext and ext in ALLOWED_IMAGE_MIMES and ALLOWED_IMAGE_MIMES[ext] != detected:
        raise ValueError(f"File extension '{ext}' does not match detected image type '{detected}'.")
    return detected


def save_image_attachment(
    db: Session,
    owner_id: str,
    filename: str,
    raw: bytes,
    conversation_id: Optional[str] = None,
) -> ChatAttachment:
    """Validate and save an uploaded image into AppData/attachments safely."""
    mime_type = detect_verified_image_mime(raw, filename)
    clean_name = sanitize_filename(filename)

    width, height = 0, 0
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.verify()
        with Image.open(io.BytesIO(raw)) as im2:
            width, height = im2.size
    except Exception as exc:
        raise ValueError(f"Corrupted image binary: {exc}")

    att_id = str(uuid.uuid4())
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}[mime_type]
    root = get_attachments_dir()
    dest = (root / f"{att_id}{ext}").resolve()
    if not is_safe_subpath(root, dest):
        raise ValueError("Resolved attachment path escapes secure storage boundary.")

    dest.write_bytes(raw)
    sha256 = hashlib.sha256(raw).hexdigest()

    record = ChatAttachment(
        id=att_id,
        owner_id=owner_id,
        conversation_id=conversation_id,
        filename=clean_name,
        mime_type=mime_type,
        kind="image",
        size_bytes=len(raw),
        sha256=sha256,
        storage_path=str(dest),
        metadata_json=json.dumps({"width": width, "height": height}),
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def resolve_attachment_path(att: ChatAttachment) -> Path:
    root = get_attachments_dir()
    p = Path(att.storage_path).resolve()
    if not is_safe_subpath(root, p):
        raise ValueError("Attachment storage path violates sandbox boundary.")
    return p


def load_attachment_payload(att: ChatAttachment, max_dim: int = 1600) -> Dict[str, Any]:
    """Read and optionally downscale image safely into base64 payload for vision LLMs."""
    path = resolve_attachment_path(att)
    raw = path.read_bytes()
    out_mime = att.mime_type

    try:
        with Image.open(io.BytesIO(raw)) as img:
            if max(img.size) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                fmt = "PNG" if out_mime == "image/png" else "JPEG"
                if fmt == "JPEG" and img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")
                img.save(buf, format=fmt)
                raw = buf.getvalue()
                out_mime = "image/png" if fmt == "PNG" else "image/jpeg"
    except Exception:
        pass

    return {
        "id": att.id,
        "filename": att.filename,
        "mime_type": out_mime,
        "size_bytes": att.size_bytes,
        "base64": base64.b64encode(raw).decode("ascii"),
    }


def serialize_attachment(att: ChatAttachment) -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    if att.metadata_json:
        try:
            meta = json.loads(att.metadata_json)
        except Exception:
            meta = {}
    return {
        "id": att.id,
        "filename": att.filename,
        "mime_type": att.mime_type,
        "kind": att.kind,
        "size_bytes": att.size_bytes,
        "width": meta.get("width"),
        "height": meta.get("height"),
        "has_ocr_text": bool(att.ocr_text),
        "created_at": att.created_at.isoformat() if att.created_at else None,
        "url": f"/api/v1/platform/attachments/{att.id}/raw",
    }
