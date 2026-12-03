"""Thread-safe PaddleOCR 3.x & PPStructureV3 inference engine with graceful CPU/arch fallbacks."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from core.paths import configure_runtime_env

logger = logging.getLogger("agentix_v2")

_OCR_LOCK = threading.Lock()
_OCR_INSTANCE: Any = None
_OCR_INIT_ERROR: Optional[str] = None
_STRUCTURE_LOCK = threading.Lock()
_STRUCTURE_INSTANCE: Any = None


def is_paddleocr_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("paddleocr") is not None and importlib.util.find_spec("paddle") is not None


_PREDICT_LOCK = threading.RLock()


def _get_ocr():
    global _OCR_INSTANCE, _OCR_INIT_ERROR
    if _OCR_INSTANCE is not None:
        return _OCR_INSTANCE
    with _OCR_LOCK:
        if _OCR_INSTANCE is not None:
            return _OCR_INSTANCE
        configure_runtime_env()
        try:
            from core.services.http_utils import sanitize_tls_and_proxy_env
            sanitize_tls_and_proxy_env()
        except Exception:
            pass
        try:
            from paddleocr import PaddleOCR

            _OCR_INSTANCE = PaddleOCR(
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                enable_mkldnn=False,
                lang="en",
            )
            _OCR_INIT_ERROR = None
        except Exception as exc:
            _OCR_INIT_ERROR = str(exc)
            logger.warning(f"PaddleOCR initialization failed: {exc}")
            return None
        return _OCR_INSTANCE


def _get_structure_engine():
    global _STRUCTURE_INSTANCE
    if _STRUCTURE_INSTANCE is not None:
        return _STRUCTURE_INSTANCE
    with _STRUCTURE_LOCK:
        if _STRUCTURE_INSTANCE is not None:
            return _STRUCTURE_INSTANCE
        configure_runtime_env()
        try:
            from paddleocr import PPStructureV3

            _STRUCTURE_INSTANCE = PPStructureV3(
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                use_formula_recognition=False,
                use_chart_recognition=False,
                use_seal_recognition=False,
                enable_mkldnn=False,
                lang="en",
            )
        except Exception as exc:
            logger.debug(f"PPStructureV3 unavailable, using core PaddleOCR text engine: {exc}")
            return None
        return _STRUCTURE_INSTANCE


def _parse_ocr_result(results: List[Any]) -> Dict[str, Any]:
    lines: List[Dict[str, Any]] = []
    texts: List[str] = []
    scores: List[float] = []

    for res in results:
        if hasattr(res, "get"):
            rec_texts = res.get("rec_texts")
            if rec_texts is None:
                rec_texts = []
            rec_scores = res.get("rec_scores")
            if rec_scores is None:
                rec_scores = []
            rec_boxes = res.get("rec_boxes")
            if rec_boxes is None:
                rec_boxes = []
            for idx, txt in enumerate(rec_texts):
                clean = str(txt or "").strip()
                if not clean:
                    continue
                conf = float(rec_scores[idx]) if idx < len(rec_scores) else 0.0
                box = None
                if idx < len(rec_boxes):
                    b = rec_boxes[idx]
                    box = b.tolist() if hasattr(b, "tolist") else b
                lines.append({"text": clean, "confidence": round(conf, 4), "bbox": box})
                texts.append(clean)
                scores.append(conf)
        elif isinstance(res, list):
            for entry in res:
                if isinstance(entry, (list, tuple)) and len(entry) >= 2 and isinstance(entry[1], (list, tuple)):
                    clean = str(entry[1][0] or "").strip()
                    conf = float(entry[1][1]) if len(entry[1]) > 1 else 0.0
                    if clean:
                        lines.append({"text": clean, "confidence": round(conf, 4), "bbox": entry[0]})
                        texts.append(clean)
                        scores.append(conf)

    avg_conf = round(sum(scores) / len(scores), 4) if scores else 0.0
    return {
        "lines": lines,
        "full_text": "\n".join(texts).strip(),
        "avg_confidence": avg_conf,
    }


def extract_image_text(image_path: Union[str, Path]) -> Dict[str, Any]:
    """Run PaddleOCR recognition on an image file and return structured lines + confidence."""
    path_str = str(image_path)
    warnings: List[str] = []

    if not is_paddleocr_available():
        return {
            "ok": False,
            "engine": "unavailable",
            "lines": [],
            "full_text": "",
            "avg_confidence": 0.0,
            "warnings": ["PaddleOCR is not installed on this platform/architecture."],
        }

    engine = _get_ocr()
    if engine is None:
        return {
            "ok": False,
            "engine": "unavailable",
            "lines": [],
            "full_text": "",
            "avg_confidence": 0.0,
            "warnings": [f"PaddleOCR runtime failed to initialize: {_OCR_INIT_ERROR or 'unknown error'}"],
        }

    try:
        with _PREDICT_LOCK:  # Paddle predictors are not thread-safe (chat + ingestion share one)
            raw_results = list(engine.predict(path_str))
        parsed = _parse_ocr_result(raw_results)
        if not parsed["full_text"]:
            warnings.append("No legible text detected in image.")
        elif parsed["avg_confidence"] < 0.65:
            warnings.append(
                f"Low average OCR confidence ({parsed['avg_confidence']:.2f}); verify extracted values manually."
            )
        return {
            "ok": True,
            "engine": "PaddleOCR",
            "lines": parsed["lines"],
            "full_text": parsed["full_text"],
            "avg_confidence": parsed["avg_confidence"],
            "warnings": warnings,
        }
    except Exception as exc:
        logger.warning(f"PaddleOCR prediction failed for {path_str}: {exc}")
        return {
            "ok": False,
            "engine": "PaddleOCR",
            "lines": [],
            "full_text": "",
            "avg_confidence": 0.0,
            "warnings": [f"OCR processing error: {exc}"],
        }


def extract_image_with_tables(image_path: Union[str, Path], enable_structure: bool = True) -> Dict[str, Any]:
    """Extract text and optional table structures from a document page image."""
    base = extract_image_text(image_path)
    tables: List[Dict[str, Any]] = []
    if enable_structure and is_paddleocr_available():
        struct_eng = _get_structure_engine()
        if struct_eng is not None:
            try:
                with _PREDICT_LOCK:
                    struct_res = list(struct_eng.predict(str(image_path)))
                for item in struct_res:
                    parsing = item.get("table_res_list") if hasattr(item, "get") else None
                    if parsing:
                        for t_idx, tbl in enumerate(parsing):
                            html = tbl.get("pred_html") if isinstance(tbl, dict) else getattr(tbl, "pred_html", None)
                            if html:
                                tables.append({"index": t_idx, "html": html})
            except Exception as exc:
                logger.debug(f"PPStructureV3 table extraction fallback to text-only: {exc}")
    base["tables"] = tables
    return base
