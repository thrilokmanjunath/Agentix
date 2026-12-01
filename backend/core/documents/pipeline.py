"""8-stage cancellable Document Intelligence pipeline, SQLite FTS5 indexing, RAG search, and artifacts."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from core.documents.parsers import (
    classify_document_file,
    parse_and_extract_document,
    validate_document_upload,
)
from core.paths import get_documents_dir, get_reports_dir, is_safe_subpath
from core.models.models import (
    ActivityEntry,
    DocumentChunk,
    DocumentJob,
    DocumentRecord,
    DocumentReport,
)
from core.reports.exporter import render_csv_bytes, render_markdown_text, render_pdf_bytes
from core.repositories.database import SessionLocal
from core.services.attachments import sanitize_filename

logger = logging.getLogger("agentix_v2")

PIPELINE_STAGES = [
    ("upload", 1, 10),
    ("classify", 2, 20),
    ("extract", 3, 45),
    ("layout", 4, 60),
    ("normalize", 5, 72),
    ("verify", 6, 82),
    ("index", 7, 92),
    ("report", 8, 100),
]


def _is_cancelled(db: Session, job_id: str) -> bool:
    val = db.query(DocumentJob.cancel_requested).filter_by(id=job_id).execution_options(populate_existing=True).scalar()
    return bool(val)


def _is_sqlite_session(db: Session) -> bool:
    """Return True only when the SQLAlchemy Session is bound to a SQLite database."""
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else getattr(db, "bind", None)
    except Exception:
        bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", "") == "sqlite"


def _advance_job(db: Session, job: DocumentJob, stage_name: str, stage_idx: int, progress: int) -> None:
    job.status = "running"
    job.current_stage = stage_name
    job.stage_index = stage_idx
    job.total_stages = len(PIPELINE_STAGES)
    job.progress = progress
    db.commit()


def create_document_and_job(
    db: Session,
    owner_id: str,
    filename: str,
    raw: bytes,
) -> tuple[DocumentRecord, DocumentJob]:
    """Stage 1: Validate, hash, persist safely to AppData/documents, and enqueue DocumentJob."""
    ext, mime_type = validate_document_upload(filename, raw)
    safe_name = sanitize_filename(filename)
    sha256 = hashlib.sha256(raw).hexdigest()

    doc_id = str(uuid.uuid4())
    root = get_documents_dir()
    dest = (root / f"{doc_id}_{safe_name}").resolve()
    if not is_safe_subpath(root, dest):
        raise ValueError("Resolved document path violates safe storage boundary.")
    dest.write_bytes(raw)

    record = DocumentRecord(
        id=doc_id,
        owner_id=owner_id,
        filename=safe_name,
        file_ext=ext,
        mime_type=mime_type,
        size_bytes=len(raw),
        sha256=sha256,
        storage_path=str(dest),
        classification="pending",
        status="queued",
    )
    db.add(record)
    db.flush()

    job = DocumentJob(
        document_id=doc_id,
        owner_id=owner_id,
        status="queued",
        current_stage="upload",
        stage_index=1,
        total_stages=len(PIPELINE_STAGES),
        progress=10,
    )
    db.add(job)
    db.commit()
    db.refresh(record)
    db.refresh(job)
    return record, job


def _chunk_pages(pages: List[Dict[str, Any]], chunk_chars: int = 800, overlap: int = 100) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    idx = 0
    for page in pages:
        pno = int(page.get("page_number") or 1)
        sec = page.get("section") or page.get("method")
        text = (page.get("text") or "").strip()
        if not text:
            continue
        start = 0
        while start < len(text):
            end = min(len(text), start + chunk_chars)
            snippet = text[start:end].strip()
            if snippet:
                chunks.append(
                    {
                        "chunk_index": idx,
                        "page_number": pno,
                        "section_heading": str(sec)[:120] if sec else None,
                        "chunk_type": "text",
                        "content": snippet,
                    }
                )
                idx += 1
            if end >= len(text):
                break
            start = max(start + 1, end - overlap)
    return chunks


def _optional_ollama_embedding(text_snippet: str) -> Optional[List[float]]:
    """Compute local Ollama embeddings strictly if local embedding model exists (zero cloud calls)."""
    try:
        import requests
        from core.config import settings
        from core.services.llm_service import _validate_local_endpoint

        base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        _validate_local_endpoint(base_url)
        tags = requests.get(f"{base_url}/api/tags", timeout=0.3)
        if tags.status_code != 200:
            return None
        names = [m.get("name", "") for m in tags.json().get("models", [])]
        embed_model = next((n for n in names if "embed" in n.lower() or "minilm" in n.lower()), None)
        if not embed_model:
            return None
        resp = requests.post(
            f"{base_url}/api/embed",
            json={"model": embed_model, "input": text_snippet[:1500]},
            timeout=2.0,
        )
        if resp.status_code == 200:
            vecs = resp.json().get("embeddings") or []
            if vecs and isinstance(vecs[0], list):
                return vecs[0]
    except Exception:
        return None
    return None


def process_document_job(job_id: str) -> Dict[str, Any]:
    """Execute Stages 2-8 on a persisted DocumentJob synchronously or from a background worker."""
    started = time.time()
    db = SessionLocal()
    try:
        job = db.query(DocumentJob).filter_by(id=job_id).first()
        if not job:
            return {"status": "missing"}
        doc = db.query(DocumentRecord).filter_by(id=job.document_id).first()
        if not doc:
            job.status = "failed"
            job.error_message = "Parent document record missing."
            db.commit()
            return {"status": "failed"}

        file_path = Path(doc.storage_path).resolve()
        if not is_safe_subpath(get_documents_dir(), file_path) or not file_path.exists():
            job.status = "failed"
            job.error_message = "Document file missing or outside sandbox."
            doc.status = "failed"
            doc.error_message = job.error_message
            db.commit()
            return {"status": "failed"}

        try:
            # Stage 2: Classification
            if _is_cancelled(db, job.id):
                raise InterruptedError("Cancelled before classification")
            _advance_job(db, job, "classify", 2, 20)
            classification, cls_meta = classify_document_file(file_path, doc.file_ext)
            doc.classification = classification
            doc.status = "running"
            db.commit()

            # Stage 3 & 4: Text + OCR + Structure/Table Extraction
            if _is_cancelled(db, job.id):
                raise InterruptedError("Cancelled before extraction")
            _advance_job(db, job, "extract", 3, 45)
            extracted = parse_and_extract_document(
                file_path,
                doc.file_ext,
                classification,
                enable_table_structure=True,
                cancel_check=lambda: _is_cancelled(db, job.id),
            )

            _advance_job(db, job, "layout", 4, 60)

            # Stage 5: Normalization
            if _is_cancelled(db, job.id):
                raise InterruptedError("Cancelled before normalization")
            _advance_job(db, job, "normalize", 5, 72)
            doc.extraction_method = extracted["extraction_method"]
            doc.page_count = extracted["page_count"]
            doc.word_count = extracted["word_count"]
            doc.table_count = extracted["table_count"]
            doc.confidence_avg = extracted["confidence_avg"]
            normalized_payload = {
                "filename": doc.filename,
                "sha256": doc.sha256,
                "classification": classification,
                "extraction_method": extracted["extraction_method"],
                "page_count": extracted["page_count"],
                "word_count": extracted["word_count"],
                "table_count": extracted["table_count"],
                "confidence_avg": extracted["confidence_avg"],
                "pages": extracted["pages"],
                "tables": extracted["tables"],
                "class_meta": cls_meta,
            }
            doc.normalized_json = json.dumps(normalized_payload, default=str)

            # Stage 6: Verification / Confidence Warnings
            if _is_cancelled(db, job.id):
                raise InterruptedError("Cancelled before verification")
            _advance_job(db, job, "verify", 6, 82)
            doc.warnings_json = json.dumps(extracted["warnings"])
            db.commit()

            # Stage 7: Chunking & SQLite FTS5 Indexing
            if _is_cancelled(db, job.id):
                raise InterruptedError("Cancelled before indexing")
            _advance_job(db, job, "index", 7, 92)

            is_sqlite = _is_sqlite_session(db)
            db.query(DocumentChunk).filter_by(document_id=doc.id).delete()
            if is_sqlite:
                try:
                    db.execute(sql_text("DELETE FROM document_chunks_fts WHERE document_id = :did"), {"did": doc.id})
                except Exception:
                    db.rollback()
            db.commit()

            chunks = _chunk_pages(extracted["pages"])
            for c_idx, ch in enumerate(chunks):
                emb = _optional_ollama_embedding(ch["content"]) if c_idx < 8 else None
                chunk_row = DocumentChunk(
                    document_id=doc.id,
                    owner_id=doc.owner_id,
                    chunk_index=ch["chunk_index"],
                    page_number=ch["page_number"],
                    section_heading=ch.get("section_heading"),
                    chunk_type=ch["chunk_type"],
                    content=ch["content"],
                    embedding_json=json.dumps(emb) if emb else None,
                )
                db.add(chunk_row)
                db.flush()
                if is_sqlite:
                    try:
                        db.execute(
                            sql_text(
                                "INSERT INTO document_chunks_fts(chunk_id, document_id, owner_id, content) "
                                "VALUES (:cid, :did, :oid, :content)"
                            ),
                            {
                                "cid": chunk_row.id,
                                "did": doc.id,
                                "oid": doc.owner_id,
                                "content": ch["content"],
                            },
                        )
                    except Exception:
                        db.rollback()
            db.commit()

            # Stage 8: Grounded Report Record
            if _is_cancelled(db, job.id):
                raise InterruptedError("Cancelled before report generation")
            _advance_job(db, job, "report", 8, 100)

            rep_bytes, _, _ = export_document_artifact(doc, normalized_payload, extracted["warnings"], fmt="json")
            rep_file = get_reports_dir() / f"doc_{doc.id}.json"
            rep_file.write_bytes(rep_bytes)
            db.add(
                DocumentReport(
                    document_id=doc.id,
                    owner_id=doc.owner_id,
                    report_type="document_ingestion",
                    title=f"Document Report: {doc.filename}",
                    format="json",
                    storage_path=str(rep_file),
                    summary_json=json.dumps(
                        {
                            "pages": doc.page_count,
                            "words": doc.word_count,
                            "tables": doc.table_count,
                            "chunks": len(chunks),
                        }
                    ),
                )
            )
            doc.status = "completed"
            job.status = "completed"
            job.duration_sec = round(time.time() - started, 3)
            db.add(
                ActivityEntry(
                    owner_id=doc.owner_id,
                    action=f"Document ingested: {doc.filename} ({doc.page_count}p, {doc.word_count} words)",
                    category="document",
                )
            )
            db.commit()
            return {"status": "completed", "document_id": doc.id, "job_id": job.id}

        except InterruptedError as cancel_exc:
            doc.status = "cancelled"
            doc.error_message = str(cancel_exc)
            job.status = "cancelled"
            job.error_message = str(cancel_exc)
            job.duration_sec = round(time.time() - started, 3)
            db.commit()
            return {"status": "cancelled", "document_id": doc.id}
        except Exception as exc:
            logger.exception(f"Document ingestion error for doc={doc.id}: {exc}")
            doc.status = "failed"
            doc.error_message = str(exc)
            job.status = "failed"
            job.error_message = str(exc)
            job.duration_sec = round(time.time() - started, 3)
            db.commit()
            return {"status": "failed", "error": str(exc)}
    finally:
        db.close()


def search_documents(
    db: Session,
    owner_id: str,
    query: str,
    is_admin: bool = False,
    document_ids: Optional[List[str]] = None,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """Hybrid SQLite FTS5 + scoped substring search returning page-anchored snippets."""
    tokens = [w for w in re.findall(r"[A-Za-z0-9_]{2,}", query or "")][:10]
    if not tokens:
        return []

    chunk_rows: List[DocumentChunk] = []
    if _is_sqlite_session(db):
        fts_expr = " OR ".join(tokens)
        try:
            sql = "SELECT chunk_id FROM document_chunks_fts WHERE document_chunks_fts MATCH :q"
            params: Dict[str, Any] = {"q": fts_expr}
            if not is_admin:
                sql += " AND owner_id = :oid"
                params["oid"] = owner_id
            sql += " LIMIT :lim"
            params["lim"] = max(1, limit * 3)
            hits = db.execute(sql_text(sql), params).fetchall()
            hit_ids = [r[0] for r in hits]
            if hit_ids:
                q = db.query(DocumentChunk).filter(DocumentChunk.id.in_(hit_ids))
                if document_ids:
                    q = q.filter(DocumentChunk.document_id.in_(document_ids))
                chunk_rows = q.all()
        except Exception:
            db.rollback()
            chunk_rows = []

    if not chunk_rows:
        q = db.query(DocumentChunk)
        if not is_admin:
            q = q.filter(DocumentChunk.owner_id == owner_id)
        if document_ids:
            q = q.filter(DocumentChunk.document_id.in_(document_ids))
        for tok in tokens[:3]:
            candidates = q.filter(DocumentChunk.content.ilike(f"%{tok}%")).limit(limit).all()
            chunk_rows.extend(candidates)
            if len(chunk_rows) >= limit:
                break

    doc_ids = list({c.document_id for c in chunk_rows})
    docs = {d.id: d for d in db.query(DocumentRecord).filter(DocumentRecord.id.in_(doc_ids)).all()} if doc_ids else {}

    seen_ids = set()
    results: List[Dict[str, Any]] = []
    for ch in chunk_rows:
        if ch.id in seen_ids:
            continue
        seen_ids.add(ch.id)
        drec = docs.get(ch.document_id)
        results.append(
            {
                "chunk_id": ch.id,
                "document_id": ch.document_id,
                "filename": drec.filename if drec else ch.document_id,
                "page": ch.page_number or 1,
                "section": ch.section_heading,
                "snippet": ch.content,
            }
        )
        if len(results) >= limit:
            break
    return results


def export_document_artifact(
    doc: DocumentRecord,
    normalized: Dict[str, Any],
    warnings: List[str],
    fmt: str = "json",
) -> tuple[bytes, str, str]:
    clean_fmt = (fmt or "json").strip().lower()
    pages = normalized.get("pages") or []
    tables = normalized.get("tables") or []
    meta = {
        "Document": doc.filename,
        "Classification": doc.classification,
        "Extraction Method": doc.extraction_method or "unknown",
        "Pages": doc.page_count,
        "Words": doc.word_count,
        "Tables": doc.table_count,
        "Avg Confidence": doc.confidence_avg if doc.confidence_avg is not None else "N/A",
        "SHA-256": doc.sha256[:16] + "...",
    }
    sections: List[Dict[str, Any]] = []
    if warnings:
        sections.append({"heading": "Quality & OCR Warnings", "body": "\n".join(f"- {w}" for w in warnings)})
    for p in pages:
        sections.append(
            {
                "heading": f"Page {p.get('page_number', 1)} ({p.get('method', '')})",
                "body": str(p.get("text") or "[Empty page]"),
            }
        )
    if tables:
        tbl_rows = [["Page", "Preview"]]
        for t in tables[:15]:
            preview = json.dumps(t.get("rows") or t.get("html") or "")[:180]
            tbl_rows.append([str(t.get("page", 1)), preview])
        sections.append({"heading": "Detected Tables", "table": tbl_rows})

    if clean_fmt == "json":
        payload = json.dumps(
            {"document": meta, "warnings": warnings, "normalized": normalized},
            indent=2,
            default=str,
        ).encode("utf-8")
        return payload, "application/json", "json"

    if clean_fmt == "csv":
        headers = ["page_number", "method", "confidence", "text"]
        rows = [
            [p.get("page_number", 1), p.get("method", ""), p.get("confidence", ""), (p.get("text") or "").replace("\n", " ")]
            for p in pages
        ]
        return render_csv_bytes(headers, rows), "text/csv", "csv"

    if clean_fmt == "pdf":
        pdf_bytes = render_pdf_bytes(
            title=f"Document Intelligence Brief: {doc.filename}",
            subtitle=f"{doc.classification} • Extracted via {doc.extraction_method or 'Agentix Pipeline'}",
            sections=sections,
            metadata=meta,
        )
        return pdf_bytes, "application/pdf", "pdf"

    md = render_markdown_text(
        title=f"Document Intelligence Brief: {doc.filename}",
        subtitle=f"{doc.classification} • Extracted via {doc.extraction_method or 'Agentix Pipeline'}",
        sections=sections,
        metadata=meta,
    ).encode("utf-8")
    return md, "text/markdown; charset=utf-8", "md"
