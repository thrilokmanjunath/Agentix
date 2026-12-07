import json
import os
import aiofiles
import uuid
import logging
import csv
from typing import Optional
from pydantic import BaseModel
from fastapi import APIRouter, File, UploadFile, HTTPException, Form, BackgroundTasks, Depends
from core.context import current_user_id
from core.auth import get_current_user, is_admin_role, require_permission, PLACEHOLDER_USER_IDS
from core.auth.rbac import Permission
from core.models.models import User
from core.paths import get_temp_uploads_dir, is_safe_subpath
from pathlib import Path
from core.orchestrator import PipelineOrchestrator, ExecutionDispatcher
from core.engines.format_detector import (
    FormatDetector,
    DatasetIngestionError,
    SecurityValidationError,
    LegacyExcelFormatError,
    InvalidJSONStructureError,
    CorruptWorkbookError,
    EmptyDatasetError
)

logger = logging.getLogger("agentix_v2")
router = APIRouter()

TEMP_UPLOAD_DIR = str(get_temp_uploads_dir())
os.makedirs(TEMP_UPLOAD_DIR, exist_ok=True)

ALLOWED_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".parquet"}
def _max_upload_bytes() -> int:
    """Configurable ceiling (AGENTIX_MAX_UPLOAD_GB, default 10 GB). The real
    limit is free disk space - checked per upload - because ingestion now
    streams (bounded memory) instead of loading files into RAM."""
    try:
        gb = float(os.getenv("AGENTIX_MAX_UPLOAD_GB", "10"))
    except ValueError:
        gb = 10.0
    return int(gb * 1024 ** 3)


MAX_FILE_SIZE_BYTES = _max_upload_bytes()
MAX_FILE_SIZE_MB = MAX_FILE_SIZE_BYTES // (1024 * 1024)
MAX_CHUNK_BYTES = 16 * 1024 * 1024
DISK_HEADROOM_FACTOR = 2.5  # raw file + Parquet + working sample + temp
MAX_COLUMNS = 500
UPLOAD_SESSION_TTL_S = 24 * 3600

class UploadInitReq(BaseModel):
    file_name: str
    total_chunks: int
    total_size: int
    chunk_size: Optional[int] = None   # v2: enables offset writes, resume and verification
    sha256: Optional[str] = None       # v2: optional whole-file checksum

class UploadCompleteReq(BaseModel):
    upload_id: str
    file_name: str

def sanitize_filename(filename: str) -> str:
    import re
    # Keep alphanumeric, dot, underscore, dash
    filename = os.path.basename(filename)
    return re.sub(r'[^a-zA-Z0-9.\-_]', '_', filename)

def validate_csv_content(file_path: str):
    # 1. Check Magic Numbers (Reject ELF, MZ, etc)
    with open(file_path, 'rb') as f:
        header_bytes = f.read(4)
        if header_bytes.startswith(b'MZ') or header_bytes.startswith(b'\x7fELF') or header_bytes.startswith(b'%PDF'):
            raise ValueError("Binary or executable files are not allowed.")

    # 2. Check Empty File
    if os.path.getsize(file_path) == 0:
        raise ValueError("File is empty.")

    # 3. Delimiter detection & multi-encoding (UTF-8 / UTF-8-SIG / Latin-1) header check
    decoded_handle = None
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with open(file_path, 'r', encoding=enc) as test_f:
                sample = test_f.read(8192)
            decoded_handle = enc
            break
        except UnicodeDecodeError:
            continue
    if decoded_handle is None:
        raise ValueError("File encoding is not supported (unable to decode as UTF-8 or Latin-1).")

    try:
        with open(file_path, 'r', encoding=decoded_handle) as f:
            first_line = f.readline()
            if not first_line:
                raise ValueError("File is empty.")

            second_line = f.readline()
            try:
                dialect = csv.Sniffer().sniff(first_line + second_line)
            except csv.Error:
                dialect = csv.excel
            f.seek(0)

            # Header validation
            reader = csv.reader(f, dialect)
            headers = next(reader, None)
            if not headers:
                raise ValueError("No headers found in CSV.")

            if len(headers) > MAX_COLUMNS:
                raise ValueError(f"Exceeded maximum allowed columns ({MAX_COLUMNS}).")

            # Duplicate header detection
            if len(set(headers)) != len(headers):
                raise ValueError("Duplicate headers detected. All column names must be unique.")
    except csv.Error:
        raise ValueError("Malformed CSV format detected.")
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(str(e))

