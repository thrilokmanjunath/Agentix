import asyncio
import json
import logging
import math
import os
import re
import shutil
import threading
import time
from datetime import datetime
from typing import Optional, Any, Dict, List, Tuple

from fastapi import APIRouter, HTTPException, BackgroundTasks, Depends, File, Form, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.schemas.api_schemas import (
    DatasetRequest, ChatRequest, BaseResponse, PredictRequest,
    ConversationCreateRequest, ConversationRenameRequest,
    AutoMLRunRequest, AIConfigUpdateRequest, AIModelDiscoveryRequest
)
from core.services.data_service import data_service
from core.orchestrator import PipelineOrchestrator
from core.context import current_user_id, current_user_role
from core.repositories.database import SessionLocal
from core.models.models import (
    WorkflowRun, PipelineStage, Dataset, User, Conversation, ChatMessage,
    ChatAttachment, DocumentRecord, DocumentChunk
)
from core.hardware.detector import HardwareDetector
from core.hardware.models import ModelRegistry
from core.engines.execution import ExecutionEngine
from core.services.llm_service import generate as llm_generate, LLMUnavailableError
from core.guardrails.engine import guardrail_engine
from core.prompts.registry import prompt_registry
from core.rag.retriever import rag_retriever
from core.cache.llm_cache import llm_cache
from core.services.model_router import model_router
from core.evaluations.evaluator import ai_evaluator
from core.telemetry import GenAISpanContext
from core.mcp.registry import mcp_registry, ToolRiskTier
from core.auth import set_user_context, get_current_user, get_current_admin, is_admin_role, require_permission, PLACEHOLDER_USER_IDS
from core.auth.rbac import Permission, get_user_permissions
from core.paths import get_data_root, get_temp_uploads_dir

logger = logging.getLogger("agentix_v2")
router = APIRouter()
# Orchestrators are created per request: a module-level instance shared one
# SQLAlchemy Session across request threads and background tasks.


# ---------------------------------------------------------------------------
# Shared helpers: pull real, persisted pipeline results out of the DB instead
# of fabricating data. A dataset can have multiple WorkflowRuns (reprocessed,
# retried); we always read the most recent one.
# ---------------------------------------------------------------------------

def _latest_dataset_and_run(db: Session, dataset_name: str, user_id: Optional[str] = None, allow_admin: Optional[bool] = None):
    uid = user_id or current_user_id.get() or "guest_user"
    admin_allowed = allow_admin if allow_admin is not None else is_admin_role(current_user_role.get())
    query = db.query(Dataset).filter_by(name=dataset_name)
    if admin_allowed:
        dataset = query.order_by(Dataset.created_at.desc()).first()
    elif uid and uid not in ("guest_user", "default", "default-user"):
        dataset = query.filter_by(owner_id=uid).order_by(Dataset.created_at.desc()).first()
    else:
        dataset = query.filter(Dataset.owner_id.in_(["guest_user", "default", "default-user"])).order_by(Dataset.created_at.desc()).first()

    if not dataset:
        return None, None
    run = (
        db.query(WorkflowRun)
        .filter_by(dataset_id=dataset.id)
        .order_by(WorkflowRun.created_at.desc())
        .first()
    )
    return dataset, run


def _validate_provider_url_or_400(provider: str, base_url: Optional[str]) -> None:
    if not base_url:
        return
    from core.services.llm_service import _validate_local_endpoint, _validate_external_endpoint
    prov = (provider or "").strip().lower()
    try:
        if prov in ("ollama", "lm_studio", "local"):
            _validate_local_endpoint(base_url.strip())
        else:
            _validate_external_endpoint(base_url.strip())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid provider endpoint URL: {exc}")


def _stage_result(db: Session, run_id: str, agent_name: str) -> Optional[Dict[str, Any]]:
    if not run_id:
        return None
    stage = (
        db.query(PipelineStage)
        .filter_by(run_id=run_id, agent_name=agent_name, status="completed")
        .first()
    )
    if not stage or not stage.output_data:
        return None
    payload = json.loads(stage.output_data)
    return payload.get("result", payload)


