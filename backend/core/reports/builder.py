"""One source of truth for what a pipeline run's report says.

Every surface that shows results (the /automl leaderboard, the XAI view, the
ReportAgent stage and the PDF/Markdown/JSON/CSV export) builds from the helpers
here, so they cannot drift apart again. Earlier the training stage stored
``primary_metric_value``/``algorithm_name`` while the exporter read
``score``/``model``: every exported score printed as "N/A" and the CSV listed
the winning model on every row.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

LOWER_IS_BETTER = {"mae", "mse", "rmse", "mape", "davies_bouldin_score"}

_UPLOAD_PREFIX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_", re.I)

ATTRIBUTION_LABELS = {
    "shap_tree": "TreeSHAP (mean absolute SHAP value)",
    "shap_linear": "LinearSHAP (mean absolute SHAP value)",
    "permutation_importance": "Permutation importance (drop in score when a feature is shuffled)",
    "model_native_tree": "Tree split importance (built into the model)",
    "model_native_linear": "Absolute model coefficients",
    "model_native": "Importance built into the model",
    "correlation": "Correlation with the target (no model trained yet)",
}

METRIC_LABELS = {
    "f1_score": "F1 (weighted)",
    "accuracy": "Accuracy",
    "roc_auc": "ROC AUC",
    "pr_auc": "PR AUC",
    "precision": "Precision (weighted)",
    "recall": "Recall (weighted)",
    "r2": "R²",
    "rmse": "RMSE",
    "mae": "MAE",
    "silhouette_score": "Silhouette",
}


def display_dataset_name(name: Optional[str]) -> str:
    """Strip the internal upload-id prefix so people see the file they uploaded."""
    if not name:
        return "dataset"
    return _UPLOAD_PREFIX.sub("", str(name))


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def metric_label(name: Optional[str]) -> str:
    return METRIC_LABELS.get((name or "").lower(), (name or "score").replace("_", " "))


def attribution_label(method: Optional[str], model_name: Optional[str] = None) -> Tuple[str, str]:
    """Return (method_key, human label) for how feature importance was measured."""
    m = (method or "").strip().lower()
    if m == "model_native":
        name = (model_name or "").lower()
        if any(t in name for t in ("logistic", "linear", "ridge", "lasso", "elastic", "sgd")):
            m = "model_native_linear"
        elif any(t in name for t in ("forest", "tree", "boost", "lightgbm", "xgboost", "catboost")):
            m = "model_native_tree"
    if m in ATTRIBUTION_LABELS:
        return m, ATTRIBUTION_LABELS[m]
    return (m or "model_native"), ATTRIBUTION_LABELS["model_native"]


def normalize_leaderboard(entries: Iterable[Dict[str, Any]], primary_metric: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return candidates in one schema, ranked by cross-validated score.

    Accepts both shapes that exist in stored runs (engine shape with
    ``algorithm_name``/``primary_metric_value``/``metrics`` and the older
    API shape with ``model``/``score``). Ranking uses the CV mean on the
    training split; the hold-out score breaks ties and is the fallback for
    runs stored before CV was recorded. Failed candidates go last.
    """
    rows: List[Dict[str, Any]] = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        metrics = e.get("metrics") if isinstance(e.get("metrics"), dict) else {}
        flat = {k: v for k, v in e.items() if k not in ("metrics", "feature_importances")}
        metric = e.get("primary_metric_name") or e.get("primary_metric") or primary_metric or "score"
        holdout = _num(e.get("primary_metric_value", e.get("score")))
        status = e.get("status") or ("success" if holdout is not None else "failed")
        rows.append({
            "model": e.get("algorithm_name") or e.get("model") or e.get("algorithm_id") or "Model",
            "algorithm_id": e.get("algorithm_id"),
            "tier": e.get("tier"),
            "is_baseline": bool(e.get("is_baseline", False)),
            "status": status,
            "error_message": e.get("error_message"),
            "primary_metric": metric,
            "primary_metric_label": metric_label(metric),
            "score": holdout,
            "cv_mean": _num(e.get("cv_mean")),
            "cv_std": _num(e.get("cv_std")),
            "fit_time_sec": _num(e.get("fit_time_sec")),
            **{k: v for k, v in metrics.items()},
            **{k: v for k, v in flat.items() if k in ("accuracy", "f1_score", "roc_auc", "pr_auc", "r2", "rmse", "mae", "confusion_matrix", "class_labels", "n_samples")},
            "feature_importances": e.get("feature_importances") or {},
        })

    def key(r: Dict[str, Any]):
        ok = r["status"] == "success" and (r["cv_mean"] is not None or r["score"] is not None)
        lower = (r["primary_metric"] or "").lower() in LOWER_IS_BETTER
        primary = r["cv_mean"] if r["cv_mean"] is not None else r["score"]
        secondary = r["score"] if r["score"] is not None else primary
        sign = 1 if lower else -1
        return (0 if ok else 1, sign * (primary if primary is not None else 0.0), sign * (secondary if secondary is not None else 0.0))

    rows.sort(key=key)
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
        r["is_best"] = i == 1 and r["status"] == "success"
    return rows