def _session_dir(upload_id: str) -> str:
    """Resolve an upload session directory. Upload ids are server-issued UUIDs;
    anything else is rejected, and the result must be a strict child of the
    upload root (never the root itself)."""
    try:
        canonical = str(uuid.UUID(str(upload_id)))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid upload ID.")
    if canonical != str(upload_id).lower():
        raise HTTPException(status_code=400, detail="Invalid upload ID.")
    root = Path(TEMP_UPLOAD_DIR).resolve()
    d = (root / canonical).resolve()
    if d.parent != root or not d.is_dir():
        raise HTTPException(status_code=404, detail="Upload session not found.")
    return str(d)


def _load_session(session_dir: str) -> Optional[dict]:
    p = os.path.join(session_dir, "session.json")
    if not os.path.exists(p):
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_session(session_dir: str, meta: dict) -> None:
    tmp = os.path.join(session_dir, "session.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    os.replace(tmp, os.path.join(session_dir, "session.json"))


def _received_path(session_dir: str) -> str:
    return os.path.join(session_dir, "received.log")


def _received_indices(session_dir: str) -> set:
    p = _received_path(session_dir)
    if not os.path.exists(p):
        return set()
    with open(p, "r", encoding="utf-8") as f:
        return {int(x) for x in f.read().split() if x.strip().isdigit()}


def sweep_stale_upload_sessions(now: Optional[float] = None) -> int:
    """Delete abandoned upload sessions older than UPLOAD_SESSION_TTL_S."""
    import shutil
    import time as _t

    now = now or _t.time()
    removed = 0
    for name in os.listdir(TEMP_UPLOAD_DIR):
        d = os.path.join(TEMP_UPLOAD_DIR, name)
        if not os.path.isdir(d):
            continue
        try:
            try:
                uuid.UUID(name)
            except ValueError:
                continue  # only server-issued session dirs are ever swept
            newest = max([os.path.getmtime(d)] + [os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d)])
            if now - newest > UPLOAD_SESSION_TTL_S:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    return removed


def _assert_upload_owner(meta: Optional[dict], current_user: User) -> dict:
    if not meta:
        raise HTTPException(status_code=404, detail="Upload session not found or expired.")
    owner_id = meta.get("owner_id")
    if owner_id and owner_id != current_user.id and not is_admin_role(current_user.role):
        raise HTTPException(status_code=403, detail="Forbidden: upload session belongs to another user.")
    return meta


