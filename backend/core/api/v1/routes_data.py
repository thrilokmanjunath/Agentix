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
from core.auth import get_current_user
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
MAX_FILE_SIZE_MB = 5120
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
MAX_COLUMNS = 500
MAX_ROWS = 100_000_000 # 100 million rows limit for 500MB-5GB chunked ingestion

class UploadInitReq(BaseModel):
    file_name: str
    total_chunks: int
    total_size: int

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

@router.post("/upload/init")
async def upload_init(req: UploadInitReq):
    # Extension validation
    ext = os.path.splitext(req.file_name)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Invalid file extension. Allowed: {ALLOWED_EXTENSIONS}")
        
    # Size limit
    if req.total_size <= 0:
        raise HTTPException(status_code=400, detail="Dataset file is empty (0 bytes).")
    if req.total_size > MAX_FILE_SIZE_BYTES:
        raise HTTPException(status_code=400, detail=f"File exceeds maximum size of {MAX_FILE_SIZE_MB}MB.")
        
    upload_id = str(uuid.uuid4())
    os.makedirs(os.path.join(TEMP_UPLOAD_DIR, upload_id), exist_ok=True)
    return {"upload_id": upload_id}

@router.post("/upload/chunk")
async def upload_chunk(chunk: UploadFile = File(...), upload_id: str = Form(...), chunk_index: int = Form(...)):
    # Validate upload_id to prevent path traversal and verify session directory exists
    if not upload_id or ".." in upload_id or "/" in upload_id or "\\" in upload_id or chunk_index < 0:
        raise HTTPException(status_code=400, detail="Invalid upload ID or chunk index.")

    session_dir = os.path.join(TEMP_UPLOAD_DIR, upload_id)
    if not os.path.isdir(session_dir) or not is_safe_subpath(Path(TEMP_UPLOAD_DIR), Path(session_dir)):
        raise HTTPException(status_code=404, detail="Upload session not found.")

    content = await chunk.read(16 * 1024 * 1024 + 1)
    if len(content) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Single chunk exceeds 16MB limit.")

    chunk_path = os.path.join(session_dir, f"chunk_{chunk_index}")
    async with aiofiles.open(chunk_path, "wb") as out_file:
        await out_file.write(content)
    return {"status": "success"}

@router.post("/upload/complete")
def upload_complete(
    req: UploadCompleteReq,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    user_id = current_user.id
    
    if ".." in req.upload_id or "/" in req.upload_id:
        raise HTTPException(status_code=400, detail="Invalid upload ID.")
        
    upload_dir = os.path.join(TEMP_UPLOAD_DIR, req.upload_id)
    if not os.path.exists(upload_dir):
        raise HTTPException(status_code=400, detail="Upload session not found.")
        
    safe_file_name = sanitize_filename(req.file_name)
    unique_dataset_name = f"{req.upload_id}_{safe_file_name}"
    final_file_path = os.path.join(TEMP_UPLOAD_DIR, unique_dataset_name)
    
    # re-assemble chunks
    # Real size enforcement: /upload/init's MAX_FILE_SIZE_BYTES check only ever
    # validated the client-declared total_size, which the caller controls and
    # was never cross-checked - a client could declare a tiny size to pass that
    # check, then upload arbitrarily many/large real chunks, since /upload/chunk
    # has no size check either, giving unbounded disk usage. Verified: declaring
    # total_size=100 bytes then uploading 3 real ~5MB chunks (14.4MB) was
    # previously accepted with no rejection. Enforce the real limit against the
    # actual bytes being written here, not the declared intent.
    chunks = sorted(os.listdir(upload_dir), key=lambda x: int(x.split("_")[1]))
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
        for leftover in os.listdir(upload_dir):
            os.remove(os.path.join(upload_dir, leftover))
        os.rmdir(upload_dir)
        raise HTTPException(status_code=413, detail=str(size_exc))
    os.rmdir(upload_dir)
    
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
def list_datasets_endpoint(current_user: User = Depends(get_current_user)):
    """List datasets owned by the current operator (or all for admin)."""
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset

    db = SessionLocal()
    try:
        q = db.query(Dataset)
        if (current_user.role or "").lower() != "admin":
            q = q.filter(Dataset.owner_id.in_([current_user.id, "guest_user", "default-user"]))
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
def preview_dataset_endpoint(dataset_name: str, limit: int = 20, current_user: User = Depends(get_current_user)):
    """Return first N rows, schema dtypes, and target column selection cleanly."""
    import pandas as pd
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset

    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if (current_user.role or "").lower() != "admin":
            q = q.filter(Dataset.owner_id.in_([current_user.id, "guest_user", "default-user"]))
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")

        fpath = ds.parquet_path if ds.parquet_path and os.path.exists(ds.parquet_path) else ds.filepath
        if not fpath or not os.path.exists(fpath):
            raise HTTPException(status_code=404, detail="Dataset binary missing on disk")
        safe_limit = max(1, min(limit, 100))
        if fpath.endswith(".parquet"):
            import pyarrow.parquet as pq
            pf = pq.ParquetFile(fpath)
            total_rows = int(pf.metadata.num_rows)
            col_names = [str(f.name) for f in pf.schema_arrow]
            dtypes_map = {str(f.name): str(f.type) for f in pf.schema_arrow}
            batch = next(pf.iter_batches(batch_size=safe_limit), None)
            head_df = batch.to_pandas().head(safe_limit) if batch is not None else pd.DataFrame(columns=col_names)
        else:
            sep = "\t" if fpath.endswith(".tsv") else ","
            head_df = pd.read_csv(fpath, sep=sep, nrows=safe_limit, low_memory=False)
            col_names = [str(c) for c in head_df.columns]
            dtypes_map = {str(c): str(dt) for c, dt in head_df.dtypes.items()}
            # Stream newline count in 1MB binary chunks to avoid loading multi-GB CSV into RAM
            line_count = 0
            with open(fpath, "rb") as fh:
                while True:
                    buf = fh.read(1024 * 1024)
                    if not buf:
                        break
                    line_count += buf.count(b"\n")
            total_rows = max(0, line_count - 1) if line_count > 0 else len(head_df)

        preview_rows = json.loads(head_df.to_json(orient="records", date_format="iso"))
        return {
            "status": "success",
            "dataset": {
                "id": ds.id,
                "name": ds.name,
                "rows": total_rows,
                "columns": int(len(col_names)),
                "column_names": col_names,
                "dtypes": dtypes_map,
                "target_column": ds.target_column,
                "problem_type": ds.problem_type,
                "preview": preview_rows,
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
    current_user: User = Depends(get_current_user),
):
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset

    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if (current_user.role or "").lower() != "admin":
            q = q.filter(Dataset.owner_id.in_([current_user.id, "guest_user", "default-user"]))
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")
        ds.target_column = req.target_column.strip() if req.target_column else None
        db.commit()
        return {"status": "success", "dataset": ds.name, "target_column": ds.target_column}
    finally:
        db.close()


@router.delete("/{dataset_name}")
def delete_dataset_endpoint(dataset_name: str, current_user: User = Depends(get_current_user)):
    from core.repositories.database import SessionLocal
    from core.models.models import Dataset
    from core.paths import get_datasets_dir

    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if (current_user.role or "").lower() != "admin":
            q = q.filter(Dataset.owner_id.in_([current_user.id, "guest_user", "default-user"]))
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")

        for p_str in [ds.filepath, ds.parquet_path, getattr(ds, "model_artifact_path", None)]:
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