def group_importances(importances: Dict[str, Any], raw_columns: Optional[Iterable[str]]) -> List[Dict[str, Any]]:
    """Fold encoded features (``Contract_Two year``) back into their source column.

    The share of a source column is the sum of its encoded parts; the parts are
    kept so the UI can show which levels matter. Without known raw columns the
    features are returned one per row.
    """
    cleaned = {str(k): abs(_num(v) or 0.0) for k, v in (importances or {}).items()}
    cleaned = {k: v for k, v in cleaned.items() if v > 0}
    total = sum(cleaned.values())
    if total <= 0:
        return []
    raws = sorted({str(c) for c in (raw_columns or [])}, key=len, reverse=True)
    groups: Dict[str, Dict[str, Any]] = {}
    for feat, val in cleaned.items():
        owner = feat
        for c in raws:
            if feat == c or feat.startswith(c + "_"):
                owner = c
                break
        g = groups.setdefault(owner, {"feature": owner, "share": 0.0, "parts": []})
        g["share"] += val / total
        if feat != owner:
            g["parts"].append({"level": feat[len(owner) + 1:], "share": round(val / total, 4)})
    out = sorted(groups.values(), key=lambda g: g["share"], reverse=True)
    for g in out:
        g["share"] = round(g["share"], 4)
        g["parts"].sort(key=lambda p: p["share"], reverse=True)
    return out


def _fmt(v: Any, digits: int = 4) -> str:
    f = _num(v)
    if f is None:
        return "n/a"
    if abs(f) >= 100:  # errors in the target's own units (RMSE, MAE) read better short
        return f"{f:,.1f}"
    return f"{f:.{digits}f}"


def _plural(n: Any, word: str) -> str:
    n = int(n or 0)
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def _pct(v: Any) -> str:
    f = _num(v)
    return "n/a" if f is None else f"{100 * f:.1f}%"


