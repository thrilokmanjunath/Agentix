import io
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import docx
import pandas as pd
import pymupdf
from pptx import Presentation
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import create_access_token
from core.documents.ocr_engine import is_paddleocr_available
from core.models.models import User
from core.repositories.database import SessionLocal, init_db


def _admin_headers() -> dict:
    init_db()
    db = SessionLocal()
    try:
        u = db.query(User).filter_by(email="doc_tester@agentix.local").first()
        if not u:
            u = User(email="doc_tester@agentix.local", full_name="Doc Tester", hashed_password="h", role="admin")
            db.add(u)
            db.commit()
            db.refresh(u)
        tok = create_access_token({"sub": u.id, "email": u.email, "role": u.role})
        return {"Authorization": f"Bearer {tok}"}
    finally:
        db.close()


def _make_text_image_bytes(text: str = "AGX INVOICE 9087") -> bytes:
    img = Image.new("RGB", (680, 180), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = None
    for font_path in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:\\Windows\\Fonts\\arial.ttf",
    ):
        if Path(font_path).exists():
            try:
                font = ImageFont.truetype(font_path, 36)
                break
            except Exception:
                pass
    if font is None:
        try:
            font = ImageFont.load_default(size=36)
        except TypeError:
            font = ImageFont.load_default()
    draw.text((24, 55), text, fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_digital_pdf_bytes(text: str = "Agentix Quarterly Revenue Report 2026: Total ARR $14.8M.") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), text, fontsize=14)
    return doc.tobytes()


def _make_scanned_pdf_bytes(text: str = "SCANNED RECEIPT TOTAL $775.00") -> bytes:
    png_bytes = _make_text_image_bytes(text)
    doc = pymupdf.open()
    page = doc.new_page(width=680, height=200)
    page.insert_image(page.rect, stream=png_bytes)
    return doc.tobytes()


def test_multiformat_ingestion_search_qa_exports_and_cancel(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    headers = _admin_headers()
    client = TestClient(app)

    # 1. Corrupt PDF rejection
    bad_pdf = client.post(
        "/api/v1/documents/upload?run_sync=true",
        headers=headers,
        files={"file": ("broken.pdf", b"NOT_A_PDF_HEADER", "application/pdf")},
    )
    assert bad_pdf.status_code == 400

    # 2. Digital PDF ingestion + export (json, markdown, csv, pdf)
    up_pdf = client.post(
        "/api/v1/documents/upload?run_sync=true",
        headers=headers,
        files={"file": ("quarterly.pdf", _make_digital_pdf_bytes(), "application/pdf")},
    )
    assert up_pdf.status_code == 200
    d_pdf = up_pdf.json()["data"]
    assert d_pdf["status"] == "completed"
    assert d_pdf["classification"] == "digital_pdf"
    assert d_pdf["word_count"] >= 6

    doc_id = d_pdf["id"]
    for fmt, ctype in [("json", "application/json"), ("markdown", "text/markdown"), ("csv", "text/csv"), ("pdf", "application/pdf")]:
        exp = client.get(f"/api/v1/documents/{doc_id}/export?format={fmt}", headers=headers)
        assert exp.status_code == 200
        assert ctype in exp.headers["content-type"]
        if fmt == "pdf":
            assert exp.content.startswith(b"%PDF-")

    # 3. Real PaddleOCR on PNG & Scanned PDF
    if is_paddleocr_available():
        up_img = client.post(
            "/api/v1/documents/upload?run_sync=true",
            headers=headers,
            files={"file": ("invoice.png", _make_text_image_bytes("AGX INVOICE 9087"), "image/png")},
        )
        assert up_img.status_code == 200
        d_img = up_img.json()["data"]
        assert d_img["status"] == "completed"
        detail_img = client.get(f"/api/v1/documents/{d_img['id']}", headers=headers).json()["data"]
        extracted_img_text = detail_img["normalized"]["pages"][0]["text"]
        assert "9087" in extracted_img_text or "INVOICE" in extracted_img_text.upper()

        up_scan = client.post(
            "/api/v1/documents/upload?run_sync=true",
            headers=headers,
            files={"file": ("scanned_receipt.pdf", _make_scanned_pdf_bytes("SCANNED RECEIPT 775"), "application/pdf")},
        )
        assert up_scan.status_code == 200
        d_scan = up_scan.json()["data"]
        assert d_scan["classification"] == "scanned_pdf"
        assert d_scan["status"] == "completed"

    # 4. DOCX, PPTX, XLSX, TXT, CSV ingestion
    d_buf = io.BytesIO()
    d = docx.Document()
    d.add_heading("Architecture Overview", level=1)
    d.add_paragraph("Agentix operates offline with local SQLite FTS5 retrieval.")
    tbl = d.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Module"
    tbl.cell(0, 1).text = "Status"
    tbl.cell(1, 0).text = "PaddleOCR"
    tbl.cell(1, 1).text = "Active"
    d.save(d_buf)

    up_docx = client.post(
        "/api/v1/documents/upload?run_sync=true",
        headers=headers,
        files={"file": ("arch.docx", d_buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert up_docx.status_code == 200
    assert up_docx.json()["data"]["table_count"] >= 1

    p_buf = io.BytesIO()
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Agentix Q4 Deck"
    prs.save(p_buf)
    up_pptx = client.post(
        "/api/v1/documents/upload?run_sync=true",
        headers=headers,
        files={"file": ("deck.pptx", p_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert up_pptx.status_code == 200

    x_buf = io.BytesIO()
    pd.DataFrame({"region": ["NA", "EU"], "revenue": [120, 95]}).to_excel(x_buf, index=False)
    up_xlsx = client.post(
        "/api/v1/documents/upload?run_sync=true",
        headers=headers,
        files={"file": ("sales.xlsx", x_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up_xlsx.status_code == 200
    assert up_xlsx.json()["data"]["table_count"] >= 1

    up_txt = client.post(
        "/api/v1/documents/upload?run_sync=true",
        headers=headers,
        files={"file": ("notes.txt", b"UniqueKeywordZeta is inside this local document.", "text/plain")},
    )
    assert up_txt.status_code == 200

    # 5. Full-text Search + Grounded Q&A citations
    s_res = client.post("/api/v1/documents/search", headers=headers, json={"query": "UniqueKeywordZeta"})
    assert s_res.status_code == 200
    assert s_res.json()["data"]["count"] >= 1
    assert s_res.json()["data"]["results"][0]["page"] == 1

    monkeypatch.setattr("core.api.v1.routes_documents.llm_generate", lambda prompt, model=None, provider=None: "Based on [notes.txt, page 1], UniqueKeywordZeta is documented.")
    monkeypatch.setattr("core.api.v1.routes_platform._resolve_active_llm", lambda requested_model=None, requested_provider=None: ("ollama", "qwen2.5:3b"))
    qa_res = client.post("/api/v1/documents/ask", headers=headers, json={"query": "Where is UniqueKeywordZeta?"})
    assert qa_res.status_code == 200
    assert len(qa_res.json()["data"]["citations"]) >= 1

    # 6. Cancel & Delete cleanup
    txt_id = up_txt.json()["data"]["id"]
    cancel_r = client.post(f"/api/v1/documents/{txt_id}/cancel", headers=headers)
    assert cancel_r.status_code == 200
    del_r = client.delete(f"/api/v1/documents/{txt_id}", headers=headers)
    assert del_r.status_code == 200
    assert client.get(f"/api/v1/documents/{txt_id}", headers=headers).status_code == 404