@router.post("/profile", response_model=BaseResponse)
def profile_endpoint(
    req: DatasetRequest,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    # Bug fix: this endpoint used to unconditionally call orchestrator.start_pipeline()
    # + re-run ProfilingAgent live against data_service's in-memory dict, every time it
    # was hit. Two real problems resulted: (1) data_service is keyed only by dataset_name,
    # so once the full pipeline had run past Profiling (Cleaning/FeatureEngineering
    # overwrite the same key), a live re-profile after that point returned stats for the
    # *transformed* data (e.g. one-hot-encoded column count, post-imputation zero missing)
    # rather than the raw upload — while still being displayed as the dataset's raw
    # Overview. (2) start_pipeline() created a brand new WorkflowRun with no dataset_id
    # every single call, which was never marked completed/failed — the source of the
    # orphaned WorkflowRun rows stuck at status="started" found in the database.
    # Fix: prefer the already-persisted ProfilingAgent result from the dataset's latest
    # completed run (same pattern as /eda, /xai, /insights below), and only fall back to
    # a live single-stage profile when no pipeline has been run for this dataset yet.
    db = SessionLocal()
    try:
        ds, run = _latest_dataset_and_run(db, req.dataset_name)
        persisted = _stage_result(db, run.id if run else None, "ProfilingAgent")
        if persisted is not None:
            return BaseResponse(status="success", message="OK", data=persisted)
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")
    finally:
        db.close()

    user_id = current_user.id
    try:
        from core.agents.profiling_agent import ProfilingAgent, ProfilingInput

        orchestrator = PipelineOrchestrator()
        run_id = orchestrator.start_pipeline(user_id=user_id)
        agent = ProfilingAgent()
        input_data = ProfilingInput(dataset_name=req.dataset_name, user_id=user_id)
        engine = ExecutionEngine.get_optimal_engine(dataset_size_mb=0.0)
        output = orchestrator.execute_stage(run_id, agent, input_data, engine)
        return BaseResponse(status="success", message="OK", data=output)
    except Exception as e:
        logger.error(f"Error in profile: {str(e)}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


# `/clean` and `/feature-engineering` used to be no-op stubs that claimed
# "success" without doing anything. Real cleaning/feature-engineering already
# runs as part of the full 9-stage pipeline (`POST /start-workflow`); these
# standalone endpoints have no frontend caller and would need their own
# parquet/session bookkeeping to run a single stage in isolation safely, so
# rather than fake success we say plainly that they're not available.
@router.post("/clean", response_model=BaseResponse)
def clean_endpoint(req: DatasetRequest):
    raise HTTPException(
        status_code=501,
        detail="Standalone cleaning is not available; cleaning runs automatically as part of the full pipeline (start-workflow).",
    )


@router.post("/feature-engineering", response_model=BaseResponse)
def fe_endpoint(req: DatasetRequest):
    raise HTTPException(
        status_code=501,
        detail="Standalone feature engineering is not available; it runs automatically as part of the full pipeline (start-workflow).",
    )


@router.get("/eda", response_model=BaseResponse)
def eda_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    db = SessionLocal()
    try:
        _, run = _latest_dataset_and_run(db, dataset_name)
        result = _stage_result(db, run.id if run else None, "EDAAgent")
        if result is None:
            return BaseResponse(status="success", message="No completed EDA run found for this dataset.", data=None)
        return BaseResponse(status="success", message="OK", data=result)
    finally:
        db.close()


def _leaderboard_from_stages(db: Session, run_id: Optional[str], dataset_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
    training = _stage_result(db, run_id, "TrainingAgent")
    evaluation = _stage_result(db, run_id, "EvaluationAgent")

    ds_info = data_service.get_dataset(dataset_name) if dataset_name else None

    if training is None and not ds_info:
        return None

    # Merge info from DB stage or in-memory data_service
    problem_type = (training or {}).get("problem_type") or (ds_info or {}).get("problem_type")
    target = (training or {}).get("target") or (ds_info or {}).get("target_column")
    best_model = (training or {}).get("best_model") or (training or {}).get("model_type") or (ds_info or {}).get("best_model")
    best_score = (training or {}).get("best_score") or (ds_info or {}).get("best_score")
    primary_metric = (training or {}).get("primary_metric") or (ds_info or {}).get("primary_metric")
    stored_leaderboard = (training or {}).get("leaderboard") or (ds_info or {}).get("leaderboard")
    rec_candidates = (training or {}).get("recommended_candidates") or (ds_info or {}).get("recommended_candidates") or []
    feature_importances = (training or {}).get("feature_importances") or (ds_info or {}).get("feature_importances") or {}

    if stored_leaderboard and isinstance(stored_leaderboard, list) and len(stored_leaderboard) > 0:
        leaderboard_rows = []
        for idx, entry in enumerate(stored_leaderboard):
            metrics = entry.get("metrics", {})
            row = {
                "rank": idx + 1,
                "model": entry.get("algorithm_name", entry.get("algorithm_id")),
                "algorithm_id": entry.get("algorithm_id"),
                "tier": entry.get("tier"),
                "is_best": entry.get("is_best", False),
                "is_baseline": entry.get("is_baseline", False),
                "score": entry.get("primary_metric_value"),
                "primary_metric": entry.get("primary_metric_name"),
                "fit_time_sec": entry.get("fit_time_sec"),
                **metrics,
                "feature_importances": entry.get("feature_importances") or feature_importances,
            }
            leaderboard_rows.append(row)

        return {
            "problem_type": problem_type,
            "target": target,
            "best_model": best_model,
            "best_score": best_score,
            "primary_metric": primary_metric,
            "leaderboard": leaderboard_rows,
            "recommended_candidates": rec_candidates,
            "feature_importances": feature_importances,
        }

    # Fallback for single model legacy runs
    metrics = evaluation or {}
    if problem_type == "regression":
        score = metrics.get("r2")
    else:
        score = metrics.get("accuracy")

    leaderboard_row = {
        "model": (training or {}).get("model_type", (training or {}).get("model_id", "Model")),
        "score": score,
        **metrics,
        "feature_importances": feature_importances,
    }

    return {
        "problem_type": problem_type,
        "target": target,
        "best_model": best_model,
        "leaderboard": [leaderboard_row],
    }


@router.get("/algorithms", response_model=BaseResponse)
def list_algorithms_endpoint(task_type: Optional[str] = None):
    """
    Returns the Agentix Algorithm Registry catalog.
    Can be filtered by task_type (classification, regression, clustering, dimensionality_reduction, time_series).
    """
    from core.automl.registry import algorithm_registry
    from core.automl.types import TaskType

    if task_type:
        try:
            tt = TaskType(task_type.lower())
            algos = algorithm_registry.list_by_task(tt)
        except Exception:
            raise HTTPException(status_code=400, detail=f"Invalid task_type: '{task_type}'. Valid values: {[t.value for t in TaskType]}")
    else:
        algos = algorithm_registry.list_all()

    catalog = [a.model_dump() for a in algos]
    return BaseResponse(
        status="success",
        message=f"Retrieved {len(catalog)} algorithms from Agentix Algorithm Registry",
        data={"algorithms": catalog, "total": len(catalog)},
    )


@router.post("/automl/run", response_model=BaseResponse)
def run_automl_endpoint(req: AutoMLRunRequest, current_user: User = Depends(set_user_context)):
    """
    Triggers an intelligent multi-candidate AutoML exploration run with CV, SHAP, and saved model artifact.
    """
    db = SessionLocal()
    try:
        dataset, run = _latest_dataset_and_run(db, req.dataset_name, user_id=getattr(current_user, "id", None))
        dataset_info = data_service.get_dataset(req.dataset_name) or {}
        parquet_path = dataset_info.get("parquet_path")
        if parquet_path and not os.path.exists(parquet_path):
            parquet_path = None

        if not parquet_path and dataset:
            cand_pq = getattr(dataset, "parquet_path", None)
            cand_fp = getattr(dataset, "filepath", None)
            if cand_pq and os.path.exists(cand_pq):
                parquet_path = cand_pq
            elif cand_fp and os.path.exists(f"{cand_fp}.parquet"):
                parquet_path = f"{cand_fp}.parquet"
            elif cand_fp and os.path.exists(cand_fp):
                parquet_path = cand_fp

        if not parquet_path or not os.path.exists(parquet_path):
            raise HTTPException(
                status_code=404,
                detail=f"Dataset '{req.dataset_name}' data files not found. Please upload and parse the dataset first.",
            )

        import tempfile
        import pandas as pd
        from core.automl.engine import automl_engine
        from core.engines.columnar import ml_max_rows, parquet_shape, sample_parquet

        working_pq = dataset_info.get("ml_working_path")
        if working_pq and os.path.exists(working_pq):
            df = pd.read_parquet(working_pq)
        elif parquet_path.endswith(".parquet"):
            num_rows, _ = parquet_shape(parquet_path)
            cap = ml_max_rows()
            if num_rows > cap:
                with tempfile.TemporaryDirectory() as tmp_ml_dir:
                    sampled_pq = os.path.join(tmp_ml_dir, "automl_sample.parquet")
                    sample_parquet(parquet_path, sampled_pq, cap)
                    df = pd.read_parquet(sampled_pq)
            else:
                df = pd.read_parquet(parquet_path)
        else:
            df = pd.read_csv(parquet_path, nrows=ml_max_rows())

        target = req.target_column or (getattr(dataset, "target_column", None) if dataset else None) or dataset_info.get("target_column")

        summary = automl_engine.run_automl(
            df=df,
            target_column=target,
            dataset_name=req.dataset_name,
            explicit_task=req.task_type,
            selected_algorithm_ids=req.selected_algorithms,
            max_candidates=req.max_candidates or 5,
        )

        leaderboard_data = [m.model_dump() for m in summary.leaderboard]
        recommended_candidates = [c.model_dump() for c in summary.recommended_candidates]

        if dataset:
            dataset.target_column = summary.target_column or target
            dataset.problem_type = summary.task_type.value
            if summary.model_artifact_path:
                dataset.model_artifact_path = summary.model_artifact_path
            if summary.y_test is not None:
                dataset.y_test_json = json.dumps(summary.y_test, default=str)
            if summary.y_pred is not None:
                dataset.y_pred_json = json.dumps(summary.y_pred, default=str)

        training_payload = {
            "model_type": summary.best_model,
            "best_model": summary.best_model,
            "best_algorithm_id": summary.best_algorithm_id,
            "best_score": summary.best_score,
            "primary_metric": summary.primary_metric,
            "problem_type": summary.task_type.value,
            "target": summary.target_column,
            "features": summary.features,
            "cv_folds": summary.cv_folds,
            "attribution_method": summary.attribution_method,
            "model_artifact_path": summary.model_artifact_path,
            "feature_importances": summary.best_feature_importances or {},
            "leaderboard": leaderboard_data,
            "recommended_candidates": recommended_candidates,
            "metrics": summary.leaderboard[0].metrics if summary.leaderboard else {},
        }
        if run:
            for stage_name, output_obj in [("TrainingAgent", training_payload), ("EvaluationAgent", leaderboard_data[0].get("metrics", {}) if leaderboard_data else {})]:
                st = db.query(PipelineStage).filter_by(run_id=run.id, agent_name=stage_name).first()
                if st:
                    st.output_data = json.dumps(output_obj, default=str)
                    st.status = "completed"
                else:
                    db.add(
                        PipelineStage(
                            run_id=run.id,
                            agent_name=stage_name,
                            step_order=6 if stage_name == "TrainingAgent" else 7,
                            status="completed",
                            output_data=json.dumps(output_obj, default=str),
                        )
                    )
        db.commit()

        data_service.store_dataset(
            req.dataset_name,
            {
                **dataset_info,
                "problem_type": summary.task_type.value,
                "target_column": summary.target_column,
                "y_test": summary.y_test,
                "y_pred": summary.y_pred,
                "automl_summary": summary.model_dump(),
                "leaderboard": leaderboard_data,
                "recommended_candidates": recommended_candidates,
                "feature_importances": summary.best_feature_importances or {},
                "attribution_method": summary.attribution_method,
                "model_artifact_path": summary.model_artifact_path,
                "best_model": summary.best_model,
                "best_score": summary.best_score,
                "primary_metric": summary.primary_metric,
            },
            change_summary="AutoML Multi-Candidate Training Complete via API",
        )

        return BaseResponse(
            status="success",
            message=f"AutoML run completed across {len(leaderboard_data)} candidates. Best: {summary.best_model}",
            data=summary.model_dump(),
        )
    finally:
        db.close()


@router.post("/predict", response_model=BaseResponse)
def predict_endpoint(req: PredictRequest, current_user: User = Depends(set_user_context)):
    """Execute real inference on input rows using saved model artifact, or return trained schema."""
    import joblib
    from core.automl.preprocessing import LeakFreePreprocessor
    from core.paths import get_automl_models_dir, is_safe_subpath
    from pathlib import Path as _Path

    dataset_name = getattr(req, "dataset_name", None)
    db = SessionLocal()
    try:
        dataset, run = _latest_dataset_and_run(db, dataset_name) if dataset_name else (None, None)
        ds_info = data_service.get_dataset(dataset_name) or {} if dataset_name else {}
        artifact_path = (getattr(dataset, "model_artifact_path", None) if dataset else None) or ds_info.get("model_artifact_path")

        input_rows = req.rows if req.rows else ([req.features] if req.features else None)
        if input_rows:
            import numpy as np
            if not artifact_path:
                raise HTTPException(status_code=404, detail="No trained model artifact found for this dataset. Run AutoML first.")
            resolved = _Path(artifact_path).resolve()
            if not is_safe_subpath(get_automl_models_dir(), resolved) or not resolved.exists():
                raise HTTPException(status_code=404, detail="Saved model artifact unavailable on disk.")
            artifact = joblib.load(resolved)
            model = artifact["model"]
            X_in = LeakFreePreprocessor.transform_inference_rows(input_rows, artifact)
            raw_preds = model.predict(X_in)

            target_scaler = artifact.get("target_scaler")
            label_encoder = artifact.get("label_encoder")
            task_type = artifact.get("task_type")
            preds_out: List[Any] = []
            if task_type == "regression" and artifact.get("best_algorithm_id") == "sgd_regressor" and target_scaler is not None:
                raw_preds = target_scaler.inverse_transform(np.asarray(raw_preds).reshape(-1, 1)).ravel()
            if task_type == "classification" and label_encoder is not None:
                try:
                    preds_out = [str(v) for v in label_encoder.inverse_transform(np.asarray(raw_preds, dtype=int))]
                except Exception:
                    preds_out = [v.item() if hasattr(v, "item") else v for v in raw_preds]
            else:
                preds_out = [round(float(v), 4) if isinstance(v, (float, np.floating)) else (v.item() if hasattr(v, "item") else v) for v in raw_preds]

            probabilities = None
            if hasattr(model, "predict_proba"):
                try:
                    probs = model.predict_proba(X_in)
                    classes = artifact.get("classes") or list(range(probs.shape[1]))
                    probabilities = [
                        {str(classes[i]): round(float(row_p[i]), 4) for i in range(len(classes))}
                        for row_p in probs
                    ]
                except Exception:
                    probabilities = None

            return BaseResponse(
                status="success",
                message="Prediction computed using saved AutoML artifact",
                data={
                    "dataset": dataset_name,
                    "best_model": artifact.get("best_model"),
                    "task_type": task_type,
                    "predictions": preds_out,
                    "probabilities": probabilities,
                    "raw_columns": artifact.get("raw_columns", []),
                },
            )

        data = _leaderboard_from_stages(db, run.id if run else None, dataset_name=dataset_name)
        if data is None:
            return BaseResponse(status="success", message="No trained model found for this dataset yet.", data=None)
        raw_columns: List[str] = []
        if artifact_path:
            resolved = _Path(artifact_path).resolve()
            if is_safe_subpath(get_automl_models_dir(), resolved) and resolved.exists():
                try:
                    art = joblib.load(resolved)
                    raw_columns = art.get("raw_columns", [])
                except Exception:
                    raw_columns = []
        data["model_ready"] = bool(artifact_path)
        data["feature_schema"] = raw_columns
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


@router.get("/automl", response_model=BaseResponse)
def automl_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    db = SessionLocal()
    try:
        _, run = _latest_dataset_and_run(db, dataset_name)
        data = _leaderboard_from_stages(db, run.id if run else None, dataset_name=dataset_name)
        if data is None:
            return BaseResponse(status="success", message="No trained model found for this dataset yet.", data={"leaderboard": []})
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


_LOWER_IS_BETTER_METRICS = {"mae", "mse", "rmse", "mape", "davies_bouldin_score"}


def _clean_normalized_importances(raw: Any, limit: int = 10) -> Dict[str, float]:
    """Normalize positive finite feature attribution scores into top-N descending shares."""
    if not isinstance(raw, dict):
        return {}
    cleaned: Dict[str, float] = {}
    for k, v in raw.items():
        try:
            fval = abs(float(v))
        except (TypeError, ValueError):
            continue
        if math.isfinite(fval) and fval > 0.0:
            cleaned[str(k)] = fval
    total = sum(cleaned.values())
    if total <= 0.0:
        return {}
    normalized = {k: round(v / total, 4) for k, v in cleaned.items()}
    return dict(sorted(normalized.items(), key=lambda kv: kv[1], reverse=True)[:limit])


def _classify_attribution_method(model_name: Optional[str]) -> Tuple[str, str]:
    """Return an honest (method, method_label) pair for the winning model architecture."""
    name = (model_name or "").lower()
    if any(tok in name for tok in ("histgradientboosting", "hist gradient", "knn", "nearest", "svm", "svc", "svr", "naive bayes", "gaussian", "mlp", "neural")):
        return "permutation_importance", "Permutation Feature Importance"
    if any(tok in name for tok in ("forest", "tree", "gradientboosting", "gradient boosting", "lightgbm", "xgboost", "catboost")):
        return "tree_feature_importances", "Tree Feature Importances"
    if any(tok in name for tok in ("pca", "svd", "kmeans", "k-means", "mixture", "gmm")):
        return "structural_loadings", "Structural Component Attribution"
    if any(tok in name for tok in ("ridge", "lasso", "elastic", "logistic", "linear", "sgd")):
        return "linear_model_coefficients", "Linear Model Coefficients"
    return "model_feature_importances", "Model Feature Importances"


def _resolve_xai_attribution(
    training: Optional[Dict[str, Any]],
    ds_info: Optional[Dict[str, Any]],
    eda: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Resolve real feature attributions from the winning model, attributed leaderboard surrogate, or EDA correlations."""
    best_model = (
        (training or {}).get("best_model")
        or (training or {}).get("model_type")
        or (ds_info or {}).get("best_model")
    )
    target = (training or {}).get("target") or (ds_info or {}).get("target_column")
    leaderboard = (training or {}).get("leaderboard") or (ds_info or {}).get("leaderboard") or []

    # 1. Direct attribution from the winning model (native importances, coefficients, or permutation importance)
    direct_imp = _clean_normalized_importances(
        (training or {}).get("feature_importances") or (ds_info or {}).get("feature_importances") or {}
    )
    if direct_imp:
        raw_attr_method = (training or {}).get("attribution_method") or (ds_info or {}).get("attribution_method")
        if raw_attr_method == "shap_tree":
            method, method_label = "shap_tree", "TreeSHAP (Mean |SHAP|)"
        elif raw_attr_method == "shap_linear":
            method, method_label = "shap_linear", "LinearSHAP (Mean |SHAP|)"
        else:
            method, method_label = _classify_attribution_method(best_model)
        top_drivers = list(direct_imp.keys())[:5]
        return {
            "method": method,
            "method_label": method_label,
            "model": best_model,
            "best_model": best_model,
            "target": target,
            "top_drivers": top_drivers,
            "dominant_feature": top_drivers[0],
            "importances": direct_imp,
        }

    # 2. Surrogate attribution from highest-ranked leaderboard candidate with computed importances
    attributed_candidates: List[Dict[str, Any]] = []
    for entry in leaderboard:
        if not isinstance(entry, dict):
            continue
        if entry.get("status", "success") != "success":
            continue
        imp = _clean_normalized_importances(entry.get("feature_importances"))
        if imp:
            attributed_candidates.append({**entry, "_clean_imp": imp})

    if attributed_candidates:
        def _sort_key(entry: Dict[str, Any]) -> Tuple[int, float]:
            metric_name = str(entry.get("primary_metric_name") or "").lower()
            raw_val = entry.get("primary_metric_value")
            try:
                val = float(raw_val) if raw_val is not None else 0.0
            except (TypeError, ValueError):
                val = 0.0
            is_baseline = 1 if entry.get("is_baseline") else 0
            score_key = val if metric_name in _LOWER_IS_BETTER_METRICS else -val
            return (is_baseline, score_key)

        attributed_candidates.sort(key=_sort_key)
        surrogate = attributed_candidates[0]
        surrogate_name = surrogate.get("algorithm_name") or surrogate.get("algorithm_id") or "Benchmark Surrogate"
        imp = surrogate["_clean_imp"]
        top_drivers = list(imp.keys())[:5]
        return {
            "method": "surrogate_model_attribution",
            "method_label": f"Surrogate Model Attribution ({surrogate_name})",
            "model": surrogate_name,
            "best_model": best_model,
            "target": target,
            "top_drivers": top_drivers,
            "dominant_feature": top_drivers[0],
            "importances": imp,
        }

    # 3. Statistical EDA fallback (Pearson correlation with target or multivariate association)
    corr_matrix = (eda or {}).get("correlations") or {}
    if isinstance(corr_matrix, dict) and corr_matrix:
        if target and isinstance(corr_matrix.get(target), dict):
            raw_corr = {k: v for k, v in corr_matrix[target].items() if k != target}
            imp = _clean_normalized_importances(raw_corr)
            if imp:
                top_drivers = list(imp.keys())[:5]
                return {
                    "method": "pearson_target_correlation",
                    "method_label": "Target Correlation Magnitude",
                    "model": "Statistical EDA",
                    "best_model": best_model,
                    "target": target,
                    "top_drivers": top_drivers,
                    "dominant_feature": top_drivers[0],
                    "importances": imp,
                }
        avg_corr: Dict[str, float] = {}
        for col, row in corr_matrix.items():
            if not isinstance(row, dict):
                continue
            vals = []
            for other, v in row.items():
                if other == col:
                    continue
                try:
                    fv = abs(float(v))
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv):
                    vals.append(fv)
            if vals:
                avg_corr[col] = sum(vals) / len(vals)
        imp = _clean_normalized_importances(avg_corr)
        if imp:
            top_drivers = list(imp.keys())[:5]
            return {
                "method": "multivariate_variance_association",
                "method_label": "Multivariate Feature Association",
                "model": "Statistical EDA",
                "best_model": best_model,
                "target": target,
                "top_drivers": top_drivers,
                "dominant_feature": top_drivers[0],
                "importances": imp,
            }

    return None


@router.get("/xai", response_model=BaseResponse)
def xai_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    db = SessionLocal()
    try:
        dataset, run = _latest_dataset_and_run(db, dataset_name)
        run_id = run.id if run else None
        training = _stage_result(db, run_id, "TrainingAgent")
        eda = _stage_result(db, run_id, "EDAAgent")
        if dataset and dataset.owner_id:
            current_user_id.set(dataset.owner_id)
        ds_info = data_service.get_dataset(dataset_name)

        data = _resolve_xai_attribution(training=training, ds_info=ds_info, eda=eda)

        # Fallback: compute preliminary statistical attributions directly from dataset files if not yet trained
        if data is None and dataset:
            fpath = getattr(dataset, "parquet_path", None) or getattr(dataset, "filepath", None)
            if fpath and os.path.exists(fpath):
                try:
                    import numpy as np
                    import pandas as pd
                    df = pd.read_parquet(fpath) if fpath.endswith(".parquet") else pd.read_csv(fpath)
                    target = getattr(dataset, "target_column", None)
                    numeric_df = df.select_dtypes(include=[np.number])

                    if target and target in numeric_df.columns:
                        corrs = numeric_df.corrwith(numeric_df[target]).abs().dropna()
                        corrs = corrs[corrs.index != target]
                        if not corrs.empty:
                            imp = _clean_normalized_importances(corrs.to_dict())
                            if imp:
                                top_drivers = list(imp.keys())[:5]
                                data = {
                                    "method": "preliminary_correlation",
                                    "method_label": "Preliminary Feature Correlation (Pre-Training)",
                                    "model": "Statistical EDA Baseline",
                                    "best_model": None,
                                    "target": target,
                                    "top_drivers": top_drivers,
                                    "dominant_feature": top_drivers[0],
                                    "importances": imp,
                                    "is_preliminary": True,
                                }
                    if data is None and not numeric_df.empty:
                        variances = numeric_df.var().abs().dropna()
                        if not variances.empty:
                            imp = _clean_normalized_importances(variances.to_dict())
                            if imp:
                                top_drivers = list(imp.keys())[:5]
                                data = {
                                    "method": "feature_variance_association",
                                    "method_label": "Feature Variance Distribution (Pre-Training)",
                                    "model": "Statistical EDA Baseline",
                                    "best_model": None,
                                    "target": target,
                                    "top_drivers": top_drivers,
                                    "dominant_feature": top_drivers[0],
                                    "importances": imp,
                                    "is_preliminary": True,
                                }
                except Exception as ex:
                    logger.warning(f"Failed to extract statistical feature attributions: {ex}")

        if data is None:
            return BaseResponse(status="success", message="Feature attributions are not available for this dataset yet. Run AutoML to generate model-specific drivers.", data=None)

        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


def _ollama_model_or_none() -> Optional[str]:
    provider = ExecutionEngine.select_llm_provider()
    if provider.get("provider") in ("ollama", "lm_studio"):
        return provider.get("model")
    return None


def _resolve_active_llm(
    requested_model: Optional[str] = None,
    requested_provider: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve active (provider, model) supporting local runtimes and configured cloud API keys."""
    from core.config import settings

    if requested_model or requested_provider:
        resolved = ExecutionEngine.select_llm_provider(
            requested_model=requested_model,
            requested_provider=requested_provider,
        )
        prov = resolved.get("provider")
        model = resolved.get("model")
        return (prov, model) if prov and prov != "none" and model else (None, None)

    inference_mode = (settings.AI_INFERENCE_MODE or "local").lower()
    active_prov = (settings.AI_PROVIDER or "ollama").lower()

    if active_prov in ("gemini", "openai", "anthropic", "openai_compatible") and inference_mode != "local":
        resolved = ExecutionEngine.select_llm_provider()
        prov = resolved.get("provider")
        model = resolved.get("model")
        if prov and prov != "none" and model:
            return prov, model

    local_model = _ollama_model_or_none()
    if local_model:
        return active_prov if active_prov in ("ollama", "lm_studio") else "ollama", local_model

    if inference_mode != "local" and (
        settings.GEMINI_API_KEY
        or settings.OPENAI_API_KEY
        or settings.ANTHROPIC_API_KEY
        or getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None)
    ):
        for prov_id, key_attr, model_attr in (
            ("gemini", "GEMINI_API_KEY", "GEMINI_MODEL"),
            ("openai", "OPENAI_API_KEY", "OPENAI_MODEL"),
            ("anthropic", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
            ("openai_compatible", "OPENAI_COMPATIBLE_API_KEY", "OPENAI_COMPATIBLE_MODEL"),
        ):
            if getattr(settings, key_attr, None):
                return prov_id, getattr(settings, model_attr, None) or "default"

    return None, None


@router.get("/insights", response_model=BaseResponse)
def insights_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    db = SessionLocal()
    try:
        _, run = _latest_dataset_and_run(db, dataset_name)
        eda = _stage_result(db, run.id if run else None, "EDAAgent") or {}
        training = _stage_result(db, run.id if run else None, "TrainingAgent") or {}
        evaluation = _stage_result(db, run.id if run else None, "EvaluationAgent") or {}

        if not eda and not evaluation:
            return BaseResponse(status="success", message="No completed analysis found for this dataset yet.", data=None)

        provider, model = _resolve_active_llm()
        if model and provider:
            context = {"eda_statistics": eda.get("statistics", {}), "training": training, "evaluation": evaluation}
            prompt = (
                f"You are a data analyst. Based on this real pipeline output for dataset '{dataset_name}', "
                f"write 3 short, concrete insight bullet points (no more than 20 words each), grounded only in "
                f"the numbers given, no invented statistics:\n{json.dumps(context, default=str)}"
            )
            try:
                try:
                    text = llm_generate(prompt, model, provider=provider)
                except TypeError:
                    text = llm_generate(prompt, model)
                insights = [line.strip("-* ").strip() for line in text.splitlines() if line.strip()][:5]
                return BaseResponse(status="success", message="OK", data={"insights": insights, "source": provider, "model": model})
            except LLMUnavailableError as e:
                logger.warning(f"Insights LLM call failed, falling back to rule-based: {e}")

        # Deterministic fallback grounded in real numbers, no LLM required.
        insights = []
        stats = eda.get("statistics", {})
        if stats:
            col, s = max(stats.items(), key=lambda kv: abs(kv[1].get("skew", 0)))
            insights.append(f"'{col}' is the most skewed numeric column (skew={s.get('skew'):.2f}).")
        if evaluation.get("accuracy") is not None:
            insights.append(f"The trained {training.get('model_type', 'model')} reached {evaluation['accuracy']*100:.1f}% accuracy on held-out data.")
        if evaluation.get("r2") is not None:
            insights.append(f"The trained {training.get('model_type', 'model')} reached an R² of {evaluation['r2']:.3f} on held-out data.")
        if not insights:
            insights.append("Not enough completed pipeline data yet to generate insights.")
        return BaseResponse(status="success", message="OK", data={"insights": insights, "source": "rule-based"})
    finally:
        db.close()


@router.get("/recommendations", response_model=BaseResponse)
def recommendations_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    db = SessionLocal()
    try:
        _, run = _latest_dataset_and_run(db, dataset_name)
        evaluation = _stage_result(db, run.id if run else None, "EvaluationAgent")
        cleaning = _stage_result(db, run.id if run else None, "CleaningAgent")

        if evaluation is None and cleaning is None:
            return BaseResponse(status="success", message="No completed analysis found for this dataset yet.", data=None)

        actions = []
        if cleaning and cleaning.get("imputation"):
            n_imputed = len(cleaning["imputation"])
            actions.append(f"{n_imputed} column(s) had missing values imputed; verify the imputation reasons match domain expectations.")
        if evaluation and evaluation.get("accuracy") is not None and evaluation["accuracy"] < 0.7:
            actions.append("Model accuracy is below 70% — consider adding more informative features or collecting more data.")
        if evaluation and evaluation.get("r2") is not None and evaluation["r2"] < 0.3:
            actions.append("R² is low — the current features may not explain much of the target's variance.")
        if not actions:
            actions.append("No specific issues detected from the completed pipeline run.")
        return BaseResponse(status="success", message="OK", data={"actions": actions})
    finally:
        db.close()


@router.get("/reports", response_model=BaseResponse)
def reports_endpoint(
    dataset_name: str,
    current_user: User = Depends(require_permission(Permission.DATASET_READ)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    db = SessionLocal()
    try:
        _, run = _latest_dataset_and_run(db, dataset_name)
        result = _stage_result(db, run.id if run else None, "ReportAgent")
        if result is None:
            return BaseResponse(status="success", message="No completed report found for this dataset yet.", data=None)
        return BaseResponse(status="success", message="OK", data=result)
    finally:
        db.close()


class ReportExportRequest(BaseModel):
    dataset_name: str
    format: str = "pdf"


@router.post("/reports/export")
def export_executive_report_endpoint(
    req: ReportExportRequest,
    current_user: User = Depends(require_permission(Permission.REPORT_GENERATE)),
):
    """Export real grounded dataset / AutoML executive brief as PDF, Markdown, JSON, or CSV."""
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    from fastapi import Response
    from core.models.models import DocumentReport
    from core.paths import get_reports_dir
    from core.reports.exporter import build_dataset_report_artifact

    db = SessionLocal()
    try:
        dataset, run = _latest_dataset_and_run(db, req.dataset_name)
        if dataset and dataset.owner_id:
            current_user_id.set(dataset.owner_id)
        ds_info = data_service.get_dataset(req.dataset_name) or {}
        if not dataset and not ds_info:
            raise HTTPException(status_code=404, detail=f"Dataset '{req.dataset_name}' not found.")

        run_id = run.id if run else None
        profiling = _stage_result(db, run_id, "ProfilingAgent") or {}
        eda = _stage_result(db, run_id, "EDAAgent") or {}
        training = _stage_result(db, run_id, "TrainingAgent") or {}
        evaluation = _stage_result(db, run_id, "EvaluationAgent") or {}
        report_stage = _stage_result(db, run_id, "ReportAgent") or {}
        xai_res = _resolve_xai_attribution(training=training, ds_info=ds_info, eda=eda) or {}

        profile_meta = {
            "rows": profiling.get("rows") or (dataset.rows if dataset else 0),
            "columns": profiling.get("cols") or (dataset.columns if dataset else 0),
        }
        train_meta = {
            **ds_info,
            **(training if isinstance(training, dict) else {}),
        }
        eval_meta = evaluation if isinstance(evaluation, dict) else {}
        xai_meta = {
            "attribution_method": xai_res.get("method_label") or xai_res.get("method") or "model_native",
            "feature_importances": xai_res.get("importances") or ds_info.get("feature_importances") or {},
        }
        narrative = (
            report_stage.get("report")
            or report_stage.get("executive_summary")
            or report_stage.get("summary")
            or f"Institutional evaluation completed for {req.dataset_name}."
        )

        data_bytes, media_type, ext = build_dataset_report_artifact(
            fmt=req.format,
            dataset_name=req.dataset_name,
            profile=profile_meta,
            training=train_meta,
            evaluation=eval_meta,
            explainability=xai_meta,
            narrative=str(narrative),
        )

        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", req.dataset_name)[:48]
        user_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", current_user.id)[:16]
        out_path = get_reports_dir() / f"exec_{user_stem}_{safe_stem}.{ext}"
        out_path.write_bytes(data_bytes)
        try:
            db.add(
                DocumentReport(
                    owner_id=current_user.id,
                    report_type="automl_executive",
                    title=f"Executive Report: {req.dataset_name}",
                    format=ext,
                    storage_path=str(out_path),
                    summary_json=json.dumps({"best_model": train_meta.get("best_model"), "best_score": train_meta.get("best_score")}),
                )
            )
            db.commit()
        except Exception:
            db.rollback()

        return Response(
            content=data_bytes,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{safe_stem}_executive_report.{ext}"'},
        )
    finally:
        db.close()


@router.get("/knowledge-graph", response_model=BaseResponse)
def knowledge_graph_endpoint(
    dataset_name: Optional[str] = None,
    current_user: User = Depends(set_user_context),
):
    """Build real cross-entity Knowledge Graph from SQLite Datasets, Documents, AutoML Runs, Models, and Chats."""
    db = SessionLocal()
    try:
        is_admin = is_admin_role(current_user.role)
        ds_q = db.query(Dataset)
        doc_q = db.query(DocumentRecord)
        conv_q = db.query(Conversation)
        if not is_admin:
            if current_user.id in PLACEHOLDER_USER_IDS:
                ds_q = ds_q.filter(Dataset.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                ds_q = ds_q.filter(Dataset.owner_id == current_user.id)
            doc_q = doc_q.filter(DocumentRecord.owner_id == current_user.id)
            conv_q = conv_q.filter(Conversation.owner_id == current_user.id)
        if dataset_name:
            ds_q = ds_q.filter(Dataset.name == dataset_name)

        datasets = ds_q.order_by(Dataset.created_at.desc()).limit(10).all()
        docs = doc_q.order_by(DocumentRecord.created_at.desc()).limit(10).all()
        convs = conv_q.order_by(Conversation.updated_at.desc()).limit(10).all()

        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []

        for idx, ds in enumerate(datasets):
            ds_node_id = f"ds-{ds.id}"
            nodes.append({
                "id": ds_node_id,
                "kind": "dataset",
                "label": f"{ds.name}\n({ds.rows} rows × {ds.columns} cols)",
                "meta": {"target": ds.target_column, "problem_type": ds.problem_type},
            })
            run = (
                db.query(WorkflowRun)
                .filter_by(dataset_id=ds.id)
                .order_by(WorkflowRun.created_at.desc())
                .first()
            )
            if run:
                run_node_id = f"run-{run.id}"
                nodes.append({
                    "id": run_node_id,
                    "kind": "workflow",
                    "label": f"Pipeline Run\nStatus: {run.status}",
                    "meta": {"run_id": run.id, "execution_time": run.execution_time},
                })
                edges.append({"id": f"e-{ds_node_id}-{run_node_id}", "source": ds_node_id, "target": run_node_id, "label": "processed_by"})

                training = _stage_result(db, run.id, "TrainingAgent") or {}
                lb = training.get("leaderboard") or []
                for m_idx, cand in enumerate(lb[:3]):
                    m_id = f"mdl-{run.id}-{m_idx}"
                    sc = cand.get("primary_metric_value")
                    sc_txt = f"{sc:.3f}" if isinstance(sc, (int, float)) else "n/a"
                    nodes.append({
                        "id": m_id,
                        "kind": "model",
                        "label": f"{cand.get('algorithm_name', 'Model')}\n{cand.get('primary_metric_name', 'score')}: {sc_txt}",
                        "meta": {"is_best": bool(cand.get("is_best"))},
                    })
                    edges.append({"id": f"e-{run_node_id}-{m_id}", "source": run_node_id, "target": m_id, "label": "trained"})

        for doc in docs:
            d_node_id = f"doc-{doc.id}"
            nodes.append({
                "id": d_node_id,
                "kind": "document",
                "label": f"{doc.filename}\n({doc.classification}, {doc.page_count}p)",
                "meta": {"status": doc.status, "word_count": doc.word_count},
            })

        for c in convs[:5]:
            c_node_id = f"conv-{c.id}"
            nodes.append({
                "id": c_node_id,
                "kind": "conversation",
                "label": f"Chat: {c.title}",
                "meta": {"messages": len(c.messages)},
            })
            if datasets:
                edges.append({"id": f"e-{c_node_id}-ds-{datasets[0].id}", "source": c_node_id, "target": f"ds-{datasets[0].id}", "label": "discusses"})

        return BaseResponse(status="success", message="OK", data={"nodes": nodes, "edges": edges})
    finally:
        db.close()


@router.post("/chat", response_model=BaseResponse)
def chat_endpoint(req: ChatRequest, current_user: User = Depends(set_user_context)):
    query = getattr(req, "query", "")
    dataset_name = getattr(req, "dataset_name", None)
    requested_tenant = getattr(req, "tenant_id", None)
    tenant_id = (
        requested_tenant
        if (requested_tenant and is_admin_role(current_user.role))
        else f"user:{current_user.id}"
    )

    # Layer 6: Adversarial Jailbreak Detection & PII Redaction Guardrail
    guard_res = guardrail_engine.sanitize_input(query)
    sanitized_query = guard_res.sanitized_text

    # Layer 3: Context Retrieval & RAG Indexing
    context_blob = ""
    eda, evaluation, training = {}, {}, {}
    if dataset_name:
        db = SessionLocal()
        try:
            _, run = _latest_dataset_and_run(db, dataset_name)
            if run:
                eda = _stage_result(db, run.id, "EDAAgent") or {}
                evaluation = _stage_result(db, run.id, "EvaluationAgent") or {}
                training = _stage_result(db, run.id, "TrainingAgent") or {}
                context_blob = json.dumps(
                    {"eda_statistics": eda.get("statistics", {}), "training": training, "evaluation": evaluation},
                    default=str,
                )
                # Ingest into tenant-isolated vector index
                rag_retriever.index_pipeline_run(
                    tenant_id=tenant_id,
                    dataset_name=dataset_name,
                    eda_stats=eda.get("statistics") if eda else None,
                    evaluation_data=evaluation,
                    training_data=training,
                )
        finally:
            db.close()

    provider, model = _resolve_active_llm(
        requested_model=getattr(req, "model", None),
        requested_provider=getattr(req, "provider", None),
    )
    if not model or not provider:
        return BaseResponse(
            status="success",
            message="AI chat unavailable",
            data={
                "response": (
                    "No local AI model or active API-key model is currently available. "
                    "Start Ollama locally or choose an available API-key model in Institutional Settings or the Console Model Dropdown."
                )
            },
        )

    cache_model_key = f"{provider}:{model}"

    # Layer 7: Dynamic Complexity Classification
    complexity = model_router.classify_complexity(sanitized_query, has_dataset=bool(dataset_name))

    # Layer 2: Centralized Versioned Prompt Registry & System Prompt Rendering
    context_str = context_blob or "No pipeline results available for this dataset yet."
    rendered_prompt, prompt_hash = prompt_registry.render(
        prompt_id="analyst_core",
        variables={"dataset_context": context_str, "sanitized_query": sanitized_query},
        tenant_id=tenant_id,
    )

    # Layer 7: Tenant-Aware SHA-256 Exact-Match Response Cache (skip when image attachments present)
    has_media = bool(getattr(req, "attachment_ids", None) or getattr(req, "document_ids", None))
    cached_response = None if has_media else llm_cache.get(
        tenant_id=tenant_id,
        model=cache_model_key,
        template_id="analyst_core",
        prompt=rendered_prompt,
    )
    if cached_response is not None:
        # Persist cached query and response
        user_id = current_user.id
        conv_id = req.conversation_id
        db_chat = SessionLocal()
        try:
            conv = None
            if conv_id:
                conv = db_chat.query(Conversation).filter_by(id=conv_id).first()
                if conv and not is_admin_role(current_user.role) and conv.owner_id != user_id:
                    conv = None
            if not conv:
                title = query[:36] + ("..." if len(query) > 36 else "")
                conv = Conversation(title=title or "New Conversation", owner_id=user_id, tenant_id=tenant_id)
                db_chat.add(conv)
                db_chat.commit()
                db_chat.refresh(conv)
            conv_id = conv.id
            db_chat.add(ChatMessage(conversation_id=conv_id, role="user", content=sanitized_query))
            db_chat.add(ChatMessage(conversation_id=conv_id, role="agent", content=cached_response, model=model, cached=True, guardrail_status="Layer 6 Certified"))
            conv.updated_at = datetime.utcnow()
            db_chat.commit()
        except Exception as e:
            logger.warning(f"Failed to persist cached chat message: {e}")
            db_chat.rollback()
        finally:
            db_chat.close()

        return BaseResponse(
            status="success",
            message="OK",
            data={
                "response": cached_response,
                "model": model,
                "provider": provider,
                "cached": True,
                "prompt_hash": prompt_hash,
                "complexity": complexity.value,
                "conversation_id": conv_id,
            },
        )

    # Layer 8: GenAI Semantic OpenTelemetry Instrumentation
    prep_sync: Dict[str, Any] = {
        "attachments_meta": [],
        "images_payload": [],
        "ocr_blocks": [],
        "citations": [],
        "doc_blocks": [],
        "vision_fallback_ocr": False,
        "vision_note": None,
    }
    if has_media:
        db_media = SessionLocal()
        try:
            prep_sync = _prepare_chat_context_and_attachments(
                db_media,
                current_user,
                sanitized_query,
                provider,
                model,
                attachment_ids=req.attachment_ids,
                document_ids=req.document_ids,
            )
        finally:
            db_media.close()
        if prep_sync["doc_blocks"]:
            rendered_prompt += "\n\nDocument excerpts:\n" + "\n---\n".join(prep_sync["doc_blocks"])
        if prep_sync["ocr_blocks"]:
            rendered_prompt += "\n\n" + "\n\n".join(prep_sync["ocr_blocks"])

    try:
        with GenAISpanContext(model=model, prompt_template_id="analyst_core", tenant_id=tenant_id) as span_ctx:
            try:
                text = llm_generate(
                    rendered_prompt,
                    model,
                    provider=provider,
                    images=prep_sync["images_payload"] or None,
                )
            except TypeError:
                text = llm_generate(rendered_prompt, model)
            prompt_tokens = int(len(rendered_prompt.split()) * 1.3)
            comp_tokens = int(len(text.split()) * 1.3)
            span_ctx.record_usage(prompt_tokens=prompt_tokens, completion_tokens=comp_tokens)
    except LLMUnavailableError as e:
        return BaseResponse(
            status="success",
            message="AI chat unavailable",
            data={"response": f"The selected AI model ({provider}: {model}) is unavailable right now ({e}).", "model": model, "provider": provider},
        )

    # Layer 6: Output Safety & Credential Leakage Scanner
    out_safe, out_checked = guardrail_engine.scan_output(text)
    if not out_safe:
        return BaseResponse(
            status="success",
            message="Output Safety Alert",
            data={"response": "Model output withheld due to detected internal policy violation.", "model": model, "provider": provider},
        )

    # Layer 8: Automated Factual Grounding & Faithfulness Evaluation
    eval_context = context_str
    if prep_sync["doc_blocks"]:
        eval_context += "\n\n" + "\n\n".join(prep_sync["doc_blocks"])
    if prep_sync["ocr_blocks"]:
        eval_context += "\n\n" + "\n\n".join(prep_sync["ocr_blocks"])
    eval_report = ai_evaluator.evaluate(
        question=sanitized_query,
        answer=out_checked,
        context=eval_context,
    )

    # Populate Cache (Layer 7)
    llm_cache.set(
        tenant_id=tenant_id,
        model=cache_model_key,
        template_id="analyst_core",
        prompt=rendered_prompt,
        response=out_checked,
    )

    # Persist new conversation & messages
    user_id = current_user.id
    conv_id = req.conversation_id
    db_chat = SessionLocal()
    try:
        conv = None
        if conv_id:
            conv = db_chat.query(Conversation).filter_by(id=conv_id).first()
            if conv and not is_admin_role(current_user.role) and conv.owner_id != user_id:
                conv = None
        if not conv:
            title = query[:36] + ("..." if len(query) > 36 else "")
            conv = Conversation(title=title or "New Conversation", owner_id=user_id, tenant_id=tenant_id)
            db_chat.add(conv)
            db_chat.commit()
            db_chat.refresh(conv)
        conv_id = conv.id
        db_chat.add(ChatMessage(conversation_id=conv_id, role="user", content=sanitized_query))
        db_chat.add(ChatMessage(conversation_id=conv_id, role="agent", content=out_checked, model=model, cached=False, guardrail_status="Layer 6 Certified"))
        conv.updated_at = datetime.utcnow()
        db_chat.commit()
    except Exception as e:
        logger.warning(f"Failed to persist chat message: {e}")
        db_chat.rollback()
    finally:
        db_chat.close()

    return BaseResponse(
        status="success",
        message="OK",
        data={
            "response": out_checked,
            "model": model,
            "provider": provider,
            "cached": False,
            "prompt_hash": prompt_hash,
            "complexity": complexity.value,
            "evaluations": eval_report.evaluation_metadata,
            "pii_redacted": guard_res.pii_counts,
            "conversation_id": conv_id,
        },
    )


def _prepare_chat_context_and_attachments(
    db: Session,
    current_user: User,
    query: str,
    provider: Optional[str],
    model: Optional[str],
    attachment_ids: Optional[List[str]] = None,
    document_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Resolve image attachments (vision vs local PaddleOCR fallback) and document RAG citations."""
    from core.documents.ocr_engine import extract_image_text
    from core.services.attachments import load_attachment_payload, serialize_attachment
    from core.services.llm_service import model_supports_vision
    from sqlalchemy import text as sql_text

    attachments_meta: List[Dict[str, Any]] = []
    images_payload: List[Dict[str, Any]] = []
    ocr_blocks: List[str] = []
    citations: List[Dict[str, Any]] = []
    doc_blocks: List[str] = []
    vision_fallback_ocr = False
    vision_note: Optional[str] = None

    clean_att_ids = [str(a).strip() for a in (attachment_ids or []) if str(a).strip()]
    if clean_att_ids:
        atts = db.query(ChatAttachment).filter(ChatAttachment.id.in_(clean_att_ids)).all()
        supports_vision = bool(provider and model and model_supports_vision(provider, model))
        for att in atts:
            if not is_admin_role(current_user.role) and att.owner_id != current_user.id:
                continue
            attachments_meta.append(serialize_attachment(att))
            if supports_vision:
                images_payload.append(load_attachment_payload(att))
            else:
                vision_fallback_ocr = True
                if not att.ocr_text:
                    ocr_res = extract_image_text(att.storage_path)
                    att.ocr_text = ocr_res.get("full_text") or ""
                    db.commit()
                ocr_text = (att.ocr_text or "").strip()
                if ocr_text:
                    ocr_blocks.append(f"[Extracted OCR text from attached image '{att.filename}']:\n{ocr_text}")
                else:
                    ocr_blocks.append(f"[Attached image '{att.filename}' contains no legible extracted text]")
        if vision_fallback_ocr:
            vision_note = (
                f"Active model ({model}) does not natively accept image inputs; extracted image text locally with PaddleOCR."
            )

    clean_doc_ids = [str(d).strip() for d in (document_ids or []) if str(d).strip()]
    if clean_doc_ids:
        from core.rag.hybrid import assemble_cited_context, hybrid_search_documents
        from core.documents.pipeline import _optional_ollama_embedding

        scoped_doc_ids = [
            d.id
            for d in db.query(DocumentRecord).filter(DocumentRecord.id.in_(clean_doc_ids)).all()
            if is_admin_role(current_user.role) or d.owner_id == current_user.id
        ]
        if scoped_doc_ids:
            ollama_vec = _optional_ollama_embedding(query)
            hits = hybrid_search_documents(
                db,
                owner_id=current_user.id,
                query=query,
                is_admin=is_admin_role(current_user.role),
                document_ids=scoped_doc_ids,
                limit=6,
                use_hyde=True,
                use_rerank=True,
                ollama_query_embed=ollama_vec,
            )
            if not hits:
                fallback_chunks = (
                    db.query(DocumentChunk)
                    .filter(DocumentChunk.document_id.in_(scoped_doc_ids))
                    .order_by(DocumentChunk.chunk_index.asc())
                    .limit(6)
                    .all()
                )
                docs_map = {d.id: d for d in db.query(DocumentRecord).filter(DocumentRecord.id.in_(scoped_doc_ids)).all()}
                hits = [
                    {
                        "document_id": ch.document_id,
                        "filename": docs_map[ch.document_id].filename if ch.document_id in docs_map else ch.document_id,
                        "page": ch.page_number or 1,
                        "section": ch.section_heading,
                        "snippet": (ch.content or "").strip(),
                    }
                    for ch in fallback_chunks
                ]
            ctx_text, formatted_citations = assemble_cited_context(hits, max_chars=6000)
            citations.extend(
                {
                    "document_id": c["document_id"],
                    "filename": c["filename"],
                    "page": c["page"],
                    "section": c.get("section"),
                    "snippet": c["snippet"],
                }
                for c in formatted_citations
            )
            if ctx_text:
                doc_blocks.append(ctx_text)

    return {
        "attachments_meta": attachments_meta,
        "images_payload": images_payload,
        "ocr_blocks": ocr_blocks,
        "citations": citations,
        "doc_blocks": doc_blocks,
        "vision_fallback_ocr": vision_fallback_ocr,
        "vision_note": vision_note,
    }


CHAT_HISTORY_TURNS = 12


def _load_prior_messages(db_ctx, conv_id: str, regenerate_message_id: Optional[str]) -> List[Dict[str, str]]:
    """Return the most recent CHAT_HISTORY_TURNS messages in chronological order.

    Previously this selected the *oldest* 12 (ORDER BY asc LIMIT 12), so long
    conversations lost all recent context. On regenerate, the user turn being
    answered is re-sent by the caller, so it is dropped from history here
    instead of appearing twice."""
    rows = (
        db_ctx.query(ChatMessage)
        .filter_by(conversation_id=conv_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(CHAT_HISTORY_TURNS + 1)
        .all()
    )
    rows = list(reversed(rows))
    if regenerate_message_id and rows and rows[-1].role not in ("agent", "assistant"):
        rows = rows[:-1]
    rows = rows[-CHAT_HISTORY_TURNS:]
    return [
        {"role": "assistant" if r.role in ("agent", "assistant") else "user", "content": r.content or ""}
        for r in rows
    ]


def _build_stream_context(req, current_user, sanitized_query, provider, model, dataset_name):
    """Synchronous chat-stream preparation (DB reads, attachment OCR, document grounding)."""
    context_blob = ""
    if dataset_name:
        db = SessionLocal()
        try:
            _, run = _latest_dataset_and_run(db, dataset_name)
            if run:
                eda = _stage_result(db, run.id, "EDAAgent") or {}
                evaluation = _stage_result(db, run.id, "EvaluationAgent") or {}
                training = _stage_result(db, run.id, "TrainingAgent") or {}
                context_blob = json.dumps(
                    {"eda_statistics": eda.get("statistics", {}), "training": training, "evaluation": evaluation},
                    default=str,
                )
        finally:
            db.close()

    prior_messages: List[Dict[str, str]] = []
    conv_id = req.conversation_id
    prep: Dict[str, Any] = {
        "attachments_meta": [],
        "images_payload": [],
        "ocr_blocks": [],
        "citations": [],
        "doc_blocks": [],
        "vision_fallback_ocr": False,
        "vision_note": None,
    }

    db_ctx = SessionLocal()
    try:
        prep = _prepare_chat_context_and_attachments(
            db_ctx,
            current_user,
            sanitized_query,
            provider,
            model,
            attachment_ids=req.attachment_ids,
            document_ids=req.document_ids,
        )
        if conv_id:
            conv = db_ctx.query(Conversation).filter_by(id=conv_id).first()
            if conv and (is_admin_role(current_user.role) or conv.owner_id == current_user.id):
                if req.regenerate_message_id:
                    target_msg = db_ctx.query(ChatMessage).filter_by(id=req.regenerate_message_id, conversation_id=conv_id).first()
                    if target_msg and target_msg.role in ("agent", "assistant"):
                        db_ctx.delete(target_msg)
                        db_ctx.commit()
                prior_messages = _load_prior_messages(db_ctx, conv_id, req.regenerate_message_id)
    finally:
        db_ctx.close()
    return context_blob, prior_messages, prep


@router.post("/chat/stream")
async def chat_stream_endpoint(
    req: ChatRequest,
    request: Request,
    current_user: User = Depends(set_user_context),
):
    """Streaming SSE chat completion supporting multi-turn history, images, doc citations, guardrails, and telemetry."""
    from core.services.llm_service import stream_generate

    query = getattr(req, "query", "") or ""
    dataset_name = getattr(req, "dataset_name", None)
    requested_tenant = getattr(req, "tenant_id", None)
    tenant_id = (
        requested_tenant
        if (requested_tenant and is_admin_role(current_user.role))
        else f"user:{current_user.id}"
    )

    guard_res = guardrail_engine.sanitize_input(query)
    sanitized_query = guard_res.sanitized_text

    provider, model = await asyncio.to_thread(
        _resolve_active_llm,
        getattr(req, "model", None),
        getattr(req, "provider", None),
    )
    if not model or not provider:
        req_prov = getattr(req, "provider", None)
        err_msg = (
            f"Requested AI provider '{req_prov}' is unavailable or offline. Verify Ollama is running or configure API keys in Settings."
            if req_prov
            else "No local or configured AI model is active. Start Ollama or configure an API key in Settings."
        )
        async def unavailable_gen():
            yield f"data: {json.dumps({'type': 'error', 'error': err_msg, 'done': True})}\n\n"
        return StreamingResponse(unavailable_gen(), media_type="text/event-stream")

    conv_id = req.conversation_id
    # All DB / OCR / document work happens off the event loop.
    context_blob, prior_messages, prep = await asyncio.to_thread(
        _build_stream_context, req, current_user, sanitized_query, provider, model, dataset_name
    )

    system_prompt = (
        "You are Agentix, an analytical AI assistant. Be concise, truthful, and cite any provided context or document pages cleanly."
    )
    if context_blob:
        system_prompt += f"\n\nActive dataset metrics & model context:\n{context_blob[:4000]}"
    if prep["doc_blocks"]:
        system_prompt += "\n\nGrounded document excerpts (cite filename & page when referencing):\n" + "\n---\n".join(prep["doc_blocks"])
    if prep["ocr_blocks"]:
        system_prompt += "\n\n" + "\n\n".join(prep["ocr_blocks"])

    messages_payload = [{"role": "system", "content": system_prompt}, *prior_messages, {"role": "user", "content": sanitized_query}]

    async def event_generator():
        yield f"data: {json.dumps({'type': 'meta', 'provider': provider, 'model': model, 'pii_redacted': guard_res.pii_counts, 'vision_fallback_ocr': prep['vision_fallback_ocr'], 'vision_note': prep['vision_note'], 'citations': prep['citations'], 'attachments': prep['attachments_meta']})}\n\n"
        accumulated: List[str] = []
        done_meta: Dict[str, Any] = {}
        loop = asyncio.get_running_loop()
        chunk_queue: asyncio.Queue = asyncio.Queue()
        cancel_stream = threading.Event()
        sentinel = object()

        def _worker():
            try:
                for chunk in stream_generate(
                    prompt=sanitized_query,
                    model=model,
                    provider=provider,
                    messages=messages_payload,
                    images=prep["images_payload"] or None,
                ):
                    if cancel_stream.is_set():
                        break
                    loop.call_soon_threadsafe(chunk_queue.put_nowait, ("chunk", chunk))
            except Exception as exc:
                loop.call_soon_threadsafe(chunk_queue.put_nowait, ("exc", exc))
            finally:
                loop.call_soon_threadsafe(chunk_queue.put_nowait, ("done", sentinel))

        worker_thread = threading.Thread(target=_worker, daemon=True)
        worker_thread.start()

        try:
            while True:
                if await request.is_disconnected():
                    cancel_stream.set()
                    return
                try:
                    kind, payload = await asyncio.wait_for(chunk_queue.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue
                if kind == "done":
                    break
                if kind == "exc":
                    yield f"data: {json.dumps({'type': 'error', 'error': str(payload), 'done': True})}\n\n"
                    return
                chunk = payload
                if chunk.get("type") == "token":
                    delta = chunk.get("delta", "")
                    accumulated.append(delta)
                    yield f"data: {json.dumps({'type': 'token', 'delta': delta})}\n\n"
                elif chunk.get("type") == "done":
                    done_meta = chunk
        finally:
            cancel_stream.set()

        full_text = "".join(accumulated).strip() or done_meta.get("text", "")
        if not full_text.strip():
            # Never present an empty/failed generation as an answer.
            yield f"data: {json.dumps({'type': 'error', 'error': 'The model returned no output. Check that the model is loaded and try again.', 'done': True})}\n\n"
            return
        out_safe, out_checked = guardrail_engine.scan_output(full_text)
        final_text = out_checked if out_safe else "Model output withheld due to internal policy check."

        latency_ms = int(round(done_meta.get("latency_ms", 0) or 0))
        approx_tokens = int(done_meta.get("approx_tokens", 0) or max(1, len(final_text.split())))
        def _persist():
            saved_conv_id = conv_id
            user_msg_id = None
            agent_msg_id = None
            db_save = SessionLocal()
            try:
                conv = None
                if saved_conv_id:
                    conv = db_save.query(Conversation).filter_by(id=saved_conv_id).first()
                    if conv and not is_admin_role(current_user.role) and conv.owner_id != current_user.id:
                        conv = None
                if not conv:
                    title = sanitized_query[:36] + ("..." if len(sanitized_query) > 36 else "")
                    conv = Conversation(title=title or "New Conversation", owner_id=current_user.id, tenant_id=tenant_id)
                    db_save.add(conv)
                    db_save.commit()
                    db_save.refresh(conv)
                saved_conv_id = conv.id
                if not req.regenerate_message_id:
                    um = ChatMessage(
                        conversation_id=saved_conv_id,
                        role="user",
                        content=sanitized_query,
                        attachments_json=json.dumps(prep["attachments_meta"]) if prep["attachments_meta"] else None,
                    )
                    db_save.add(um)
                    db_save.flush()
                    user_msg_id = um.id
                am = ChatMessage(
                    conversation_id=saved_conv_id,
                    role="agent",
                    content=final_text,
                    model=model,
                    latency_ms=latency_ms,
                    tokens=approx_tokens,
                    cached=False,
                    guardrail_status="Layer 6 Certified",
                    citations_json=json.dumps(prep["citations"]) if prep["citations"] else None,
                )
                db_save.add(am)
                db_save.flush()
                agent_msg_id = am.id
                conv.updated_at = datetime.utcnow()
                db_save.commit()
            except Exception as exc:
                logger.warning(f"Failed saving streamed conversation: {exc}")
                db_save.rollback()
            finally:
                db_save.close()
            return saved_conv_id, user_msg_id, agent_msg_id

        saved_conv_id, user_msg_id, agent_msg_id = await asyncio.to_thread(_persist)

        yield f"data: {json.dumps({'type': 'done', 'response': final_text, 'provider': provider, 'model': model, 'conversation_id': saved_conv_id, 'user_message_id': user_msg_id, 'message_id': agent_msg_id, 'latency_ms': latency_ms, 'approx_tokens': approx_tokens, 'pii_redacted': guard_res.pii_counts, 'vision_fallback_ocr': prep['vision_fallback_ocr'], 'vision_note': prep['vision_note'], 'citations': prep['citations'], 'attachments': prep['attachments_meta']})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/attachments/image", response_model=BaseResponse)
async def upload_chat_image_attachment(
    file: UploadFile = File(...),
    conversation_id: Optional[str] = Form(None),
    current_user: User = Depends(get_current_user),
):
    """Validate (extension + magic bytes + size) and store an image attachment for multimodal chat."""
    from core.services.attachments import save_image_attachment, serialize_attachment

    raw = await file.read()
    db = SessionLocal()
    try:
        record = save_image_attachment(
            db,
            owner_id=current_user.id,
            filename=file.filename or "image.png",
            raw=raw,
            conversation_id=conversation_id,
        )
        return BaseResponse(status="success", message="Image attached", data=serialize_attachment(record))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        db.close()


@router.get("/attachments/{att_id}/raw")
def get_chat_image_attachment_raw(
    att_id: str,
    current_user: User = Depends(get_current_user),
):
    """Stream an owned image attachment back cleanly for conversation preview rendering."""
    from core.services.attachments import resolve_attachment_path

    db = SessionLocal()
    try:
        att = db.query(ChatAttachment).filter_by(id=att_id).first()
        if not att:
            raise HTTPException(status_code=404, detail="Attachment not found")
        if not is_admin_role(current_user.role) and att.owner_id != current_user.id:
            raise HTTPException(status_code=403, detail="Forbidden")
        path = resolve_attachment_path(att)
        if not path.exists():
            raise HTTPException(status_code=404, detail="Attachment file missing on disk")
        return FileResponse(str(path), media_type=att.mime_type, filename=att.filename)
    finally:
        db.close()


class MessageFeedbackRequest(BaseModel):
    feedback: Optional[str] = None


@router.post("/conversations/{conversation_id}/messages/{message_id}/feedback", response_model=BaseResponse)
def set_message_feedback(
    conversation_id: str,
    message_id: str,
    req: MessageFeedbackRequest,
    current_user: User = Depends(get_current_user),
):
    db = SessionLocal()
    try:
        conv = db.query(Conversation).filter_by(id=conversation_id).first()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if not is_admin_role(current_user.role) and conv.owner_id != current_user.id:
            raise HTTPException(status_code=403, detail="Forbidden")
        msg = db.query(ChatMessage).filter_by(id=message_id, conversation_id=conversation_id).first()
        if not msg:
            raise HTTPException(status_code=404, detail="Message not found")
        val = (req.feedback or "").strip().lower()
        msg.feedback = val if val in ("up", "down") else None
        db.commit()
        return BaseResponse(status="success", message="Feedback recorded", data={"id": msg.id, "feedback": msg.feedback})
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Conversation Management Endpoints (CRUD + Cascading Deletion + Tenant Isolation)
# ---------------------------------------------------------------------------

@router.get("/conversations", response_model=BaseResponse)
def list_conversations(current_user: User = Depends(set_user_context)):
    user_id = current_user.id
    db = SessionLocal()
    try:
        conversations = (
            db.query(Conversation)
            .filter_by(owner_id=user_id)
            .order_by(Conversation.updated_at.desc())
            .all()
        )
        data = []
        for c in conversations:
            msg_count = len(c.messages)
            last_msg = c.messages[-1].content if c.messages else ""
            data.append({
                "id": c.id,
                "title": c.title,
                "message_count": msg_count,
                "last_message": last_msg[:80] + ("..." if len(last_msg) > 80 else ""),
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
            })
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


@router.post("/conversations", response_model=BaseResponse)
def create_conversation(req: ConversationCreateRequest, current_user: User = Depends(set_user_context)):
    user_id = current_user.id
    db = SessionLocal()
    try:
        conv = Conversation(
            title=req.title or "New Conversation",
            owner_id=user_id,
            tenant_id=req.tenant_id or "default"
        )
        db.add(conv)
        db.commit()
        db.refresh(conv)
        return BaseResponse(
            status="success",
            message="Conversation created",
            data={
                "id": conv.id,
                "title": conv.title,
                "created_at": conv.created_at.isoformat(),
                "updated_at": conv.updated_at.isoformat(),
                "messages": []
            }
        )
    finally:
        db.close()


@router.get("/conversations/{conversation_id}", response_model=BaseResponse)
def get_conversation(conversation_id: str, current_user: User = Depends(set_user_context)):
    user_id = current_user.id
    db = SessionLocal()
    try:
        conv = db.query(Conversation).filter_by(id=conversation_id).first()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.owner_id != user_id and not is_admin_role(current_user.role):
            raise HTTPException(status_code=403, detail="Forbidden: You do not have permission to access this conversation.")
        
        messages = [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "model": m.model,
                "latency_ms": m.latency_ms,
                "tokens": m.tokens,
                "cached": m.cached,
                "guardrail_status": m.guardrail_status,
                "attachments": json.loads(m.attachments_json) if getattr(m, "attachments_json", None) else [],
                "citations": json.loads(m.citations_json) if getattr(m, "citations_json", None) else [],
                "feedback": getattr(m, "feedback", None),
                "timestamp": m.created_at.strftime("%I:%M %p") if m.created_at else None,
            }
            for m in conv.messages
        ]
        return BaseResponse(
            status="success",
            message="OK",
            data={
                "id": conv.id,
                "title": conv.title,
                "created_at": conv.created_at.isoformat(),
                "updated_at": conv.updated_at.isoformat(),
                "messages": messages
            }
        )
    finally:
        db.close()


@router.put("/conversations/{conversation_id}", response_model=BaseResponse)
def rename_conversation(conversation_id: str, req: ConversationRenameRequest, current_user: User = Depends(set_user_context)):
    user_id = current_user.id
    db = SessionLocal()
    try:
        conv = db.query(Conversation).filter_by(id=conversation_id).first()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.owner_id != user_id and not is_admin_role(current_user.role):
            raise HTTPException(status_code=403, detail="Forbidden: You do not have permission to modify this conversation.")
        
        new_title = req.title.strip()
        if not new_title:
            raise HTTPException(status_code=400, detail="Conversation title cannot be empty")
        conv.title = new_title
        db.commit()
        db.refresh(conv)
        return BaseResponse(
            status="success",
            message="Conversation renamed",
            data={
                "id": conv.id,
                "title": conv.title,
                "updated_at": conv.updated_at.isoformat()
            }
        )
    finally:
        db.close()


@router.delete("/conversations/{conversation_id}", response_model=BaseResponse)
def delete_conversation(conversation_id: str, current_user: User = Depends(set_user_context)):
    user_id = current_user.id
    db = SessionLocal()
    try:
        conv = db.query(Conversation).filter_by(id=conversation_id).first()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.owner_id != user_id and not is_admin_role(current_user.role):
            raise HTTPException(status_code=403, detail="Forbidden: You do not have permission to delete this conversation.")
        
        # Deletion cascades to ChatMessage records via relationship cascade="all, delete-orphan"
        db.delete(conv)
        db.commit()
        return BaseResponse(
            status="success",
            message="Conversation deleted successfully",
            data={"id": conversation_id, "deleted": True}
        )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# MCP Tool Governance Endpoints (Layer 4)
# ---------------------------------------------------------------------------

class MCPExecuteRequest(BaseModel):
    tool_name: str
    arguments: Dict[str, Any]
    user_permissions: Optional[List[str]] = None
    tenant_id: Optional[str] = "default"
    user_id: Optional[str] = "anonymous"


@router.get("/mcp/tools", response_model=BaseResponse)
def list_mcp_tools():
    """Lists all tools exposed through the Model Context Protocol (MCP) interface."""
    tools = mcp_registry.list_tools()
    return BaseResponse(status="success", message="OK", data={"tools": tools, "count": len(tools)})


@router.post("/mcp/execute", response_model=BaseResponse)
def execute_mcp_tool(
    req: MCPExecuteRequest,
    current_user: User = Depends(get_current_user),
):
    """Executes a governed MCP tool with schema validation and server-verified role authorization."""
    perms = get_user_permissions(getattr(current_user, "role", "viewer") or "viewer")
    try:
        result = mcp_registry.execute_tool(
            tool_name=req.tool_name,
            arguments=req.arguments,
            user_permissions=perms,
            tenant_id=req.tenant_id or "default",
            user_id=current_user.id,
        )
        return BaseResponse(status="success", message="Tool execution succeeded", data=result)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Tool execution failed: {str(e)}")


# ---------------------------------------------------------------------------
# AI Caching & Evaluation Metrics (Layers 7 & 8)
# ---------------------------------------------------------------------------

@router.get("/ai/cache/metrics", response_model=BaseResponse)
def cache_metrics():
    """Retrieves real-time exact-match inference cache statistics and saved latency."""
    return BaseResponse(status="success", message="OK", data=llm_cache.get_metrics())


class EvalRunRequest(BaseModel):
    question: str
    answer: str
    context: str


@router.post("/ai/evaluations/run", response_model=BaseResponse)
def run_ai_evaluation(req: EvalRunRequest, current_user: User = Depends(get_current_user)):
    """Runs automated factual grounding, answer relevancy, and context recall evaluation."""
    report = ai_evaluator.evaluate(question=req.question, answer=req.answer, context=req.context)
    return BaseResponse(status="success", message="OK", data=report.evaluation_metadata)


class ConnectionTestRequest(BaseModel):
    provider: str
    base_url: Optional[str] = None
    api_key: Optional[str] = None


class InferenceTestRequest(BaseModel):
    provider: str
    model: Optional[str] = None
    prompt: Optional[str] = "Hello from Agentix universal AI test. Please respond in one concise sentence."
    base_url: Optional[str] = None
    api_key: Optional[str] = None


_AI_STATUS_TTL_S = 5.0
_ai_status_cache: Dict[str, Any] = {"ts": 0.0, "data": None}
_ai_status_lock: Optional[asyncio.Lock] = None


def invalidate_ai_status_cache() -> None:
    _ai_status_cache["ts"] = 0.0


def _compute_ai_status() -> Dict[str, Any]:
    from core.services.llm_service import get_masked_ai_config

    registry = ModelRegistry.get_registry()
    ollama_models = registry.get("local_ollama_models", [])
    registry["ollama_connection"] = (
        {
            "status": "connected",
            "latency_ms": 1,
            "models": [m.get("name") for m in ollama_models if m.get("name")],
            "provider": "ollama",
        }
        if ollama_models
        else {
            "status": "disconnected",
            "error": "Ollama daemon is not running on port 11434.",
            "provider": "ollama",
        }
    )
    registry["config"] = get_masked_ai_config()  # Keychain reads: keep off the event loop
    return registry


@router.get("/ai/status", response_model=BaseResponse)
async def ai_status_endpoint(refresh: bool = False):
    """Retrieve full AI inference subsystem status, detected local models, and API-key cloud models.

    Single-flight + short TTL: concurrent callers (several components mount and
    poll this at once) share one registry scan instead of each probing Ollama,
    the manifest directory, the Keychain and cloud APIs."""
    global _ai_status_lock
    if _ai_status_lock is None:
        _ai_status_lock = asyncio.Lock()
    now = time.monotonic()
    cached = _ai_status_cache["data"]
    if not refresh and cached is not None and now - _ai_status_cache["ts"] < _AI_STATUS_TTL_S:
        return BaseResponse(status="success", message="OK", data=cached)
    async with _ai_status_lock:
        cached = _ai_status_cache["data"]
        if not refresh and cached is not None and time.monotonic() - _ai_status_cache["ts"] < _AI_STATUS_TTL_S:
            return BaseResponse(status="success", message="OK", data=cached)
        data = await asyncio.to_thread(_compute_ai_status)
        _ai_status_cache.update(ts=time.monotonic(), data=data)
    return BaseResponse(status="success", message="OK", data=data)


@router.get("/ai/models", response_model=BaseResponse)
async def ai_models_endpoint(provider: Optional[str] = None, refresh: bool = False):
    """List available local & API-key cloud models, optionally refreshed live from provider APIs."""
    if provider:
        prov = provider.lower()
        if prov in ("custom_openai", "custom-openai", "openai-compatible"):
            prov = "openai_compatible"
        if prov in ("gemini", "openai", "anthropic", "openai_compatible"):
            discovered = await asyncio.to_thread(ModelRegistry.discover_cloud_models, prov, None, refresh)
            return BaseResponse(status="success", message="OK", data=discovered)
        elif prov == "ollama":
            live_list = await asyncio.to_thread(ModelRegistry.get_ollama_models)
            disk_list = await asyncio.to_thread(ModelRegistry.get_installed_ollama_manifests)
            live = [m["name"] for m in live_list]
            disk = [m["name"] for m in disk_list]
            merged = list(dict.fromkeys(live + disk))
            return BaseResponse(
                status="success",
                message="OK",
                data={"provider": "ollama", "models": merged, "live": len(live) > 0},
            )
        elif prov == "lm_studio":
            lm_list = await asyncio.to_thread(ModelRegistry.get_lm_studio_models)
            return BaseResponse(status="success", message="OK", data={"provider": "lm_studio", "models": [m["name"] for m in lm_list], "live": True})
    if refresh:
        ModelRegistry.clear_cloud_cache()
    registry = await asyncio.to_thread(ModelRegistry.get_registry)
    return BaseResponse(status="success", message="OK", data=registry)


@router.post("/ai/ollama/start", response_model=BaseResponse)
async def start_ollama_daemon_endpoint(current_user: User = Depends(get_current_admin)):
    """Attempt to start the local Ollama daemon cleanly if binary is installed on host."""
    from core.services.llm_service import ensure_ollama_running, find_ollama_binary

    if os.getenv("ENVIRONMENT", "development") == "production" and os.getenv("AGENTIX_DESKTOP_MODE", "").lower() != "true":
        raise HTTPException(
            status_code=400,
            detail="Local Ollama daemon cannot be started in cloud production mode. Configure a cloud API provider instead.",
        )

    if not find_ollama_binary() and not await asyncio.to_thread(ModelRegistry.get_ollama_models):
        raise HTTPException(status_code=404, detail="Ollama binary not installed on host.")

    started = await asyncio.to_thread(ensure_ollama_running, 3.5)
    registry = await asyncio.to_thread(ModelRegistry.get_registry)
    return BaseResponse(
        status="success" if started else "warning",
        message="Ollama online" if started else "Ollama start attempted; daemon still initializing",
        data=registry,
    )


@router.post("/ai/models/discover", response_model=BaseResponse)
def ai_discover_models_endpoint(req: AIModelDiscoveryRequest, current_user: User = Depends(get_current_user)):
    """Discover available models for a specific provider using a supplied or already-configured API key."""
    prov = req.provider.lower()
    _validate_provider_url_or_400(prov, req.base_url)
    if prov in ("gemini", "openai", "anthropic", "openai_compatible"):
        discovered = ModelRegistry.discover_cloud_models(
            prov,
            api_key=req.api_key,
            force_refresh=req.force_refresh,
            base_url=req.base_url,
        )
        return BaseResponse(status="success", message="OK", data=discovered)
    from core.services.llm_service import test_provider_connection
    res = test_provider_connection(prov, base_url=req.base_url)
    live_models = res.get("models", [])
    if prov == "ollama":
        disk_models = [m["name"] for m in ModelRegistry.get_installed_ollama_manifests()]
        models_out = list(dict.fromkeys(live_models + disk_models))
    else:
        models_out = live_models
    return BaseResponse(
        status="success",
        message="OK",
        data={
            "provider": prov,
            "models": models_out,
            "live": res.get("status") == "connected",
            "configured": len(models_out) > 0,
        },
    )


_USER_SETTABLE_AI_FIELDS = {"ai_provider", "active_model", "ollama_model", "lm_studio_model", "gemini_model",
                            "openai_model", "anthropic_model", "openai_compatible_model"}


@router.post("/ai/config", response_model=BaseResponse)
def ai_config_update_endpoint(req: AIConfigUpdateRequest, current_user: User = Depends(get_current_user)):
    """Update active provider, selected model, inference policy, and OS Keychain keys.

    Any user may pick the active model. Privacy policy (inference mode, cloud
    fallback), endpoints and API keys are institution-wide and admin-only.
    Runs in the threadpool (``def``): registry discovery makes blocking HTTP calls."""
    from core.services.llm_service import save_runtime_ai_config
    payload = req.model_dump(exclude_none=True)
    if not is_admin_role(current_user.role) and set(payload) - _USER_SETTABLE_AI_FIELDS:
        raise HTTPException(status_code=403, detail="Only administrators can change AI privacy policy, endpoints or keys.")
    try:
        masked = save_runtime_ai_config(payload)
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    invalidate_ai_status_cache()
    registry = ModelRegistry.get_registry()
    registry["config"] = masked
    return BaseResponse(status="success", message="AI configuration updated", data=registry)


class AIKeySaveRequest(BaseModel):
    api_key: str
    base_url: Optional[str] = None
    model: Optional[str] = None


class OllamaPullRequest(BaseModel):
    model: str


@router.get("/ai/keys", response_model=BaseResponse)
def ai_keys_status_endpoint(current_user: User = Depends(get_current_user)):
    """Return masked OS Keychain credential status for cloud AI providers."""
    from core.services.llm_service import get_provider_key_status
    from core.security.credentials import credential_store
    return BaseResponse(
        status="success",
        message="OK",
        data={
            "storage_backend": credential_store.storage_backend_name(),
            "keys": get_provider_key_status(),
        },
    )


@router.post("/ai/keys/{provider}", response_model=BaseResponse)
def ai_keys_save_endpoint(
    provider: str,
    req: AIKeySaveRequest,
    current_user: User = Depends(get_current_admin),
):
    """Store an API key securely in the OS Keychain / Credential Manager."""
    from core.services.llm_service import save_runtime_ai_config, set_provider_api_key
    try:
        res = set_provider_api_key(provider, req.api_key)
        invalidate_ai_status_cache()
        norm_prov = res["provider"]
        extras: Dict[str, Any] = {}
        if norm_prov == "openai_compatible":
            if req.base_url:
                extras["openai_compatible_base_url"] = req.base_url
            if req.model:
                extras["openai_compatible_model"] = req.model
        if extras:
            save_runtime_ai_config(extras)
        return BaseResponse(status="success", message=f"Saved {norm_prov} credential to {res['storage_backend']}", data=res)
    except (ValueError, LLMUnavailableError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/ai/keys/{provider}", response_model=BaseResponse)
def ai_keys_delete_endpoint(
    provider: str,
    current_user: User = Depends(get_current_admin),
):
    """Delete a provider API key from OS Keychain / Credential Manager."""
    from core.services.llm_service import delete_provider_api_key
    try:
        res = delete_provider_api_key(provider)
        invalidate_ai_status_cache()
        return BaseResponse(status="success", message=f"Removed {provider} credential", data=res)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/ai/ollama/running", response_model=BaseResponse)
def ollama_running_models_endpoint():
    """Return currently active Ollama models in memory (/api/ps)."""
    return BaseResponse(status="success", message="OK", data={"models": ModelRegistry.get_running_ollama_models()})


@router.get("/ai/ollama/models/{model_name:path}/show", response_model=BaseResponse)
def ollama_show_model_endpoint(model_name: str):
    """Inspect Ollama model capabilities (vision vs text-only, context window) via /api/show."""
    info = ModelRegistry.inspect_ollama_model(model_name)
    return BaseResponse(status="success", message="OK", data=info)


@router.post("/ai/ollama/pull")
async def ollama_pull_model_endpoint(
    req: OllamaPullRequest,
    request: Request,
    current_user: User = Depends(get_current_admin),
):
    """Stream Ollama model download progress via SSE with disconnect cancellation."""
    from core.services.llm_service import pull_ollama_model_stream
    cancel_event = threading.Event()

    async def event_generator():
        _end = object()
        try:
            # The pull stream is a blocking HTTP iterator: advance it in a worker
            # thread so a multi-GB download never stalls the event loop.
            it = pull_ollama_model_stream(req.model, cancel_event=cancel_event)
            while True:
                item = await asyncio.to_thread(next, it, _end)
                if item is _end:
                    break
                if await request.is_disconnected():
                    cancel_event.set()
                    break
                yield f"data: {json.dumps(item)}\n\n"
        except LLMUnavailableError as exc:
            yield f"data: {json.dumps({'status': 'error', 'error': str(exc), 'done': True})}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'status': 'error', 'error': str(exc), 'done': True})}\n\n"
        finally:
            ModelRegistry.clear_ollama_list_cache()
            invalidate_ai_status_cache()

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.delete("/ai/ollama/models/{model_name:path}", response_model=BaseResponse)
def ollama_delete_model_endpoint(
    model_name: str,
    current_user: User = Depends(get_current_admin),
):
    """Delete a locally pulled Ollama model."""
    from core.services.llm_service import delete_ollama_model
    try:
        res = delete_ollama_model(model_name)
        ModelRegistry.clear_ollama_list_cache()
        invalidate_ai_status_cache()
        return BaseResponse(status="success", message=f"Deleted model {model_name}", data=res)
    except (ValueError, LLMUnavailableError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/ai/test-connection", response_model=BaseResponse)
def ai_test_connection_endpoint(req: ConnectionTestRequest, current_user: User = Depends(get_current_user)):
    """Test connectivity and model discovery for a local or cloud inference provider."""
    _validate_provider_url_or_400(req.provider, req.base_url)
    from core.services.llm_service import test_provider_connection
    result = test_provider_connection(req.provider, req.base_url, req.api_key)
    return BaseResponse(status="success", message="OK", data=result)


@router.post("/ai/test-inference", response_model=BaseResponse)
async def ai_test_inference_endpoint(req: InferenceTestRequest, current_user: User = Depends(get_current_user)):
    """Execute a real test inference request against any provider and measure latency."""
    _validate_provider_url_or_400(req.provider, req.base_url)
    from core.services.llm_service import generate
    import time
    start = time.time()
    try:
        res = await asyncio.to_thread(
            generate,
            req.prompt or "Hello from Agentix universal AI test. Please respond in one concise sentence.",
            req.model,
            req.provider,
            25,
        )
        latency_ms = round((time.time() - start) * 1000)
        return BaseResponse(
            status="success",
            message="Inference test succeeded",
            data={
                "provider": req.provider,
                "model": req.model,
                "response": res,
                "latency_ms": latency_ms,
                "status": "success",
            },
        )
    except Exception as e:
        latency_ms = round((time.time() - start) * 1000)
        return BaseResponse(
            status="error",
            message=f"Inference test failed: {e}",
            data={
                "provider": req.provider,
                "model": req.model,
                "latency_ms": latency_ms,
                "status": "error",
                "error": str(e),
            },
        )


@router.get("/connector/token", response_model=BaseResponse)
def get_connector_token_endpoint(current_user: User = Depends(set_user_context)):
    """Generates a secure, scoped pairing token for the user's local connector companion."""
    from core.services.connector_service import generate_pairing_token
    uid = current_user.id
    token = generate_pairing_token(uid)
    return BaseResponse(
        status="success",
        message="Connector pairing token generated",
        data={
            "token": token,
            "user_id": uid,
            "expiry_minutes": 60,
            "launch_command_unix": f"curl -sSL https://agentix-bay.vercel.app/connector.py | python3 - --token {token}",
            "launch_command_win": f'powershell -c "irm https://agentix-bay.vercel.app/connector.py | python - --token {token}"',
        },
    )


@router.get("/connector/status", response_model=BaseResponse)
def get_connector_status_endpoint(current_user: User = Depends(set_user_context)):
    """Inspects whether a local connector companion is actively paired and online for this user."""
    from core.services.connector_service import connector_manager
    uid = current_user.id
    status = connector_manager.get_status(uid)
    return BaseResponse(status="success", message="OK", data=status)


@router.websocket("/connector/ws")
async def connector_websocket_endpoint(websocket: WebSocket, token: Optional[str] = None):
    """
    Secure outbound WebSocket bridge for the Agentix Local Connector.
    Allows local inference on user's device without exposing ports or triggering browser mixed-content blocks.
    """
    from core.services.connector_service import connector_manager, verify_pairing_token

    if not token:
        await websocket.close(code=4401, reason="Missing pairing token")
        return

    user_id = verify_pairing_token(token)
    if not user_id:
        await websocket.close(code=4403, reason="Invalid or expired pairing token")
        return

    await websocket.accept()
    logger.info(f"WebSocket accepted for user '{user_id}' local connector.")

    try:
        # Await initial handshake with capabilities
        init_raw = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
        init_data = json.loads(init_raw)
        connector_manager.register(user_id, websocket, init_data)

        # Send acknowledgment
        await websocket.send_text(json.dumps({
            "type": "handshake_ack",
            "status": "connected",
            "message": "Local connector paired successfully with Agentix Cloud.",
            "server_time": time.time(),
        }))

        # Listen for heartbeats and task completion responses
        while True:
            msg_raw = await websocket.receive_text()
            msg = json.loads(msg_raw)
            msg_type = msg.get("type")

            if msg_type == "heartbeat":
                meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {
                    k: msg[k] for k in ("ollama_online", "models", "version") if k in msg
                }
                connector_manager.update_heartbeat(user_id, meta)
                await websocket.send_text(json.dumps({"type": "heartbeat_ack", "timestamp": time.time()}))
            elif msg_type in ("inference_response", "task_result"):
                task_id = msg.get("task_id")
                if task_id:
                    connector_manager.resolve_task(task_id, msg_raw)
    except WebSocketDisconnect:
        logger.info(f"Local connector disconnected for user '{user_id}'.")
    except Exception as e:
        logger.warning(f"Connector WebSocket error for user '{user_id}': {e}")
    finally:
        connector_manager.unregister(user_id)


@router.get("/mlops", response_model=BaseResponse)
def mlops_endpoint():
    # No real experiment-tracking/drift-detection/deployment system exists in
    # this codebase yet - returning fake "Healthy"/drift numbers here would be
    # exactly the fabricated-success pattern this audit is meant to remove.
    raise HTTPException(status_code=501, detail="MLOps monitoring (drift detection, deployment tracking) is not implemented yet.")


@router.post("/start-workflow", response_model=BaseResponse)
def start_workflow_endpoint(
    req: DatasetRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permission(Permission.MODEL_TRAIN)),
):
    current_user_id.set(current_user.id)
    current_user_role.set(current_user.role or "user")
    user_id = current_user.id
    db = SessionLocal()
    try:
        ds, _ = _latest_dataset_and_run(db, req.dataset_name)
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")
        target_owner = ds.owner_id or user_id
    finally:
        db.close()

    try:
        orchestrator = PipelineOrchestrator()
        run_id = orchestrator.start_pipeline(user_id=target_owner)
        global_input = {"dataset_name": req.dataset_name}
        background_tasks.add_task(orchestrator.run_full_pipeline, run_id, global_input)
        return BaseResponse(status="success", message="Workflow started in background.", data={"run_id": run_id})
    except Exception as e:
        logger.error(f"Error starting workflow: {str(e)}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/workflow-status", response_model=BaseResponse)
def workflow_status(run_id: str, current_user: User = Depends(set_user_context)):
    db = SessionLocal()
    try:
        run = db.query(WorkflowRun).filter_by(id=run_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")

        # Tenant isolation & authorization check
        if not is_admin_role(current_user.role) and run.owner_id != current_user.id:
            raise HTTPException(status_code=403, detail="Forbidden: You do not have permission to view this run.")

        stages = db.query(PipelineStage).filter_by(run_id=run_id).order_by(PipelineStage.step_order).all()
        stages_data = [
            {
                "agent_name": stage.agent_name,
                "status": stage.status,
                "execution_time_sec": stage.execution_time,
                "memory_usage_mb": stage.memory_usage_mb,
                "errors": stage.errors,
                "step_order": stage.step_order,
            }
            for stage in stages
        ]
        data = {
            "run_id": run.id,
            "overall_status": run.status,
            "execution_time_total": run.execution_time,
            "stages": stages_data,
        }
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


@router.get("/dashboard-metrics", response_model=BaseResponse)
def dashboard_metrics_endpoint(current_user: User = Depends(set_user_context)):
    db = SessionLocal()
    try:
        user_id = current_user.id or current_user_id.get() or "guest_user"
        query = db.query(WorkflowRun)
        if user_id not in ("guest_user", "default", "default-user"):
            latest_run = query.filter_by(owner_id=user_id).order_by(WorkflowRun.created_at.desc()).first()
        else:
            latest_run = query.order_by(WorkflowRun.created_at.desc()).first()
        active_dataset = None
        best_model = None
        model_accuracy = None
        workflow_state = "Idle"

        if latest_run:
            workflow_state = {
                "completed": "Completed",
                "failed": "Failed",
                "running": "Processing",
                "started": "Processing",
            }.get(latest_run.status, latest_run.status)

            if latest_run.dataset_id:
                dataset = db.query(Dataset).filter_by(id=latest_run.dataset_id).first()
                active_dataset = dataset.name if dataset else None

            training = _stage_result(db, latest_run.id, "TrainingAgent")
            evaluation = _stage_result(db, latest_run.id, "EvaluationAgent")
            if training:
                best_model = training.get("model_type") or training.get("model_id")
            if evaluation:
                model_accuracy = evaluation.get("accuracy", evaluation.get("r2"))

        registry = ModelRegistry.get_registry()

        # Real per-stage progress for the latest run, so the dashboard's
        # "Current Workflow Progress" bar reflects the actual pipeline instead
        # of the previously-hardcoded all-"Completed" fallback the frontend
        # fell back to on every load (the old /workflow-status call required a
        # run_id the frontend never had, so it 422'd and silently kept the
        # fake data every single time).
        stages_out = []
        if latest_run:
            stages = (
                db.query(PipelineStage)
                .filter_by(run_id=latest_run.id)
                .order_by(PipelineStage.step_order)
                .all()
            )
            stages_out = [
                {
                    "agent_name": stage.agent_name,
                    "status": stage.status,
                    "duration": stage.execution_time,
                }
                for stage in stages
            ]

        data = {
            "active_dataset": active_dataset,
            "best_model": best_model,
            "model_accuracy": model_accuracy,
            "workflow_state": workflow_state,
            "stages": stages_out,
            "ollama_status": "Online" if registry["has_local_llm"] else "Offline",
            "gemini_status": "Online" if registry["gemini_available"] else "Offline",
        }
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


@router.post("/demo/load", response_model=BaseResponse)
def load_demo_endpoint(dataset_type: str):
    raise HTTPException(status_code=501, detail="No bundled demo dataset is available yet.")


@router.get("/system-health", response_model=BaseResponse)
def system_health_endpoint():
    hardware = HardwareDetector.scan()
    registry = ModelRegistry.get_registry()
    data = {
        **hardware,
        "ollama": {
            "online": registry["has_local_llm"],
            "models": registry["local_ollama_models"],
        },
        "gemini_configured": registry["gemini_available"],
    }
    return BaseResponse(status="success", message="OK", data=data)


@router.get("/storage", response_model=BaseResponse)
def storage_endpoint(current_user: User = Depends(get_current_admin)):
    """Real disk usage for the persistent OS Agentix data directories."""
    data_root = str(get_data_root())
    upload_dir = str(get_temp_uploads_dir())
    used_by_data_bytes = 0
    for target_dir in {data_root, upload_dir}:
        if os.path.isdir(target_dir):
            for root, _dirs, files in os.walk(target_dir):
                for name in files:
                    try:
                        used_by_data_bytes += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        pass
    disk_total, _disk_used, disk_free = shutil.disk_usage(data_root if os.path.isdir(data_root) else ".")
    return BaseResponse(
        status="success",
        message="OK",
        data={
            "used_gb": round(used_by_data_bytes / (1024 ** 3), 2),
            "total_gb": round(disk_total / (1024 ** 3), 2),
            "free_gb": round(disk_free / (1024 ** 3), 2),
        },
    )


@router.get("/model-registry", response_model=BaseResponse)
def model_registry_endpoint():
    return BaseResponse(status="success", message="OK", data=ModelRegistry.get_registry())


@router.get("/experiment-runs", response_model=BaseResponse)
def experiment_runs_endpoint(dataset_name: Optional[str] = None, current_user: User = Depends(set_user_context)):
    db = SessionLocal()
    try:
        is_admin = is_admin_role(current_user.role)
        query = db.query(WorkflowRun)
        if not is_admin:
            if current_user.id in PLACEHOLDER_USER_IDS:
                query = query.filter(WorkflowRun.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                query = query.filter_by(owner_id=current_user.id)
        if dataset_name:
            dataset, _ = _latest_dataset_and_run(db, dataset_name)
            if not dataset:
                return BaseResponse(status="success", message="OK", data=[])
            query = query.filter_by(dataset_id=dataset.id)
        runs = query.order_by(WorkflowRun.created_at.desc()).limit(50).all()

        data = []
        for run in runs:
            evaluation = _stage_result(db, run.id, "EvaluationAgent") or {}
            training = _stage_result(db, run.id, "TrainingAgent") or {}
            ds = db.query(Dataset).filter_by(id=run.dataset_id).first() if run.dataset_id else None
            score = training.get("best_score") or evaluation.get("accuracy") or evaluation.get("r2")
            data.append({
                "run_id": run.id,
                "dataset_name": ds.name if ds else "Unknown Dataset",
                "dataset": ds.name if ds else "Unknown Dataset",
                "best_model": training.get("best_model") or training.get("model_type") or "AutoML Pipeline",
                "model": training.get("best_model") or training.get("model_type") or "AutoML Pipeline",
                "task_type": training.get("problem_type") or (ds.problem_type if ds else "tabular"),
                "accuracy": score,
                "status": run.status,
                "created_at": run.created_at.isoformat() if run.created_at else None,
                "timestamp": run.created_at.strftime("%Y-%m-%d %H:%M") if run.created_at else None,
                "execution_time": run.execution_time,
                "metrics": evaluation,
            })
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


@router.get("/dataset-versions", response_model=BaseResponse)
def dataset_versions_endpoint(dataset_name: str, current_user: User = Depends(set_user_context)):
    from core.models.models import DatasetVersion

    db = SessionLocal()
    try:
        ds, _ = _latest_dataset_and_run(db, dataset_name)
        if not ds:
            return BaseResponse(status="success", message="OK", data={"versions": []})
        versions = (
            db.query(DatasetVersion)
            .filter_by(dataset_id=ds.id)
            .order_by(DatasetVersion.version_number.desc())
            .all()
        )
        if not versions:
            return BaseResponse(
                status="success",
                message="OK",
                data={
                    "versions": [
                        {
                            "id": ds.id,
                            "version_number": 1,
                            "summary": "Initial ingested snapshot",
                            "rows": ds.rows,
                            "columns": ds.columns,
                            "created_at": ds.created_at.isoformat() if ds.created_at else None,
                        }
                    ]
                },
            )
        return BaseResponse(
            status="success",
            message="OK",
            data={
                "versions": [
                    {
                        "id": v.id,
                        "version_number": v.version_number,
                        "summary": v.summary,
                        "rows": v.rows,
                        "columns": v.columns,
                        "created_at": v.created_at.isoformat() if v.created_at else None,
                    }
                    for v in versions
                ]
            },
        )
    finally:
        db.close()


@router.post("/dataset-versions/rollback", response_model=BaseResponse)
def rollback_dataset_version_endpoint(req: DatasetRequest, version: int):
    raise HTTPException(status_code=501, detail="Dataset versioning is not implemented yet.")


@router.get("/benchmark-stats", response_model=BaseResponse)
def benchmark_stats_endpoint(current_user: User = Depends(set_user_context)):
    db = SessionLocal()
    try:
        is_admin = is_admin_role(current_user.role)
        ds_q = db.query(Dataset)
        run_q = db.query(WorkflowRun)
        if not is_admin:
            ds_q = ds_q.filter(Dataset.owner_id == current_user.id)
            run_q = run_q.filter(WorkflowRun.owner_id == current_user.id)

        total_datasets = ds_q.count()
        total_experiments = run_q.count()
        if is_admin:
            total_strategy_reasonings = db.query(PipelineStage).filter_by(status="completed").count()
        else:
            total_strategy_reasonings = (
                db.query(PipelineStage)
                .join(WorkflowRun, PipelineStage.run_id == WorkflowRun.id)
                .filter(WorkflowRun.owner_id == current_user.id, PipelineStage.status == "completed")
                .count()
            )

        top_runs = (
            run_q.filter(WorkflowRun.status == "completed")
            .order_by(WorkflowRun.created_at.desc())
            .limit(20)
            .all()
        )
        scored = []
        for run in top_runs:
            training = _stage_result(db, run.id, "TrainingAgent")
            evaluation = _stage_result(db, run.id, "EvaluationAgent")
            if not training or not evaluation:
                continue
            score = evaluation.get("accuracy", evaluation.get("r2"))
            if score is None:
                continue
            dataset = db.query(Dataset).filter_by(id=run.dataset_id).first() if run.dataset_id else None
            scored.append({
                "dataset": dataset.name if dataset else "dataset",
                "model": training.get("model_type", "Model"),
                "cv_score": score,
            })
        top_experiments = sorted(scored, key=lambda e: e["cv_score"], reverse=True)[:4]

        data = {
            "total_benchmark_datasets": total_datasets,
            "total_experiments": total_experiments,
            "total_strategy_reasonings": total_strategy_reasonings,
            "top_experiments": top_experiments,
        }
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()


@router.get("/recent-activity", response_model=BaseResponse)
def recent_activity_endpoint(current_user: User = Depends(set_user_context)):
    db = SessionLocal()
    try:
        query = db.query(WorkflowRun)
        if not is_admin_role(current_user.role):
            if current_user.id in PLACEHOLDER_USER_IDS:
                query = query.filter(WorkflowRun.owner_id.in_(PLACEHOLDER_USER_IDS))
            else:
                query = query.filter_by(owner_id=current_user.id)
        runs = query.order_by(WorkflowRun.created_at.desc()).limit(10).all()
        data = []
        for run in runs:
            dataset = db.query(Dataset).filter_by(id=run.dataset_id).first() if run.dataset_id else None
            name = dataset.name if dataset else "dataset"
            if run.status == "completed":
                action = f"Finished processing '{name}'"
            elif run.status == "failed":
                action = f"Failed while processing '{name}'"
            else:
                action = f"Started processing '{name}'"
            data.append({"id": run.id, "action": action, "createdAt": run.created_at.isoformat()})
        return BaseResponse(status="success", message="OK", data=data)
    finally:
        db.close()