def build_report_context(
    dataset_name: str,
    profiling: Optional[Dict[str, Any]] = None,
    parser: Optional[Dict[str, Any]] = None,
    cleaning: Optional[Dict[str, Any]] = None,
    training: Optional[Dict[str, Any]] = None,
    evaluation: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Collect every fact the report states, each taken from a stored stage result."""
    profiling = profiling or {}
    parser = parser or {}
    cleaning = cleaning or {}
    training = training or {}
    evaluation = evaluation or {}

    working = parser.get("ml_working_set") or {}
    rows = profiling.get("rows") or parser.get("rows")
    cols = profiling.get("cols") or parser.get("cols")
    metric = training.get("primary_metric") or evaluation.get("primary_metric")
    leaderboard = normalize_leaderboard(training.get("leaderboard") or [], metric)
    best = next((r for r in leaderboard if r.get("is_best")), None)
    best_name = (best or {}).get("model") or training.get("best_model")
    method, method_label = attribution_label(training.get("attribution_method"), best_name)
    grouped = group_importances(training.get("feature_importances") or {}, training.get("raw_columns"))
    problem = training.get("problem_type") or evaluation.get("problem_type")

    if not evaluation and best:
        # No EvaluationAgent stage (AutoML page run): the winner's own hold-out metrics.
        evaluation = {k: v for k, v in best.items() if k in ("accuracy", "f1_score", "roc_auc", "pr_auc", "precision", "recall", "r2", "rmse", "mae", "n_samples", "confusion_matrix", "class_labels")}
    holdout: Dict[str, Any] = {}
    for k in ("accuracy", "f1_score", "roc_auc", "pr_auc", "precision", "recall", "r2", "rmse", "mae", "n_samples", "confusion_matrix", "class_labels"):
        if evaluation.get(k) is not None:
            holdout[k] = evaluation[k]

    baseline_rate = None
    cm = holdout.get("confusion_matrix")
    if isinstance(cm, list) and cm and all(isinstance(r, list) for r in cm):
        totals = [sum(r) for r in cm]
        n = sum(totals)
        if n:
            baseline_rate = max(totals) / n

    findings: List[str] = []
    if rows:
        line = f"The file has {int(rows):,} rows and {int(cols or 0)} columns"
        if profiling.get("missing") is not None:
            line += f", {_plural(profiling.get('missing'), 'missing value')} and {_plural(profiling.get('duplicates'), 'exact duplicate row')}"
        findings.append(line + ", counted on every row.")
    if working.get("sampled"):
        findings.append(
            f"Models were trained on a disclosed random sample of {int(working.get('rows') or 0):,} of "
            f"{int(working.get('source_rows') or 0):,} rows (seed 42); the counts above cover the full file."
        )
    coerced = cleaning.get("numeric_coercions") or {}
    if coerced:
        findings.append(
            "Read as numbers after cleaning: " + ", ".join(f"{c} ({v.get('blank_to_missing', 0)} blank values set to missing)" for c, v in coerced.items()) + "."
        )
    ids = cleaning.get("identifier_columns") or []
    if ids:
        findings.append("Left out of modelling as identifiers: " + ", ".join(ids) + ".")
    if best:
        cv = f"{_fmt(best.get('cv_mean'))} ± {_fmt(best.get('cv_std'))}" if best.get("cv_mean") is not None else "n/a"
        findings.append(
            f"Best of {sum(1 for r in leaderboard if r['status'] == 'success')} candidates: {best_name}, "
            f"cross-validated {metric_label(metric)} {cv} ({training.get('cv_folds') or 3}-fold, training split)."
        )
    if problem == "classification" and holdout.get("accuracy") is not None:
        line = f"On the held-out 20% it reached {_pct(holdout.get('accuracy'))} accuracy"
        if holdout.get("roc_auc") is not None:
            line += f" and ROC AUC {_fmt(holdout.get('roc_auc'), 3)}"
        if baseline_rate is not None:
            line += f"; always predicting the most common class would score {_pct(baseline_rate)}"
        findings.append(line + ".")
    elif problem == "regression" and holdout.get("r2") is not None:
        findings.append(f"On the held-out 20% it reached R² {_fmt(holdout.get('r2'), 3)}, RMSE {_fmt(holdout.get('rmse'))}, MAE {_fmt(holdout.get('mae'))}.")
    if grouped:
        top = ", ".join(f"{g['feature']} ({_pct(g['share'])})" for g in grouped[:3])
        findings.append(f"Largest drivers by {method_label.split(' (')[0]}: {top}.")

    limitations = [
        "Importance shows what the model relies on, not cause and effect.",
        "Scores come from one train/test split and 3-fold cross-validation; no confidence intervals are reported.",
    ]
    if working.get("sampled"):
        limitations.append("Model metrics describe the sample, not every row.")

    return {
        "dataset_name": dataset_name,
        "display_name": display_dataset_name(dataset_name),
        "rows": rows,
        "cols": cols,
        "missing": profiling.get("missing"),
        "duplicates": profiling.get("duplicates"),
        "outliers": profiling.get("outliers"),
        "working_set": working,
        "target": training.get("target"),
        "problem_type": problem,
        "primary_metric": metric,
        "primary_metric_label": metric_label(metric),
        "best_model": best_name,
        "best": best,
        "holdout": holdout,
        "baseline_rate": baseline_rate,
        "leaderboard": leaderboard,
        "attribution_method": method,
        "attribution_label": method_label,
        "importance_groups": grouped,
        "cleaning": {"numeric_coercions": coerced, "identifier_columns": ids, "imputation": cleaning.get("imputation") or {}},
        "findings": findings,
        "limitations": limitations,
        "formats": ["pdf", "md", "json", "csv"],
    }


def report_sections(ctx: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Metadata table and sections shared by the PDF and Markdown renderers."""
    best = ctx.get("best") or {}
    meta = {
        "File": ctx["display_name"],
        "Rows × columns": f"{int(ctx['rows'] or 0):,} × {int(ctx['cols'] or 0)}",
        "Target": ctx.get("target") or "n/a",
        "Task": (ctx.get("problem_type") or "n/a").title(),
        "Best model": ctx.get("best_model") or "n/a",
        f"CV {ctx['primary_metric_label']}": (f"{_fmt(best.get('cv_mean'))} ± {_fmt(best.get('cv_std'))}" if best.get("cv_mean") is not None else "n/a"),
        "Importance method": ctx.get("attribution_label"),
    }
    sections: List[Dict[str, Any]] = [{"heading": "Summary", "body": "\n\n".join(ctx.get("findings") or ["No completed pipeline results were found for this file."])}]

    lb = ctx.get("leaderboard") or []
    if lb:
        table = [["Rank", "Model", f"CV {ctx['primary_metric_label']}", "Hold-out", "Fit time (s)", "Status"]]
        for r in lb[:12]:
            cv = f"{_fmt(r['cv_mean'])} ± {_fmt(r['cv_std'])}" if r.get("cv_mean") is not None else "n/a"
            table.append([r["rank"], r["model"], cv, _fmt(r.get("score")), _fmt(r.get("fit_time_sec"), 2), "best" if r.get("is_best") else r.get("status")])
        sections.append({"heading": "Models compared", "body": "Ranked by cross-validated score on the training split. Hold-out is the untouched 20% test split.", "table": table})

    hold = ctx.get("holdout") or {}
    if hold:
        keys = [k for k in ("accuracy", "f1_score", "precision", "recall", "roc_auc", "pr_auc", "r2", "rmse", "mae") if hold.get(k) is not None]
        if keys:
            table = [["Metric", "Value"]] + [[metric_label(k), _fmt(hold[k])] for k in keys]
            if ctx.get("baseline_rate") is not None:
                table.append(["Most-common-class baseline", _fmt(ctx["baseline_rate"])])
            sections.append({"heading": f"Hold-out results: {ctx.get('best_model')}", "table": table})
        cm, labels = hold.get("confusion_matrix"), hold.get("class_labels")
        if isinstance(cm, list) and isinstance(labels, list) and len(cm) == len(labels) and len(labels) <= 10:
            table = [["Actual \\ Predicted"] + [str(l) for l in labels]] + [[str(labels[i])] + [int(v) for v in row] for i, row in enumerate(cm)]
            sections.append({"heading": "Confusion matrix (hold-out)", "table": table})

    groups = ctx.get("importance_groups") or []
    if groups:
        table = [["Column", "Share", "Most influential levels"]]
        for g in groups[:12]:
            parts = ", ".join(f"{p['level']} {_pct(p['share'])}" for p in g["parts"][:3]) or "-"
            table.append([g["feature"], _pct(g["share"]), parts])
        sections.append({"heading": "What drives the prediction", "body": f"Method: {ctx.get('attribution_label')}. Shares add up to 100% across the features shown.", "table": table})

    clean = ctx.get("cleaning") or {}
    imp = clean.get("imputation") or {}
    if imp:
        table = [["Column", "Missing filled", "Method", "Why"]] + [[c, v.get("filled", 0), v.get("method"), v.get("reason", "")] for c, v in list(imp.items())[:20]]
        sections.append({"heading": "Missing values", "body": "Shown for the exploratory view. The model's own imputer is fitted on the training split only.", "table": table})

    sections.append({"heading": "Limits", "body": "\n\n".join(ctx.get("limitations") or [])})
    return meta, sections


def leaderboard_csv_rows(ctx: Dict[str, Any]) -> Tuple[List[str], List[List[Any]]]:
    headers = ["rank", "model", "algorithm_id", "metric", "cv_mean", "cv_std", "holdout_score", "fit_time_sec", "status", "is_best", "file"]
    rows = []
    for r in ctx.get("leaderboard") or []:
        rows.append([r["rank"], r["model"], r.get("algorithm_id") or "", r.get("primary_metric") or "", r.get("cv_mean"), r.get("cv_std"), r.get("score"), r.get("fit_time_sec"), r.get("status"), r.get("is_best"), ctx["display_name"]])
    return headers, rows
