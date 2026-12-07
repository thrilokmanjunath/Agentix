"""Document Intelligence routes: upload, 8-stage PaddleOCR pipeline, search, Q&A, export."""

from __future__ import annotations

import asyncio
import hashlib
import os
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from core.auth import get_current_user, is_admin_role, require_permission
from core.auth.rbac import Permission
from core.documents.pipeline import (
    _is_sqlite_session,
    _optional_ollama_embedding,
    _sync_batch_counters,
    create_document_and_job,
    export_document_artifact,
    process_document_job,
    search_documents,
)
from core.models.models import DocumentBatch, DocumentChunk, DocumentJob, DocumentRecord, DocumentReport, User
from core.paths import get_documents_dir, get_reports_dir, is_safe_subpath
from core.rag.hybrid import assemble_cited_context, hybrid_search_documents
from core.evaluations.evaluator import ai_evaluator
from core.repositories.database import get_db
from core.schemas.api_schemas import BaseResponse
from core.services.llm_service import LLMUnavailableError, generate as llm_generate

router = APIRouter()

MAX_BATCH_FILES = 25
MAX_BATCH_TOTAL_BYTES = 250 * 1024 * 1024


class DocumentSearchRequest(BaseModel):
    query: str
    document_ids: Optional[List[str]] = None
    batch_id: Optional[str] = None
    limit: int = 8
    use_hyde: bool = False
    use_rerank: bool = True


class DocumentAskRequest(BaseModel):
    query: str
    document_ids: Optional[List[str]] = None
    batch_id: Optional[str] = None
    model: Optional[str] = None
    provider: Optional[str] = None
    use_hyde: bool = False
    use_rerank: bool = True