@router.post("/upload/init")
def upload_init(
    req: UploadInitReq,
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
):
    import shutil

    ext = os.path.splitext(req.file_name)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Invalid file extension. Allowed: {ALLOWED_EXTENSIONS}")
    if req.total_size <= 0:
        raise HTTPException(status_code=400, detail="Dataset file is empty (0 bytes).")
    if req.total_size > MAX_FILE_SIZE_BYTES:
        raise HTTPException(status_code=413, detail=f"File exceeds the configured maximum of {MAX_FILE_SIZE_MB} MB.")
    free = shutil.disk_usage(TEMP_UPLOAD_DIR).free
    needed = int(req.total_size * DISK_HEADROOM_FACTOR)
    if free < needed:
        raise HTTPException(
            status_code=507,
            detail=f"Not enough free disk space: {needed // (1024 * 1024)} MB needed, {free // (1024 * 1024)} MB available.",
        )
    if req.chunk_size is not None:
        if req.chunk_size <= 0 or req.chunk_size > MAX_CHUNK_BYTES:
            raise HTTPException(status_code=400, detail="chunk_size must be between 1 byte and 16 MB.")
        expected = max(1, -(-req.total_size // req.chunk_size))
        if req.total_chunks != expected:
            raise HTTPException(status_code=400, detail=f"total_chunks must be {expected} for this size and chunk_size.")

    try:
        sweep_stale_upload_sessions()
    except Exception:
        pass

    upload_id = str(uuid.uuid4())
    session_dir = os.path.join(TEMP_UPLOAD_DIR, upload_id)
    os.makedirs(session_dir, exist_ok=True)
    meta = {
        "version": 2 if req.chunk_size else 1,
        "owner_id": current_user.id,
        "file_name": req.file_name,
        "total_size": req.total_size,
        "total_chunks": req.total_chunks,
        "chunk_size": req.chunk_size,
        "sha256": (req.sha256 or "").lower() or None,
    }
    if req.chunk_size:
        # Pre-size the single destination file: chunks land at fixed offsets,
        # so retries are idempotent and no reassembly copy is needed.
        with open(os.path.join(session_dir, "data.part"), "wb") as f:
            f.truncate(req.total_size)
    _save_session(session_dir, meta)
    return {"upload_id": upload_id, "protocol": meta["version"], "max_chunk_bytes": MAX_CHUNK_BYTES}


@router.get("/upload/{upload_id}/status")
def upload_status(
    upload_id: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    """Resume support: which chunks have been durably received."""
    session_dir = _session_dir(upload_id)
    meta = _assert_upload_owner(_load_session(session_dir), current_user)
    if meta.get("version") == 2:
        received = sorted(_received_indices(session_dir))
    else:
        received = sorted(int(n.split("_")[1]) for n in os.listdir(session_dir) if n.startswith("chunk_"))
    return {
        "upload_id": upload_id,
        "protocol": meta.get("version", 1),
        "total_chunks": meta.get("total_chunks"),
        "received_chunks": received,
        "missing_chunks": [i for i in range(int(meta.get("total_chunks") or 0)) if i not in set(received)],
    }


@router.post("/upload/chunk")
async def upload_chunk(
    chunk: UploadFile = File(...),
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    chunk_sha256: Optional[str] = Form(None),
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
):
    if chunk_index < 0:
        raise HTTPException(status_code=400, detail="Invalid upload ID or chunk index.")
    session_dir = _session_dir(upload_id)
    meta = _assert_upload_owner(_load_session(session_dir), current_user)

    content = await chunk.read(MAX_CHUNK_BYTES + 1)
    if len(content) > MAX_CHUNK_BYTES:
        raise HTTPException(status_code=413, detail="Single chunk exceeds 16MB limit.")
    if chunk_sha256:
        import hashlib

        if hashlib.sha256(content).hexdigest() != chunk_sha256.strip().lower():
            raise HTTPException(status_code=422, detail=f"Chunk {chunk_index} failed integrity check; resend it.")

    if meta.get("version") == 2:
        total_chunks, size, total = int(meta["total_chunks"]), int(meta["chunk_size"]), int(meta["total_size"])
        if chunk_index >= total_chunks:
            raise HTTPException(status_code=400, detail="chunk_index out of range.")
        expected_len = size if chunk_index < total_chunks - 1 else total - size * (total_chunks - 1)
        if len(content) != expected_len:
            raise HTTPException(status_code=400, detail=f"Chunk {chunk_index} has {len(content)} bytes; expected {expected_len}.")

        def _write():
            with open(os.path.join(session_dir, "data.part"), "r+b") as f:
                f.seek(chunk_index * size)
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            with open(_received_path(session_dir), "a", encoding="utf-8") as f:
                f.write(f"{chunk_index}\n")

        import asyncio
        await asyncio.to_thread(_write)
        return {"status": "success", "chunk_index": chunk_index}

    # Legacy protocol (v1 clients): one file per chunk, reassembled at /complete.
    chunk_path = os.path.join(session_dir, f"chunk_{chunk_index}")
    async with aiofiles.open(chunk_path, "wb") as out_file:
        await out_file.write(content)
    return {"status": "success"}

@router.post("/upload/complete")
def upload_complete(
    req: UploadCompleteReq,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
):
    current_user_id.set(current_user.id)
    user_id = current_user.id
    # Strict validation BEFORE any filesystem operation: "", "." or an absolute
    # Windows path previously resolved to the shared upload root (or outside
    # it) and the cleanup rmtree below would delete it.
    upload_dir = _session_dir(req.upload_id)
    meta = _assert_upload_owner(_load_session(upload_dir), current_user)
        
    safe_file_name = sanitize_filename(req.file_name)
    unique_dataset_name = f"{req.upload_id}_{safe_file_name}"
    final_file_path = os.path.join(TEMP_UPLOAD_DIR, unique_dataset_name)
    
    # Real size enforcement: /upload/init's MAX_FILE_SIZE_BYTES check only ever
    # validated the client-declared total_size, which the caller controls and
    # was never cross-checked - a client could declare a tiny size to pass that
    # check, then upload arbitrarily many/large real chunks, since /upload/chunk
    # has no size check either, giving unbounded disk usage. Verified: declaring
    # total_size=100 bytes then uploading 3 real ~5MB chunks (14.4MB) was
    # previously accepted with no rejection. Enforce the real limit against the
    # actual bytes being written here, not the declared intent.
    if meta.get("version") == 2:
        received = _received_indices(upload_dir)
        missing = [i for i in range(int(meta["total_chunks"])) if i not in received]
        if missing:
            # Never finalize an incomplete file; the client can resume via /status.
            raise HTTPException(
                status_code=409,
                detail={"message": "Upload incomplete", "missing_chunks": missing[:100], "missing_count": len(missing)},
            )
        part = os.path.join(upload_dir, "data.part")
        if os.path.getsize(part) != int(meta["total_size"]):
            raise HTTPException(status_code=409, detail="Upload size mismatch; resume the upload.")
        if meta.get("sha256"):
            import hashlib

            h = hashlib.sha256()
            with open(part, "rb") as f:
                for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
                    h.update(block)
            if h.hexdigest() != meta["sha256"]:
                raise HTTPException(status_code=422, detail="Whole-file checksum mismatch; the upload is corrupted.")
        os.replace(part, final_file_path)  # atomic finalize
        import shutil
        shutil.rmtree(upload_dir, ignore_errors=True)
    else:
        chunk_names = [n for n in os.listdir(upload_dir) if n.startswith("chunk_")]
        chunks = sorted(chunk_names, key=lambda x: int(x.split("_")[1]))
        declared = int(meta.get("total_chunks") or 0)
        if declared and [int(c.split("_")[1]) for c in chunks] != list(range(declared)):
            raise HTTPException(status_code=409, detail="Upload incomplete: one or more chunks are missing.")
        written_bytes = 0
        try:
            with open(final_file_path, "wb") as out_file:
                for chunk_name in chunks:
                    chunk_path = os.path.join(upload_dir, chunk_name)
                    with open(chunk_path, "rb") as in_file:
                        data = in_file.read()
                    written_bytes += len(data)
                    if written_bytes > MAX_FILE_SIZE_BYTES:
                        raise ValueError(f"Reassembled file exceeds maximum size of {MAX_FILE_SIZE_MB}MB.")
                    out_file.write(data)
                    os.remove(chunk_path)
        except ValueError as size_exc:
            if os.path.exists(final_file_path):
                os.remove(final_file_path)
            import shutil
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise HTTPException(status_code=413, detail=str(size_exc))
        import shutil
        shutil.rmtree(upload_dir, ignore_errors=True)

    # Validation Phase
    try:
        format_meta = FormatDetector.validate_and_detect(final_file_path)
        if format_meta.format in ("csv", "tsv"):
            validate_csv_content(final_file_path)
    except DatasetIngestionError as die:
        if os.path.exists(final_file_path):
            os.remove(final_file_path)
        raise HTTPException(status_code=400, detail=str(die))
    except ValueError as ve:
        if os.path.exists(final_file_path):
            os.remove(final_file_path)
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        if os.path.exists(final_file_path):
            os.remove(final_file_path)
        logger.error(f"[Upload] Unexpected validation error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=400, detail=f"Dataset validation failed: {str(e)}")
    
    # Init workflow in DB
    orchestrator = PipelineOrchestrator()
    run_id = orchestrator.start_pipeline(user_id=user_id, dataset_name=unique_dataset_name, file_path=final_file_path)
    
    # Global input
    global_input = {"dataset_name": unique_dataset_name, "file_path": final_file_path, "user_id": user_id}
    
    # Dispatch execution in background task (ExecutionDispatcher wraps it safely)
    background_tasks.add_task(ExecutionDispatcher.dispatch, run_id, global_input)
    
    return {
        "job_id": run_id,
        "status": "queued",
        "dataset_name": unique_dataset_name,
        "message": "Dataset uploaded. Processing pipeline started.",
    }


@router.get("/list")
@router.get("")
def list_datasets_endpoint(current_user: User = Depends(require_permission(Permission.DATASET_READ))):
    """List datasets owned by the current operator (or all for admin)."""
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset

    db = SessionLocal()
    try:
        q = db.query(Dataset)
        if not is_admin_role(current_user.role):
            if current_user.id in PLACEHOLDER_USER_IDS:
                q = q.filter(Dataset.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                q = q.filter(Dataset.owner_id == current_user.id)
        rows = q.order_by(Dataset.created_at.desc()).limit(100).all()
        return {
            "status": "success",
            "datasets": [
                {
                    "id": d.id,
                    "name": d.name,
                    "rows": d.rows,
                    "columns": d.columns,
                    "target_column": d.target_column,
                    "problem_type": d.problem_type,
                    "has_trained_model": bool(getattr(d, "model_artifact_path", None)),
                    "created_at": d.created_at.isoformat() if d.created_at else None,
                }
                for d in rows
            ],
        }
    finally:
        db.close()


@router.get("/{dataset_name}/preview")
def preview_dataset_endpoint(
    dataset_name: str,
    limit: int = 20,
    offset: int = 0,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    """Return a window of rows plus schema and true counts without loading the dataset.

    Reads the canonical (raw, un-encoded) Parquet: counts come from the Parquet
    footer and only the row groups overlapping [offset, offset+limit) are read.
    Previously the entire file was loaded to show 20 rows, and the preview
    showed the feature-engineered (one-hot encoded) file."""
    import pyarrow.parquet as pq
    from core.engines.columnar import preview_parquet
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset

    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if not is_admin_role(current_user.role):
            if current_user.id in PLACEHOLDER_USER_IDS:
                q = q.filter(Dataset.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                q = q.filter(Dataset.owner_id == current_user.id)
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")

        candidates = [
            (ds.filepath + ".parquet") if ds.filepath else None,  # canonical raw conversion
            ds.parquet_path,
            ds.filepath if ds.filepath and ds.filepath.endswith(".parquet") else None,
        ]
        fpath = next((c for c in candidates if c and os.path.exists(c)), None)
        lim = max(1, min(limit, 100))
        if fpath:
            pv = preview_parquet(fpath, offset=max(0, offset), limit=lim)
            preview_rows = json.loads(pv["table"].to_pandas().to_json(orient="records", date_format="iso"))
            rows, cols, names, dtypes = pv["total_rows"], pv["total_columns"], pv["column_names"], pv["dtypes"]
            off = pv["offset"]
        elif ds.filepath and os.path.exists(ds.filepath):
            # Not converted yet (pipeline still parsing): read only the first rows.
            import pandas as pd
            head_df = pd.read_csv(ds.filepath, nrows=lim, sep=None, engine="python")
            preview_rows = json.loads(head_df.to_json(orient="records", date_format="iso"))
            rows, cols = int(ds.rows or 0), int(len(head_df.columns))
            names = [str(c) for c in head_df.columns]
            dtypes = {str(c): str(dt) for c, dt in head_df.dtypes.items()}
            off = 0
        else:
            raise HTTPException(status_code=404, detail="Dataset binary missing on disk")
        return {
            "status": "success",
            "dataset": {
                "id": ds.id,
                "name": ds.name,
                "rows": int(rows),
                "columns": int(cols),
                "column_names": [str(c) for c in names],
                "dtypes": dtypes,
                "target_column": ds.target_column,
                "problem_type": ds.problem_type,
                "preview": preview_rows,
                "offset": off,
                "limit": lim,
            },
        }
    finally:
        db.close()


class TargetColumnUpdate(BaseModel):
    target_column: Optional[str] = None


@router.patch("/{dataset_name}/target")
def update_dataset_target_endpoint(
    dataset_name: str,
    req: TargetColumnUpdate,
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
):
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset

    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if not is_admin_role(current_user.role):
            if current_user.id in PLACEHOLDER_USER_IDS:
                q = q.filter(Dataset.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                q = q.filter(Dataset.owner_id == current_user.id)
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")
        ds.target_column = req.target_column.strip() if req.target_column else None
        db.commit()
        return {"status": "success", "dataset": ds.name, "target_column": ds.target_column}
    finally:
        db.close()


@router.delete("/{dataset_name}")
def delete_dataset_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_DELETE)),
):
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset
    from core.paths import get_datasets_dir

    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if not is_admin_role(current_user.role):
            if current_user.id in PLACEHOLDER_USER_IDS:
                q = q.filter(Dataset.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                q = q.filter(Dataset.owner_id == current_user.id)
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")

        derived = []
        if ds.filepath:
            # raw file and every artifact derived from it (.parquet, .mlsample,
            # .cleaned, .fe ...) share the raw path as prefix
            base = Path(ds.filepath)
            if base.parent.exists():
                derived = [str(f) for f in base.parent.glob(base.name + ".*") if f.is_file()]
        for p_str in [ds.filepath, ds.parquet_path, getattr(ds, "model_artifact_path", None), *derived]:
            if not p_str:
                continue
            p = Path(p_str).resolve()
            if (is_safe_subpath(get_temp_uploads_dir(), p) or is_safe_subpath(get_datasets_dir(), p)) and p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        from core.models.models import DatasetVersion, PipelineStage, WorkflowRun

        run_ids = [r.id for r in db.query(WorkflowRun).filter_by(dataset_id=ds.id).all()]
        if run_ids:
            db.query(PipelineStage).filter(PipelineStage.run_id.in_(run_ids)).delete(synchronize_session=False)
            db.query(WorkflowRun).filter(WorkflowRun.id.in_(run_ids)).delete(synchronize_session=False)
        db.query(DatasetVersion).filter_by(dataset_id=ds.id).delete(synchronize_session=False)
        db.delete(ds)
        db.commit()
        return {"status": "success", "deleted": dataset_name}
    finally:
        db.close()
