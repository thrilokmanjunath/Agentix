"""Format-specific parsers and hybrid PDF/Image/Office classification + extraction."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pymupdf
from PIL import Image

from core.documents.ocr_engine import extract_image_with_tables
from core.services.attachments import detect_verified_image_mime

SUPPORTED_DOC_EXTENSIONS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".txt",
    ".md",
    ".csv",
    ".xlsx",
    ".docx",
    ".pptx",
}

MAX_DOCUMENT_BYTES = 100 * 1024 * 1024  # 100 MB


def validate_document_upload(filename: str, raw: bytes) -> Tuple[str, str]:
    """Validate extension, size, and file magic bytes cleanly before saving."""
    if not raw:
        raise ValueError("Uploaded file is empty.")
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("File exceeds 100 MB maximum document size.")

    ext = Path(filename or "").suffix.lower()
    if ext not in SUPPORTED_DOC_EXTENSIONS:
        raise ValueError(
            f"Unsupported document extension '{ext}'. Permitted: {', '.join(sorted(SUPPORTED_DOC_EXTENSIONS))}."
        )

    if ext == ".pdf":
        if not raw.lstrip().startswith(b"%PDF-"):
            raise ValueError("Invalid PDF signature. File header does not start with %PDF-.")
        return ext, "application/pdf"

    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        mime = detect_verified_image_mime(raw, filename)
        with Image.open(io.BytesIO(raw)) as im:
            im.verify()
        return ext, mime

    if ext in (".docx", ".pptx", ".xlsx"):
        if not raw.startswith(b"PK\x03\x04"):
            raise ValueError(f"Corrupted or spoofed {ext.upper()} archive (missing ZIP/OOXML signature).")
        mime_map = {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
        return ext, mime_map[ext]

    if ext == ".csv":
        return ext, "text/csv"
    if ext == ".md":
        return ext, "text/markdown"
    return ext, "text/plain"


def classify_document_file(file_path: Path, ext: str) -> Tuple[str, Dict[str, Any]]:
    """Classify a validated document into digital_pdf | scanned_pdf | hybrid_pdf | image | office | tabular | text."""
    ext = ext.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        return "image", {"page_count": 1}
    if ext in (".docx", ".pptx"):
        return "office", {}
    if ext == ".xlsx":
        return "tabular", {}
    if ext == ".csv":
        return "tabular", {}
    if ext in (".txt", ".md"):
        return "text", {"page_count": 1}
    if ext == ".pdf":
        try:
            doc = pymupdf.open(str(file_path))
        except Exception as exc:
            raise ValueError(f"Failed to open PDF: {exc}")
        try:
            if getattr(doc, "needs_pass", False) or getattr(doc, "is_encrypted", False):
                raise ValueError("PDF is password-encrypted. Please provide an unencrypted PDF.")
            page_count = len(doc)
            digital_pages = 0
            scanned_pages = 0
            for page in doc:
                txt = (page.get_text("text") or "").strip()
                if len(txt) >= 40:
                    digital_pages += 1
                else:
                    scanned_pages += 1
            if digital_pages > 0 and scanned_pages == 0:
                cls = "digital_pdf"
            elif digital_pages == 0 and scanned_pages > 0:
                cls = "scanned_pdf"
            else:
                cls = "hybrid_pdf"
            return cls, {
                "page_count": page_count,
                "digital_pages": digital_pages,
                "scanned_pages": scanned_pages,
            }
        finally:
            doc.close()

    return "unknown", {}


def parse_and_extract_document(
    file_path: Path,
    ext: str,
    classification: str,
    enable_table_structure: bool = True,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Extract normalized pages, sections, tables, confidence, and warnings across all 9 formats."""
    ext = ext.lower()
    pages: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    warnings: List[str] = []
    confidences: List[float] = []
    methods_used: List[str] = []

    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        ocr_res = extract_image_with_tables(file_path, enable_structure=enable_table_structure)
        methods_used.append(ocr_res.get("engine", "PaddleOCR"))
        warnings.extend(ocr_res.get("warnings") or [])
        avg_conf = float(ocr_res.get("avg_confidence") or 0.0)
        if ocr_res.get("full_text"):
            confidences.append(avg_conf)
        page_tables = ocr_res.get("tables") or []
        for tbl in page_tables:
            tables.append({"page": 1, "index": tbl.get("index", 0), "html": tbl.get("html", "")})
        pages.append(
            {
                "page_number": 1,
                "method": ocr_res.get("engine", "PaddleOCR"),
                "text": ocr_res.get("full_text", ""),
                "confidence": avg_conf,
                "line_count": len(ocr_res.get("lines") or []),
            }
        )

    elif ext == ".pdf":
        doc = pymupdf.open(str(file_path))
        try:
            for idx, page in enumerate(doc, start=1):
                if cancel_check and cancel_check():
                    raise InterruptedError("Document ingestion cancelled by user.")
                native_text = (page.get_text("text") or "").strip()
                if len(native_text) >= 40:
                    methods_used.append("pymupdf")
                    pages.append(
                        {
                            "page_number": idx,
                            "method": "pymupdf",
                            "text": native_text,
                            "confidence": 1.0,
                            "line_count": len(native_text.splitlines()),
                        }
                    )
                    confidences.append(1.0)
                else:
                    # Render scanned page to temporary PNG cleanly for PaddleOCR
                    pix = page.get_pixmap(matrix=pymupdf.Matrix(2.0, 2.0), alpha=False)
                    fd, tmp_img = tempfile.mkstemp(suffix=f"_p{idx}.png")
                    os.close(fd)
                    try:
                        pix.save(tmp_img)
                        ocr_res = extract_image_with_tables(tmp_img, enable_structure=enable_table_structure)
                    finally:
                        try:
                            os.unlink(tmp_img)
                        except OSError:
                            pass
                    methods_used.append(ocr_res.get("engine", "PaddleOCR"))
                    avg_conf = float(ocr_res.get("avg_confidence") or 0.0)
                    for w in ocr_res.get("warnings") or []:
                        warnings.append(f"Page {idx}: {w}")
                    if ocr_res.get("full_text"):
                        confidences.append(avg_conf)
                    for tbl in ocr_res.get("tables") or []:
                        tables.append({"page": idx, "index": tbl.get("index", 0), "html": tbl.get("html", "")})
                    combined_text = (ocr_res.get("full_text") or native_text).strip()
                    pages.append(
                        {
                            "page_number": idx,
                            "method": ocr_res.get("engine", "PaddleOCR"),
                            "text": combined_text,
                            "confidence": avg_conf,
                            "line_count": len(ocr_res.get("lines") or []),
                        }
                    )
        finally:
            doc.close()

    elif ext == ".docx":
        import docx

        document = docx.Document(str(file_path))
        methods_used.append("python-docx")
        text_blocks: List[str] = []
        current_section = "Document Body"
        for para in document.paragraphs:
            t = (para.text or "").strip()
            if not t:
                continue
            style_name = (para.style.name if para.style else "") or ""
            if "Heading" in style_name:
                current_section = t
                text_blocks.append(f"## {t}")
            else:
                text_blocks.append(t)

        for t_idx, tbl in enumerate(document.tables):
            rows_data = [[(cell.text or "").strip() for cell in row.cells] for row in tbl.rows]
            if rows_data:
                md_tbl = "\n".join("| " + " | ".join(r) + " |" for r in rows_data[:250])
                tables.append({"page": 1, "index": t_idx, "section": current_section, "rows": rows_data[:250], "markdown": md_tbl})
                text_blocks.append(f"\n[Table {t_idx + 1} - {current_section}]\n{md_tbl}")

        full_docx = "\n\n".join(text_blocks).strip()
        pages.append({"page_number": 1, "method": "python-docx", "text": full_docx, "confidence": 1.0})
        confidences.append(1.0)

    elif ext == ".pptx":
        from pptx import Presentation

        prs = Presentation(str(file_path))
        methods_used.append("python-pptx")
        for s_idx, slide in enumerate(prs.slides, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("Document ingestion cancelled by user.")
            slide_parts: List[str] = []
            slide_title = None
            for shape in slide.shapes:
                if shape.has_text_frame:
                    txt = "\n".join(p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip())
                    if txt:
                        if slide_title is None:
                            slide_title = txt.splitlines()[0][:100]
                        slide_parts.append(txt)
                if shape.has_table:
                    rows_data = [[(c.text or "").strip() for c in row.cells] for row in shape.table.rows]
                    if rows_data:
                        md_tbl = "\n".join("| " + " | ".join(r) + " |" for r in rows_data[:150])
                        tables.append({"page": s_idx, "index": len(tables), "section": slide_title or f"Slide {s_idx}", "rows": rows_data[:150], "markdown": md_tbl})
                        slide_parts.append(md_tbl)
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = (slide.notes_slide.notes_text_frame.text or "").strip()
                if notes:
                    slide_parts.append(f"Speaker Notes: {notes}")
            pages.append(
                {
                    "page_number": s_idx,
                    "method": "python-pptx",
                    "section": slide_title or f"Slide {s_idx}",
                    "text": "\n\n".join(slide_parts).strip(),
                    "confidence": 1.0,
                }
            )
            confidences.append(1.0)

    elif ext == ".xlsx":
        import pandas as pd
        sheets = pd.read_excel(str(file_path), sheet_name=None)
        methods_used.append("pandas-openpyxl")
        for s_idx, (sheet_name, df) in enumerate(sheets.items(), start=1):
            headers = [str(c) for c in df.columns]
            rows_data = [headers] + [[str(v) if pd.notna(v) else "" for v in row] for row in df.head(250).values.tolist()]
            preview_lines = [f"Sheet: {sheet_name} ({len(df)} rows, {len(df.columns)} columns)"]
            md_lines = ["| " + " | ".join(headers) + " |"]
            for r in rows_data[1:250]:
                md_lines.append("| " + " | ".join(r) + " |")
            tables.append({"page": s_idx, "sheet": str(sheet_name), "section": str(sheet_name), "rows": rows_data, "markdown": "\n".join(md_lines)})
            preview_lines.extend(md_lines)
            pages.append(
                {
                    "page_number": s_idx,
                    "method": "pandas-openpyxl",
                    "section": str(sheet_name),
                    "text": "\n".join(preview_lines),
                    "confidence": 1.0,
                }
            )
            confidences.append(1.0)

    elif ext == ".csv":
        raw_text = None
        for enc in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                raw_text = file_path.read_text(encoding=enc)
                break
            except UnicodeDecodeError:
                continue
        if raw_text is None:
            raise ValueError("Unable to decode CSV using UTF-8 or Latin-1.")
        methods_used.append("csv-parser")
        reader = list(csv.reader(io.StringIO(raw_text)))
        md_lines = ["| " + " | ".join(r) + " |" for r in reader[:250]]
        if reader:
            tables.append({"page": 1, "index": 0, "section": "CSV Table", "rows": reader[:250], "markdown": "\n".join(md_lines)})
        pages.append({"page_number": 1, "method": "csv-parser", "section": "CSV Table", "text": "\n".join(md_lines), "confidence": 1.0})
        confidences.append(1.0)

    elif ext in (".txt", ".md"):
        txt_content = None
        for enc in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                txt_content = file_path.read_text(encoding=enc)
                break
            except UnicodeDecodeError:
                continue
        if txt_content is None:
            raise ValueError("Unable to decode text file using UTF-8 or Latin-1.")
        methods_used.append("text-reader")
        pages.append({"page_number": 1, "method": "text-reader", "text": txt_content.strip(), "confidence": 1.0})
        confidences.append(1.0)

    full_text = "\n\n".join(p.get("text", "") for p in pages if p.get("text")).strip()
    word_count = len(full_text.split()) if full_text else 0
    avg_confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0

    if not full_text and not warnings:
        warnings.append("No extractable text found in document (image-only or blank pages).")
    if avg_confidence > 0 and avg_confidence < 0.65:
        warnings.append(f"Average OCR confidence ({avg_confidence:.2f}) is below 0.65; manual inspection advised.")

    unique_methods = "+".join(dict.fromkeys(methods_used)) if methods_used else "unknown"
    return {
        "classification": classification,
        "extraction_method": unique_methods,
        "page_count": len(pages),
        "word_count": word_count,
        "table_count": len(tables),
        "confidence_avg": avg_confidence,
        "pages": pages,
        "tables": tables,
        "warnings": list(dict.fromkeys(warnings)),
        "full_text": full_text,
    }
