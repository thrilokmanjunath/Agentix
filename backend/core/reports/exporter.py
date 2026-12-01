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

    story: List[Any] = [Paragraph(escape(title or "Agentix Report"), title_style)]
    if subtitle:
        story.append(Paragraph(escape(subtitle), subtitle_style))

    if metadata:
        rows = [["Field", "Value"]]
        for k, v in metadata.items():
            rows.append([str(k), str(v) if v is not None else "N/A"])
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
            str_rows = [[str(cell)[:120] for cell in r] for r in table_rows[:40]]
            num_cols = max(len(r) for r in str_rows)
            col_w = (6.9 * inch) / max(1, num_cols)
            tbl = Table(str_rows, colWidths=[col_w] * num_cols)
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
            lines.append(f"| {k} | {v} |")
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
            lines.append("| " + " | ".join(str(c) for c in hdr) + " |")
            lines.append("| " + " | ".join("---" for _ in hdr) + " |")
            for r in table_rows[1:]:
                lines.append("| " + " | ".join(str(c) for c in r) + " |")
    lines.append("")
    return "\n".join(lines)


def build_dataset_report_artifact(
    fmt: str,
    dataset_name: str,
    profile: Dict[str, Any],
    training: Dict[str, Any],
    evaluation: Dict[str, Any],
    explainability: Dict[str, Any],
    narrative: Optional[str] = None,
) -> tuple[bytes, str, str]:
    """Return (bytes, media_type, file_extension) for an executive dataset/AutoML report."""
    clean_fmt = (fmt or "markdown").strip().lower()
    best_model = training.get("best_model") or evaluation.get("best_model") or "N/A"
    primary_metric = training.get("primary_metric") or evaluation.get("primary_metric") or "score"
    best_score = training.get("best_score")
    if best_score is None:
        best_score = evaluation.get("best_score")
    score_str = f"{best_score:.4f}" if isinstance(best_score, (int, float)) else "N/A"

    meta = {
        "Dataset": dataset_name,
        "Rows": profile.get("rows", 0),
        "Columns": profile.get("columns", 0),
        "Best Model": best_model,
        f"CV {primary_metric}": score_str,
        "Feature Importance Method": explainability.get("attribution_method") or "model_native",
    }

    sections: List[Dict[str, Any]] = []
    if narrative:
        sections.append({"heading": "Executive Summary", "body": narrative})

    leaderboard = training.get("leaderboard") or evaluation.get("leaderboard") or []
    if isinstance(leaderboard, list) and leaderboard:
        tbl_rows = [["Rank", "Model", "Metric", "Score", "Fit Time (s)"]]
        for idx, row in enumerate(leaderboard[:12], start=1):
            sc = row.get("score")
            tbl_rows.append([
                row.get("rank", idx),
                row.get("model", row.get("algorithm_id", "Model")),
                row.get("primary_metric", primary_metric),
                f"{sc:.4f}" if isinstance(sc, (int, float)) else "N/A",
                row.get("fit_time_sec", "N/A"),
            ])
        sections.append({"heading": "Cross-Validation Model Leaderboard", "table": tbl_rows})

    fi = explainability.get("feature_importances") or {}
    if isinstance(fi, dict) and fi:
        fi_rows = [["Feature", "Importance"]]
        for k, v in sorted(fi.items(), key=lambda kv: abs(float(kv[1])), reverse=True)[:15]:
            fi_rows.append([k, f"{float(v):.4f}"])
        sections.append({"heading": "Top Feature Attributions", "table": fi_rows})

    if clean_fmt == "json":
        payload = json.dumps(
            {
                "dataset": dataset_name,
                "metadata": meta,
                "profile": profile,
                "training": training,
                "evaluation": evaluation,
                "explainability": explainability,
                "narrative": narrative,
            },
            indent=2,
            default=str,
        ).encode("utf-8")
        return payload, "application/json", "json"

    if clean_fmt == "csv":
        headers = ["Rank", "Model", "Metric", "Score", "Dataset", "Best_Model"]
        rows = []
        for idx, row in enumerate(leaderboard or [{"model": best_model, "score": best_score}], start=1):
            rows.append([idx, row.get("model", best_model), row.get("primary_metric", primary_metric), row.get("score", "N/A"), dataset_name, best_model])
        return render_csv_bytes(headers, rows), "text/csv", "csv"

    if clean_fmt == "pdf":
        pdf_bytes = render_pdf_bytes(
            title=f"Agentix Executive Report: {dataset_name}",
            subtitle="Leakage-Free Cross-Validation & Feature Explainability Brief",
            sections=sections,
            metadata=meta,
        )
        return pdf_bytes, "application/pdf", "pdf"

    md = render_markdown_text(
        title=f"Agentix Executive Report: {dataset_name}",
        subtitle="Leakage-Free Cross-Validation & Feature Explainability Brief",
        sections=sections,
        metadata=meta,
    ).encode("utf-8")
    return md, "text/markdown; charset=utf-8", "md"