def _get_owned_doc(db: Session, doc_id: str, user: User) -> DocumentRecord:
    doc = db.query(DocumentRecord).filter_by(id=doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if not is_admin_role(user.role) and doc.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Forbidden: you do not have access to this document.")
    return doc


def _serialize_doc_summary(doc: DocumentRecord, job: Optional[DocumentJob]) -> Dict[str, Any]:
    warnings = []
    if doc.warnings_json:
        try:
            warnings = json.loads(doc.warnings_json)
        except Exception:
            warnings = []
    return {
        "id": doc.id,
        "batch_id": getattr(doc, "batch_id", None),
        "filename": doc.filename,
        "file_ext": doc.file_ext,
        "mime_type": doc.mime_type,
        "size_bytes": doc.size_bytes,
        "classification": doc.classification,
        "extraction_method": doc.extraction_method,
        "status": doc.status,
        "page_count": doc.page_count,
        "word_count": doc.word_count,
        "table_count": doc.table_count,
        "confidence_avg": doc.confidence_avg,
        "warnings": warnings,
        "error_message": doc.error_message,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
        "job": {
            "id": job.id,
            "status": job.status,
            "current_stage": job.current_stage,
            "stage_index": job.stage_index,
            "total_stages": job.total_stages,
            "progress": job.progress,
            "duration_sec": job.duration_sec,
            "error_message": job.error_message,
        }
        if job
        else None,
    }


from concurrent.futures import ThreadPoolExecutor as _ThreadPoolExecutor

# Dedicated, bounded worker for document (OCR/parse/index) jobs. PaddleOCR + PDF
# rasterisation are memory-heavy; jobs queue here instead of occupying (and
# potentially exhausting) the shared request threadpool.
_DOC_EXECUTOR = _ThreadPoolExecutor(
    max_workers=max(1, int(os.getenv("AGENTIX_DOC_JOB_CONCURRENCY", "1"))),
    thread_name_prefix="agentix-doc-job",
)


def _run_document_job_bounded(job_id: str):
    """Enqueue and return immediately; the job's state lives in DocumentJob rows."""
    _DOC_EXECUTOR.submit(process_document_job, job_id)


@router.post("/upload", response_model=BaseResponse)
async def upload_document_endpoint(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    run_sync: bool = Query(False),
    deduplicate: bool = Query(False),
    batch_id: Optional[str] = Query(None),
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
    db: Session = Depends(get_db),
):
    from core.documents.parsers import MAX_DOCUMENT_BYTES

    # Read at most limit+1 bytes: an oversized upload is rejected without
    # buffering the whole thing in memory.
    raw = await file.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 100 MB maximum document size.")

    if batch_id:
        batch = db.query(DocumentBatch).filter_by(id=batch_id).first()
        if not batch or (not is_admin_role(current_user.role) and batch.owner_id != current_user.id):
            raise HTTPException(status_code=404, detail="Document batch not found.")

    if deduplicate and raw:
        digest = hashlib.sha256(raw).hexdigest()
        existing = (
            db.query(DocumentRecord)
            .filter_by(owner_id=current_user.id, sha256=digest, status="completed")
            .order_by(DocumentRecord.created_at.desc())
            .first()
        )
        if existing:
            latest_job = db.query(DocumentJob).filter_by(document_id=existing.id).order_by(DocumentJob.created_at.desc()).first()
            payload = _serialize_doc_summary(existing, latest_job)
            payload["deduplicated"] = True
            return BaseResponse(status="success", message="Existing identical document reused", data=payload)

    try:
        doc, job = create_document_and_job(
            db,
            owner_id=current_user.id,
            filename=file.filename or "document.pdf",
            raw=raw,
            batch_id=batch_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if run_sync:
        await asyncio.to_thread(process_document_job, job.id)
        db.expire_all()
        doc = db.query(DocumentRecord).filter_by(id=doc.id).first() or doc
        job = db.query(DocumentJob).filter_by(id=job.id).first() or job
    else:
        background_tasks.add_task(_run_document_job_bounded, job.id)

    return BaseResponse(
        status="success",
        message="Document uploaded and queued for ingestion",
        data=_serialize_doc_summary(doc, job),
    )


@router.post("/upload-batch", response_model=BaseResponse)
async def upload_documents_batch_endpoint(
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
    batch_name: Optional[str] = Form(None),
    run_sync: bool = Query(False),
    deduplicate: bool = Query(False),
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
    db: Session = Depends(get_db),
):
    """Ingest multiple documents atomically under a batch container with partial-failure isolation."""
    from core.documents.parsers import MAX_DOCUMENT_BYTES

    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required.")
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(status_code=400, detail=f"Batch upload is capped at {MAX_BATCH_FILES} files per request.")

    batch = DocumentBatch(
        owner_id=current_user.id,
        title=(batch_name or f"Batch ({len(files)} files)").strip()[:120],
        status="processing" if run_sync else "queued",
        total_files=len(files),
        completed_files=0,
        failed_files=0,
    )
    db.add(batch)
    db.commit()
    db.refresh(batch)

    total_bytes = 0
    queued_jobs: List[tuple[DocumentRecord, DocumentJob]] = []
    errors: List[Dict[str, str]] = []
    reused: List[Dict[str, Any]] = []

    for f in files:
        fname = f.filename or "document"
        raw = await f.read(MAX_DOCUMENT_BYTES + 1)
        if len(raw) > MAX_DOCUMENT_BYTES:
            errors.append({"filename": fname, "error": "File exceeds 100 MB limit."})
            batch.failed_files += 1
            continue
        total_bytes += len(raw)
        if total_bytes > MAX_BATCH_TOTAL_BYTES:
            errors.append({"filename": fname, "error": "Total batch size exceeds 250 MB limit."})
            batch.failed_files += 1
            continue

        if deduplicate and raw:
            digest = hashlib.sha256(raw).hexdigest()
            existing = (
                db.query(DocumentRecord)
                .filter_by(owner_id=current_user.id, sha256=digest, status="completed")
                .first()
            )
            if existing:
                latest_job = db.query(DocumentJob).filter_by(document_id=existing.id).order_by(DocumentJob.created_at.desc()).first()
                item = _serialize_doc_summary(existing, latest_job)
                item["deduplicated"] = True
                reused.append(item)
                batch.completed_files += 1
                continue

        try:
            doc, job = create_document_and_job(
                db,
                owner_id=current_user.id,
                filename=fname,
                raw=raw,
                batch_id=batch.id,
            )
            queued_jobs.append((doc, job))
        except Exception as exc:
            errors.append({"filename": fname, "error": str(exc)})
            batch.failed_files += 1

    db.commit()

    if run_sync:
        for _doc, job in queued_jobs:
            await asyncio.to_thread(process_document_job, job.id)
        db.expire_all()
        _sync_batch_counters(db, batch.id)
        db.refresh(batch)
    else:
        for _doc, job in queued_jobs:
            background_tasks.add_task(_run_document_job_bounded, job.id)

    docs_out = list(reused)
    for doc, job in queued_jobs:
        refreshed_doc = db.query(DocumentRecord).filter_by(id=doc.id).first() or doc
        refreshed_job = db.query(DocumentJob).filter_by(id=job.id).first() or job
        docs_out.append(_serialize_doc_summary(refreshed_doc, refreshed_job))

    return BaseResponse(
        status="success",
        message=f"Processed batch upload ({len(docs_out)} accepted, {len(errors)} failed)",
        data={
            "batch": {
                "id": batch.id,
                "title": batch.title,
                "status": batch.status,
                "total_files": batch.total_files,
                "completed_files": batch.completed_files,
                "failed_files": batch.failed_files,
                "created_at": batch.created_at.isoformat() if batch.created_at else None,
            },
            "documents": docs_out,
            "errors": errors,
        },
    )


@router.get("/batches", response_model=BaseResponse)
def list_document_batches_endpoint(
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
    db: Session = Depends(get_db),
):
    q = db.query(DocumentBatch)
    if not is_admin_role(current_user.role):
        q = q.filter(DocumentBatch.owner_id == current_user.id)
    batches = q.order_by(DocumentBatch.created_at.desc()).limit(50).all()
    return BaseResponse(
        status="success",
        message="OK",
        data={
            "batches": [
                {
                    "id": b.id,
                    "title": b.title,
                    "status": b.status,
                    "total_files": b.total_files,
                    "completed_files": b.completed_files,
                    "failed_files": b.failed_files,
                    "created_at": b.created_at.isoformat() if b.created_at else None,
                }
                for b in batches
            ]
        },
    )


@router.get("/batches/{batch_id}", response_model=BaseResponse)
def get_document_batch_endpoint(
    batch_id: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
    db: Session = Depends(get_db),
):
    batch = db.query(DocumentBatch).filter_by(id=batch_id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Document batch not found")
    if not is_admin_role(current_user.role) and batch.owner_id != current_user.id:
        raise HTTPException(status_code=403, detail="Forbidden: you do not have access to this batch.")
    _sync_batch_counters(db, batch.id)
    db.refresh(batch)
    docs = db.query(DocumentRecord).filter_by(batch_id=batch.id).order_by(DocumentRecord.created_at.asc()).all()
    items = []
    for d in docs:
        latest_job = db.query(DocumentJob).filter_by(document_id=d.id).order_by(DocumentJob.created_at.desc()).first()
        items.append(_serialize_doc_summary(d, latest_job))
    return BaseResponse(
        status="success",
        message="OK",
        data={
            "batch": {
                "id": batch.id,
                "title": batch.title,
                "status": batch.status,
                "total_files": batch.total_files,
                "completed_files": batch.completed_files,
                "failed_files": batch.failed_files,
                "created_at": batch.created_at.isoformat() if batch.created_at else None,
            },
            "documents": items,
        },
    )


@router.delete("/batches/{batch_id}", response_model=BaseResponse)
def delete_document_batch_endpoint(
    batch_id: str,
    current_user: User = Depends(require_permission(Permission.DATASET_DELETE)),
    db: Session = Depends(get_db),
):
    batch = db.query(DocumentBatch).filter_by(id=batch_id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Document batch not found")
    if not is_admin_role(current_user.role) and batch.owner_id != current_user.id:
        raise HTTPException(status_code=403, detail="Forbidden: you do not have access to this batch.")
    docs = db.query(DocumentRecord).filter_by(batch_id=batch.id).all()
    for doc in docs:
        _cleanup_document_files(db, doc)
        db.delete(doc)
    db.delete(batch)
    db.commit()
    return BaseResponse(status="success", message="Batch and contained documents deleted", data={"batch_id": batch_id})


def _cleanup_document_files(db: Session, doc: DocumentRecord) -> None:
    if _is_sqlite_session(db):
        try:
            db.execute(sql_text("DELETE FROM document_chunks_fts WHERE document_id = :did"), {"did": doc.id})
        except Exception:
            db.rollback()
    p = Path(doc.storage_path).resolve()
    if is_safe_subpath(get_documents_dir(), p) and p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    reports_dir = get_reports_dir()
    rep_rows = db.query(DocumentReport).filter_by(document_id=doc.id).all()
    for r in rep_rows:
        if r.storage_path:
            rp = Path(r.storage_path).resolve()
            if is_safe_subpath(reports_dir, rp) and rp.exists():
                try:
                    rp.unlink()
                except OSError:
                    pass
    default_rep = (reports_dir / f"doc_{doc.id}.json").resolve()
    if is_safe_subpath(reports_dir, default_rep) and default_rep.exists():
        try:
            default_rep.unlink()
        except OSError:
            pass


@router.get("/", response_model=BaseResponse)
@router.get("", response_model=BaseResponse, include_in_schema=False)
def list_documents_endpoint(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(DocumentRecord)
    if not is_admin_role(current_user.role):
        q = q.filter(DocumentRecord.owner_id == current_user.id)
    docs = q.order_by(DocumentRecord.created_at.desc()).limit(100).all()

    items = []
    for doc in docs:
        latest_job = (
            db.query(DocumentJob)
            .filter_by(document_id=doc.id)
            .order_by(DocumentJob.created_at.desc())
            .first()
        )
        items.append(_serialize_doc_summary(doc, latest_job))

    return BaseResponse(status="success", message="OK", data={"documents": items})


@router.get("/{doc_id}", response_model=BaseResponse)
def get_document_detail_endpoint(
    doc_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = _get_owned_doc(db, doc_id, current_user)
    latest_job = (
        db.query(DocumentJob)
        .filter_by(document_id=doc.id)
        .order_by(DocumentJob.created_at.desc())
        .first()
    )
    normalized = {}
    if doc.normalized_json:
        try:
            normalized = json.loads(doc.normalized_json)
        except Exception:
            normalized = {}

    chunk_count = db.query(DocumentChunk).filter_by(document_id=doc.id).count()
    payload = _serialize_doc_summary(doc, latest_job)
    payload["normalized"] = normalized
    payload["chunk_count"] = chunk_count
    return BaseResponse(status="success", message="OK", data=payload)


@router.get("/{doc_id}/jobs/{job_id}", response_model=BaseResponse)
def get_document_job_status(
    doc_id: str,
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = _get_owned_doc(db, doc_id, current_user)
    job = db.query(DocumentJob).filter_by(id=job_id, document_id=doc.id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return BaseResponse(status="success", message="OK", data=_serialize_doc_summary(doc, job))


@router.post("/{doc_id}/cancel", response_model=BaseResponse)
def cancel_document_ingestion(
    doc_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = _get_owned_doc(db, doc_id, current_user)
    jobs = (
        db.query(DocumentJob)
        .filter(DocumentJob.document_id == doc.id, DocumentJob.status.in_(["queued", "running"]))
        .all()
    )
    for j in jobs:
        j.cancel_requested = True
    if doc.status in ("queued", "running"):
        doc.status = "cancelled"
    db.commit()
    return BaseResponse(status="success", message="Cancellation requested", data={"document_id": doc.id})


@router.post("/{doc_id}/reindex", response_model=BaseResponse)
async def reindex_document_endpoint(
    doc_id: str,
    background_tasks: BackgroundTasks,
    run_sync: bool = Query(True),
    current_user: User = Depends(require_permission(Permission.DATASET_WRITE)),
    db: Session = Depends(get_db),
):
    """Rebuild structured chunks, FTS5 entries, dense vectors, and report for an existing document."""
    doc = _get_owned_doc(db, doc_id, current_user)
    file_path = Path(doc.storage_path).resolve()
    if not is_safe_subpath(get_documents_dir(), file_path) or not file_path.exists():
        raise HTTPException(status_code=404, detail="Original document file missing on disk")

    job = DocumentJob(
        document_id=doc.id,
        owner_id=doc.owner_id,
        status="queued",
        current_stage="upload",
        stage_index=1,
        total_stages=8,
        progress=10,
    )
    doc.status = "queued"
    doc.error_message = None
    db.add(job)
    db.commit()
    db.refresh(job)

    if run_sync:
        await asyncio.to_thread(process_document_job, job.id)
        db.expire_all()
        doc = db.query(DocumentRecord).filter_by(id=doc.id).first() or doc
        job = db.query(DocumentJob).filter_by(id=job.id).first() or job
    else:
        background_tasks.add_task(_run_document_job_bounded, job.id)

    return BaseResponse(status="success", message="Document reindexed", data=_serialize_doc_summary(doc, job))


@router.delete("/{doc_id}", response_model=BaseResponse)
def delete_document_endpoint(
    doc_id: str,
    current_user: User = Depends(require_permission(Permission.DATASET_DELETE)),
    db: Session = Depends(get_db),
):
    doc = _get_owned_doc(db, doc_id, current_user)
    batch_id = getattr(doc, "batch_id", None)
    _cleanup_document_files(db, doc)

    db.delete(doc)
    db.commit()
    _sync_batch_counters(db, batch_id)
    return BaseResponse(status="success", message="Document deleted", data={"document_id": doc_id})


@router.post("/search", response_model=BaseResponse)
def search_documents_endpoint(
    req: DocumentSearchRequest,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
    db: Session = Depends(get_db),
):
    is_admin = is_admin_role(current_user.role)
    ollama_vec = _optional_ollama_embedding(req.query)
    hits, retrieval_meta = hybrid_search_documents(
        db,
        owner_id=current_user.id,
        query=req.query,
        is_admin=is_admin,
        document_ids=req.document_ids,
        batch_id=req.batch_id,
        limit=req.limit,
        use_hyde=req.use_hyde,
        use_rerank=req.use_rerank,
        ollama_query_embed=ollama_vec,
        include_metadata=True,
    )
    return BaseResponse(
        status="success",
        message="OK",
        data={"results": hits, "count": len(hits), "retrieval_meta": retrieval_meta},
    )


@router.post("/ask", response_model=BaseResponse)
def ask_documents_endpoint(
    req: DocumentAskRequest,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
    db: Session = Depends(get_db),
):
    is_admin = is_admin_role(current_user.role)
    ollama_vec = _optional_ollama_embedding(req.query)
    hits, retrieval_meta = hybrid_search_documents(
        db,
        owner_id=current_user.id,
        query=req.query,
        is_admin=is_admin,
        document_ids=req.document_ids,
        batch_id=req.batch_id,
        limit=6,
        use_hyde=req.use_hyde,
        use_rerank=req.use_rerank,
        ollama_query_embed=ollama_vec,
        include_metadata=True,
    )
    if not hits:
        return BaseResponse(
            status="success",
            message="No matching document passages",
            data={
                "answer": "No matching indexed passages were found in the selected documents.",
                "citations": [],
                "retrieval_meta": retrieval_meta,
            },
        )

    context, formatted_citations = assemble_cited_context(hits, max_chars=6000)
    prompt = (
        "Answer the user's question strictly using the provided document excerpts below. "
        "Cite sources inline as [filename, page N]. If the answer is not in the excerpts, say so clearly.\n\n"
        f"Excerpts:\n{context}\n\nQuestion: {req.query}"
    )

    try:
        from core.api.v1.routes_platform import _resolve_active_llm

        provider, model = _resolve_active_llm(requested_model=req.model, requested_provider=req.provider)
        if not provider or not model:
            raise LLMUnavailableError("No active AI model available.")
        answer = llm_generate(prompt, model=model, provider=provider)
    except LLMUnavailableError as exc:
        answer = f"Matched {len(formatted_citations)} document passage(s), but LLM synthesis is currently unavailable ({exc}). Review extracted citations below."

    eval_report = ai_evaluator.evaluate(question=req.query, answer=answer, context=context)
    return BaseResponse(
        status="success",
        message="OK",
        data={
            "answer": answer,
            "citations": formatted_citations,
            "retrieval_meta": retrieval_meta,
            "evaluation": eval_report.evaluation_metadata,
        },
    )


@router.get("/{doc_id}/export")
def export_document_endpoint(
    doc_id: str,
    format: str = Query("json"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = _get_owned_doc(db, doc_id, current_user)
    normalized = json.loads(doc.normalized_json) if doc.normalized_json else {"pages": [], "tables": []}
    warnings = json.loads(doc.warnings_json) if doc.warnings_json else []
    data_bytes, media_type, ext = export_document_artifact(doc, normalized, warnings, fmt=format)
    safe_stem = Path(doc.filename).stem
    return Response(
        content=data_bytes,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_stem}_report.{ext}"'},
    )
