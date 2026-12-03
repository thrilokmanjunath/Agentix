"""Document Intelligence routes: upload, 8-stage PaddleOCR pipeline, search, Q&A, export."""

from __future__ import annotations

import os

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from core.auth import get_current_user, is_admin_role
from core.documents.pipeline import (
    create_document_and_job,
    export_document_artifact,
    process_document_job,
    search_documents,
)
from core.models.models import DocumentChunk, DocumentJob, DocumentRecord, User
from core.paths import get_documents_dir, is_safe_subpath
from core.repositories.database import get_db
from core.schemas.api_schemas import BaseResponse
from core.services.llm_service import LLMUnavailableError, generate as llm_generate

router = APIRouter()


class DocumentSearchRequest(BaseModel):
    query: str
    document_ids: Optional[List[str]] = None
    limit: int = 8


class DocumentAskRequest(BaseModel):
    query: str
    document_ids: Optional[List[str]] = None
    model: Optional[str] = None
    provider: Optional[str] = None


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
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from core.documents.parsers import MAX_DOCUMENT_BYTES

    # Read at most limit+1 bytes: an oversized upload is rejected without
    # buffering the whole thing in memory.
    raw = await file.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 100 MB maximum document size.")
    try:
        doc, job = create_document_and_job(
            db,
            owner_id=current_user.id,
            filename=file.filename or "document.pdf",
            raw=raw,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if run_sync:
        process_document_job(job.id)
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


@router.delete("/{doc_id}", response_model=BaseResponse)
def delete_document_endpoint(
    doc_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from core.documents.pipeline import _is_sqlite_session

    doc = _get_owned_doc(db, doc_id, current_user)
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

    db.delete(doc)
    db.commit()
    return BaseResponse(status="success", message="Document deleted", data={"document_id": doc_id})


@router.post("/search", response_model=BaseResponse)
def search_documents_endpoint(
    req: DocumentSearchRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    is_admin = is_admin_role(current_user.role)
    hits = search_documents(
        db,
        owner_id=current_user.id,
        query=req.query,
        is_admin=is_admin,
        document_ids=req.document_ids,
        limit=req.limit,
    )
    return BaseResponse(status="success", message="OK", data={"results": hits, "count": len(hits)})


@router.post("/ask", response_model=BaseResponse)
def ask_documents_endpoint(
    req: DocumentAskRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    is_admin = is_admin_role(current_user.role)
    hits = search_documents(
        db,
        owner_id=current_user.id,
        query=req.query,
        is_admin=is_admin,
        document_ids=req.document_ids,
        limit=6,
    )
    if not hits:
        return BaseResponse(
            status="success",
            message="No matching document passages",
            data={
                "answer": "No matching indexed passages were found in the selected documents.",
                "citations": [],
            },
        )

    context = "\n\n---\n\n".join(
        f"[Citation: {h['filename']}, page {h['page']}]\n{h['snippet']}" for h in hits
    )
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
        answer = f"Matched {len(hits)} document passage(s), but LLM synthesis is currently unavailable ({exc}). Review extracted citations below."

    return BaseResponse(
        status="success",
        message="OK",
        data={"answer": answer, "citations": hits},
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
