"""Generate downloadable PDF (ReportLab), Markdown, JSON, and CSV artifacts from grounded state."""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def render_pdf_bytes(
    title: str,
    subtitle: str = "",
    sections: Optional[List[Dict[str, Any]]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> bytes:
    """Build a styled monochrome/editorial PDF report using ReportLab."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=0.7 * inch,
        rightMargin=0.7 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
        title=title or "Agentix Report",
        author="Agentix Platform",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "AgentixTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=18,
        textColor=colors.HexColor("#0A0A0B"),
        spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "AgentixSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        textColor=colors.HexColor("#52525B"),
        spaceAfter=14,
    )
    h2_style = ParagraphStyle(
        "AgentixH2",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12,
        textColor=colors.HexColor("#0A0A0B"),
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "AgentixBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13.5,
        textColor=colors.HexColor("#18181B"),
        spaceAfter=6,
    )

    cell_style = ParagraphStyle("AgentixCell", parent=body_style, fontSize=8, leading=10, spaceAfter=0)
    head_cell_style = ParagraphStyle("AgentixHeadCell", parent=cell_style, fontName="Helvetica-Bold", textColor=colors.white)

    story: List[Any] = [Paragraph(escape(title or "Agentix Report"), title_style)]
    if subtitle:
        story.append(Paragraph(escape(subtitle), subtitle_style))

    if metadata:
        rows = [["Field", "Value"]]
        for k, v in metadata.items():
            rows.append([str(k), Paragraph(escape(str(v)) if v is not None else "n/a", cell_style)])
        tbl = Table(rows, colWidths=[2.1 * inch, 4.8 * inch])
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0A0A0B")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D4D4D8")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F4F5")]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(tbl)
        story.append(Spacer(1, 12))

    for sec in sections or []:
        heading = str(sec.get("heading") or "").strip()
        if heading:
            story.append(Paragraph(escape(heading), h2_style))
        body = str(sec.get("body") or "").strip()
        if body:
            for para in body.split("\n\n"):
                clean = para.strip()
                if clean:
                    story.append(Paragraph(escape(clean).replace("\n", "<br/>"), body_style))
        table_rows = sec.get("table")
        if isinstance(table_rows, list) and table_rows:
            num_cols = max(len(r) for r in table_rows[:40])
            # Width follows content: the longest cell per column, clamped so a
            # short column stays readable and a long one wraps.
            longest = [
                max(min(len(str(r[c])) if c < len(r) else 0, 48) for r in table_rows[:40]) + 4
                for c in range(num_cols)
            ]
            col_widths = [(6.9 * inch) * w / sum(longest) for w in longest]
            # Paragraph cells wrap long text instead of running past the page edge.
            str_rows = [
                [Paragraph(escape(str(cell))[:400], head_cell_style if ri == 0 else cell_style) for cell in r]
                + [""] * (num_cols - len(r))
                for ri, r in enumerate(table_rows[:40])
            ]
            tbl = Table(str_rows, colWidths=col_widths, repeatRows=1)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#27272A")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 8),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D4D4D8")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")]),
                        ("PADDING", (0, 0), (-1, -1), 4),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story.append(tbl)
            story.append(Spacer(1, 10))

    doc.build(story)
    return buf.getvalue()


def render_csv_bytes(headers: List[str], rows: List[List[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(r)
    return buf.getvalue().encode("utf-8")


def _md_cell(value: Any) -> str:
    """A table cell that cannot break the table: escape pipes, flatten newlines."""
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown_text(
    title: str,
    subtitle: str = "",
    sections: Optional[List[Dict[str, Any]]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    lines = [f"# {title}"]
    if subtitle:
        lines.extend(["", f"*{subtitle}*"])
    if metadata:
        lines.extend(["", "| Metric | Value |", "| --- | --- |"])
        for k, v in metadata.items():
            lines.append(f"| {_md_cell(k)} | {_md_cell(v)} |")
    for sec in sections or []:
        heading = str(sec.get("heading") or "").strip()
        if heading:
            lines.extend(["", f"## {heading}"])
        body = str(sec.get("body") or "").strip()
        if body:
            lines.extend(["", body])
        table_rows = sec.get("table")
        if isinstance(table_rows, list) and table_rows:
            lines.append("")
            hdr = table_rows[0]
            lines.append("| " + " | ".join(_md_cell(c) for c in hdr) + " |")
            lines.append("| " + " | ".join("---" for _ in hdr) + " |")
            for r in table_rows[1:]:
                lines.append("| " + " | ".join(_md_cell(c) for c in r) + " |")
    lines.append("")
    return "\n".join(lines)


def build_dataset_report_artifact(fmt: str, ctx: Dict[str, Any]) -> tuple[bytes, str, str]:
    """Return (bytes, media_type, file_extension) for a run's report.

    ``ctx`` comes from :func:`core.reports.builder.build_report_context`, the
    same facts the in-app Reports page shows, so the files and the screen agree.
    """
    from core.reports.builder import leaderboard_csv_rows, report_sections

    clean_fmt = (fmt or "markdown").strip().lower()
    title = f"Agentix report: {ctx.get('display_name') or 'dataset'}"
    subtitle = "Data profile, model comparison and feature importance from one local pipeline run"

    if clean_fmt == "json":
        payload = json.dumps(ctx, indent=2, default=str).encode("utf-8")
        return payload, "application/json", "json"

    if clean_fmt == "csv":
        headers, rows = leaderboard_csv_rows(ctx)
        return render_csv_bytes(headers, rows), "text/csv", "csv"

    meta, sections = report_sections(ctx)
    if clean_fmt == "pdf":
        return render_pdf_bytes(title=title, subtitle=subtitle, sections=sections, metadata=meta), "application/pdf", "pdf"

    md = render_markdown_text(title=title, subtitle=subtitle, sections=sections, metadata=meta).encode("utf-8")
    return md, "text/markdown; charset=utf-8", "md"
