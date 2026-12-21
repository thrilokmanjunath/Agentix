"""
Agentix AutoML Engine - Model Execution and Benchmark Orchestrator
Executes leak-free multi-candidate CV training, real SHAP attribution,
metric computation, artifact persistence, and leaderboard generation.
"""

import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier, DummyRegressor
from sklearn.inspection import permutation_importance
from sklearn.model_selection import KFold, StratifiedKFold, TimeSeriesSplit
from sklearn.preprocessing import StandardScaler

from core.automl.evaluator import ModelEvaluator
from core.automl.preprocessing import LeakFreePreprocessor, PreprocessedSplit
from core.automl.registry import algorithm_registry
from core.automl.selector import candidate_selector
from core.automl.types import (
    AutoMLSummary,
    CandidateEvaluationResult,
    TaskType,
)
from core.paths import get_automl_models_dir

logger = logging.getLogger("agentix_v2")


class AutoMLEngine:
    """
    Core execution engine for Agentix AutoML.
    Orchestrates profiling, candidate selection, leak-free CV training,
    SHAP feature attribution, and persisted model artifacts.
    """

    def __init__(
        self,
        registry=algorithm_registry,
        selector=candidate_selector,
        evaluator=ModelEvaluator,
    ):
        self.registry = registry
        self.selector = selector
        self.evaluator = evaluator

    def run_automl(
        self,
        df: pd.DataFrame,
        dataset_name: str,
        target_column: Optional[str] = None,
        explicit_task: Optional[str] = None,
        selected_algorithm_ids: Optional[List[str]] = None,
        max_candidates: int = 5,
        cv_folds: int = 3,
        random_state: int = 42,
    ) -> AutoMLSummary:
        """Executes end-to-end AutoML pipeline with leak-free CV and SHAP attribution."""
        start_time = time.time()

        profile = self.selector.profile_dataframe(
            df, target_column=target_column, explicit_task=explicit_task
        )
        task_type = profile.task_type
        target = profile.target_column

        recommendations, _ = self.selector.select_candidates(
            profile, max_recommended=max_candidates, user_selected_ids=selected_algorithm_ids
        )

        if selected_algorithm_ids:
            target_algorithms = [
                r for r in recommendations if r.algorithm_id in selected_algorithm_ids
            ]
            if not target_algorithms:
                target_algorithms = [r for r in recommendations if r.is_recommended][:max_candidates]
        else:
            target_algorithms = [r for r in recommendations if r.is_recommended][:max_candidates]

        if not target_algorithms and recommendations:
            target_algorithms = [recommendations[0]]

        split = LeakFreePreprocessor.prepare_data(
            df, task_type=task_type, target_column=target, random_state=random_state
        )

        if task_type == TaskType.CLASSIFICATION:
            primary_metric_name = "f1_score"
            higher_is_better = True
        elif task_type == TaskType.REGRESSION:
            primary_metric_name = "r2"
            higher_is_better = True
        elif task_type == TaskType.CLUSTERING:
            primary_metric_name = "silhouette_score"
            higher_is_better = True
        elif task_type == TaskType.DIMENSIONALITY_REDUCTION:
            primary_metric_name = "explained_variance_ratio_sum"
            higher_is_better = True
        else:
            primary_metric_name = "mae"
            higher_is_better = False

        leaderboard: List[CandidateEvaluationResult] = []
        for rec in target_algorithms:
            algo_meta = self.registry.get_metadata(rec.algorithm_id)
            if not algo_meta:
                continue
            try:
                res = self._train_and_evaluate_candidate(
                    algo_id=rec.algorithm_id,
                    algo_meta=algo_meta,
                    split=split,
                    task_type=task_type,
                    primary_metric_name=primary_metric_name,
                    is_baseline=rec.is_baseline,
                    cv_folds=cv_folds,
                    random_state=random_state,
                )
                leaderboard.append(res)
            except Exception as e:
                logger.warning(f"Candidate {rec.algorithm_id} failed: {e}")
                leaderboard.append(
                    CandidateEvaluationResult(
                        algorithm_id=rec.algorithm_id,
                        algorithm_name=rec.algorithm_name,
                        task_type=task_type,
                        tier=rec.tier,
                        is_best=False,
                        is_baseline=rec.is_baseline,
                        primary_metric_name=primary_metric_name,
                        primary_metric_value=0.0,
                        metrics={},
                        fit_time_sec=0.0,
                        status="failed",
                        error_message=str(e),
                    )
                )

        successful_models = [m for m in leaderboard if m.status == "success"]
        best_algorithm_id = None
        best_feature_importances: Dict[str, float] = {}
        best_y_pred = None
        best_model_obj = None
        attribution_method = "none"
        artifact_path: Optional[str] = None

        if successful_models:
            # Choose the winner on the cross-validated score from the training
            # split, not on the hold-out score: picking by the test split and then
            # reporting that same split as the estimate is optimistically biased.
            # The hold-out score breaks ties and covers candidates without CV.
            def _selection_key(x):
                fallback = -9999.0 if higher_is_better else 9999.0
                cv = x.cv_mean if x.cv_mean is not None else x.primary_metric_value
                hold = x.primary_metric_value
                return (cv if cv is not None else fallback, hold if hold is not None else fallback)

            successful_models.sort(key=_selection_key, reverse=higher_is_better)
            best_cand = successful_models[0]
            best_cand.is_best = True
            best_model_name = best_cand.algorithm_name
            best_algorithm_id = best_cand.algorithm_id
            best_score = best_cand.primary_metric_value
            best_y_pred = getattr(best_cand, "_y_pred", None)
            best_model_obj = getattr(best_cand, "_fitted_model", None)

            # Compute genuine SHAP on winning model when supported, or label fallback accurately
            shap_imp, shap_method = self._compute_shap_importances(
                best_model_obj,
                split.feature_names,
                X_train=split.X_train,
                X_test=split.X_test,
                y_test=split.y_test,
                task_type=task_type,
            )
            if shap_imp:
                best_feature_importances = shap_imp
                attribution_method = shap_method
            else:
                best_feature_importances = best_cand.feature_importances or {}
                attribution_method = getattr(best_cand, "_attribution_method", "model_native")

            if best_model_obj is not None:
                try:
                    models_dir = get_automl_models_dir()
                    safe_ds = re.sub(r"[^A-Za-z0-9._-]+", "_", dataset_name or "dataset")[:48]
                    out_file = (models_dir / f"{safe_ds}_{uuid.uuid4().hex[:8]}.joblib").resolve()
                    joblib.dump(
                        {
                            "model": best_model_obj,
                            "task_type": task_type.value,
                            "best_model": best_model_name,
                            "best_algorithm_id": best_algorithm_id,
                            "primary_metric": primary_metric_name,
                            "target_column": target,
                            "raw_columns": split.raw_columns,
                            "feature_names": split.feature_names,
                            "encoding_spec": split.encoding_spec,
                            "imputer": split.imputer,
                            "scaler": split.scaler,
                            "label_encoder": split.label_encoder,
                            "target_scaler": split.target_scaler,
                            "classes": split.classes,
                            "attribution_method": attribution_method,
                        },
                        out_file,
                    )
                    artifact_path = str(out_file)
                except Exception as exc:
                    logger.warning(f"Failed saving AutoML model artifact: {exc}")
        else:
            best_model_name = "No model successfully trained"
            best_score = 0.0

        # Store candidates in ranked order (successful first, best first) so
        # every consumer sees the same order as the winner selection above.
        if successful_models:
            order = {id(m): i for i, m in enumerate(successful_models)}
            leaderboard.sort(key=lambda m: (0, order[id(m)]) if id(m) in order else (1, 0))

        total_exec_time = round(time.time() - start_time, 2)
        y_test_list = split.y_test.tolist() if split.y_test is not None and hasattr(split.y_test, "tolist") else None
        y_pred_list = (
            best_y_pred.tolist()
            if best_y_pred is not None and hasattr(best_y_pred, "tolist")
            else (list(best_y_pred) if best_y_pred is not None else None)
        )

        return AutoMLSummary(
            dataset_name=dataset_name,
            task_type=task_type,
            target_column=target,
            rows=profile.n_rows,
            cols=profile.n_features,
            features=split.feature_names,
            raw_columns=list(split.raw_columns or []),
            best_model=best_model_name,
            best_algorithm_id=best_algorithm_id,
            best_score=best_score,
            primary_metric=primary_metric_name,
            cv_folds=cv_folds,
            attribution_method=attribution_method,
            model_artifact_path=artifact_path,
            best_feature_importances=best_feature_importances,
            leaderboard=leaderboard,
            recommended_candidates=recommendations,
            y_test=y_test_list,
            y_pred=y_pred_list,
            execution_time_sec=total_exec_time,
        )

    def _run_cv_folds(
        self,
        algo_id: str,
        split: PreprocessedSplit,
        task_type: TaskType,
        primary_metric_name: str,
        cv_folds: int,
        random_state: int,
    ) -> Tuple[Optional[float], Optional[float]]:
        """Run leak-free k-fold CV strictly inside training partition."""
        if (
            task_type not in (TaskType.CLASSIFICATION, TaskType.REGRESSION, TaskType.TIME_SERIES)
            or split.raw_X_train is None
            or split.y_train is None
            or len(split.y_train) < 4
        ):
            return None, None

        n_samples = len(split.y_train)
        if task_type == TaskType.CLASSIFICATION:
            counts = np.bincount(split.y_train.astype(int))
            min_cls = int(np.min(counts[counts > 0])) if len(counts) > 0 else 2
            n_splits = min(max(2, cv_folds), min_cls, n_samples)
            if n_splits < 2:
                return None, None
            splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=random_state)
            iter_splits = splitter.split(split.raw_X_train, split.y_train)
        elif task_type == TaskType.TIME_SERIES:
            n_splits = min(max(2, cv_folds), max(2, n_samples // 3))
            if n_splits < 2:
                return None, None
            splitter = TimeSeriesSplit(n_splits=n_splits)
            iter_splits = splitter.split(split.raw_X_train)
        else:
            n_splits = min(max(2, cv_folds), n_samples)
            if n_splits < 2:
                return None, None
            splitter = KFold(n_splits=n_splits, shuffle=True, random_state=random_state)
            iter_splits = splitter.split(split.raw_X_train)

        fold_scores: List[float] = []
        for tr_idx, va_idx in iter_splits:
            if len(tr_idx) < 2 or len(va_idx) < 1:
                continue
            X_tr_raw = split.raw_X_train.iloc[tr_idx].reset_index(drop=True)
            X_va_raw = split.raw_X_train.iloc[va_idx].reset_index(drop=True)
            y_tr = split.y_train[tr_idx]
            y_va = split.y_train[va_idx]

            X_tr_fold, X_va_fold, _, _, _, _ = LeakFreePreprocessor.fit_transform_fold(X_tr_raw, X_va_raw)
            fold_model = self.registry.create_instance(algo_id)

            if task_type == TaskType.CLASSIFICATION:
                if len(np.unique(y_tr)) < 2:
                    continue
                fold_model.fit(X_tr_fold, y_tr)
                y_hat = fold_model.predict(X_va_fold)
                m = self.evaluator.evaluate_classification(y_true=y_va, y_pred=y_hat)
            elif task_type == TaskType.REGRESSION:
                if algo_id == "sgd_regressor":
                    ts = StandardScaler()
                    y_tr_s = ts.fit_transform(y_tr.reshape(-1, 1)).ravel()
                    fold_model.fit(X_tr_fold, y_tr_s)
                    y_hat = ts.inverse_transform(fold_model.predict(X_va_fold).reshape(-1, 1)).ravel()
                else:
                    fold_model.fit(X_tr_fold, y_tr)
                    y_hat = fold_model.predict(X_va_fold)
                m = self.evaluator.evaluate_regression(y_true=y_va, y_pred=y_hat)
            else:
                fold_model.fit(X_tr_fold, y_tr)
                y_hat = fold_model.predict(X_va_fold)
                m = self.evaluator.evaluate_time_series(y_true=y_va, y_pred=y_hat)

            score_val = m.get(primary_metric_name)
            if isinstance(score_val, (int, float)) and np.isfinite(score_val):
                fold_scores.append(float(score_val))

        if not fold_scores:
            return None, None
        return round(float(np.mean(fold_scores)), 4), round(float(np.std(fold_scores)), 4)

    def _train_and_evaluate_candidate(
        self,
        algo_id: str,
        algo_meta: Any,
        split: PreprocessedSplit,
        task_type: TaskType,
        primary_metric_name: str,
        is_baseline: bool,
        cv_folds: int,
        random_state: int,
    ) -> CandidateEvaluationResult:
        """Trains a single algorithm instance, runs leak-free CV folds, and computes held-out metrics."""
        cv_mean, cv_std = self._run_cv_folds(
            algo_id=algo_id,
            split=split,
            task_type=task_type,
            primary_metric_name=primary_metric_name,
            cv_folds=cv_folds,
            random_state=random_state,
        )

        fit_start = time.time()
        model = self.registry.create_instance(algo_id)

        X_train = split.X_train
        X_test = split.X_test
        y_train = split.y_train
        y_test = split.y_test

        metrics: Dict[str, Any] = {}
        y_pred = None

        if task_type == TaskType.CLASSIFICATION:
            model.fit(X_train, y_train)
            fit_time = round(time.time() - fit_start, 4)
            y_pred = model.predict(X_test)
            y_prob = None
            if hasattr(model, "predict_proba"):
                try:
                    y_prob = model.predict_proba(X_test)
                except Exception:
                    pass
            metrics = self.evaluator.evaluate_classification(
                y_true=y_test,
                y_pred=y_pred,
                y_prob=y_prob,
                classes=split.classes,
            )

        elif task_type == TaskType.REGRESSION:
            if algo_id == "sgd_regressor" and split.target_scaler is not None:
                y_train_scaled = split.target_scaler.transform(y_train.reshape(-1, 1)).ravel()
                model.fit(X_train, y_train_scaled)
                fit_time = round(time.time() - fit_start, 4)
                y_pred_scaled = model.predict(X_test)
                y_pred = split.target_scaler.inverse_transform(y_pred_scaled.reshape(-1, 1)).ravel()
            else:
                model.fit(X_train, y_train)
                fit_time = round(time.time() - fit_start, 4)
                y_pred = model.predict(X_test)
            metrics = self.evaluator.evaluate_regression(y_true=y_test, y_pred=y_pred)

        elif task_type == TaskType.CLUSTERING:
            labels = model.fit_predict(X_train)
            fit_time = round(time.time() - fit_start, 4)
            y_pred = labels
            metrics = self.evaluator.evaluate_clustering(X=X_train, labels=labels)

        elif task_type == TaskType.DIMENSIONALITY_REDUCTION:
            if hasattr(model, "fit_transform"):
                X_trans = model.fit_transform(X_train)
            else:
                X_trans = model.fit(X_train).transform(X_train)
            fit_time = round(time.time() - fit_start, 4)
            metrics = self.evaluator.evaluate_dimensionality_reduction(
                transformer=model, X_orig=X_train, X_trans=X_trans
            )

        elif task_type == TaskType.TIME_SERIES:
            model.fit(X_train, y_train)
            fit_time = round(time.time() - fit_start, 4)
            y_pred = model.predict(X_test)
            metrics = self.evaluator.evaluate_time_series(y_true=y_test, y_pred=y_pred)

        feature_importances = self._extract_feature_importances(
            model,
            split.feature_names,
            X_test=X_test,
            y_test=y_test,
            task_type=task_type,
        )

        primary_val = metrics.get(primary_metric_name)
        if primary_val is None:
            primary_val = metrics.get("accuracy") or metrics.get("mae") or 0.0

        res = CandidateEvaluationResult(
            algorithm_id=algo_id,
            algorithm_name=algo_meta.name,
            task_type=task_type,
            tier=algo_meta.tier,
            is_best=False,
            is_baseline=is_baseline,
            primary_metric_name=primary_metric_name,
            primary_metric_value=float(primary_val),
            metrics=metrics,
            fit_time_sec=fit_time,
            cv_mean=cv_mean,
            cv_std=cv_std,
            feature_importances=feature_importances,
            status="success",
        )
        res._y_pred = y_pred
        res._fitted_model = model
        res._attribution_method = "model_native" if (hasattr(model, "feature_importances_") or hasattr(model, "coef_")) else "permutation_importance"
        return res

    @staticmethod
    def _normalize_feature_vector(raw_scores: np.ndarray, feature_names: List[str]) -> Dict[str, float]:
        arr = np.asarray(raw_scores, dtype=float)
        arr = np.where(np.isfinite(arr), np.maximum(arr, 0.0), 0.0)
        total = float(np.sum(arr))
        if total <= 0.0:
            return {}
        norm = arr / total
        mapped = {name: round(float(val), 4) for name, val in zip(feature_names, norm) if float(val) > 0.0}
        return dict(sorted(mapped.items(), key=lambda kv: kv[1], reverse=True)[:25])

    def _compute_shap_importances(
        self,
        model: Any,
        feature_names: List[str],
        X_train: Optional[np.ndarray],
        X_test: Optional[np.ndarray],
        y_test: Optional[np.ndarray],
        task_type: TaskType,
    ) -> Tuple[Dict[str, float], str]:
        """Compute genuine SHAP mean(|shap_value|) when supported by shap.TreeExplainer / LinearExplainer."""
        if (
            model is None
            or not feature_names
            or X_test is None
            or len(X_test) == 0
            or isinstance(model, (DummyClassifier, DummyRegressor))
            or task_type not in (TaskType.CLASSIFICATION, TaskType.REGRESSION, TaskType.TIME_SERIES)
        ):
            return {}, "none"

        try:
            import shap

            sample_x = X_test[: min(len(X_test), 300)]
            bg_x = X_train[: min(len(X_train), 100)] if X_train is not None and len(X_train) > 0 else sample_x

            cls_name = type(model).__name__
            is_tree = any(
                k in cls_name
                for k in ("Forest", "Tree", "XGB", "LGBM", "CatBoost", "GradientBoosting", "ExtraTrees")
            )
            is_linear = any(k in cls_name for k in ("Linear", "Ridge", "Lasso", "Logistic", "ElasticNet"))

            shap_vals = None
            method_label = "none"
            if is_tree and hasattr(model, "feature_importances_"):
                explainer = shap.TreeExplainer(model)
                shap_vals = explainer.shap_values(sample_x)
                method_label = "shap_tree"
            elif is_linear and hasattr(model, "coef_"):
                explainer = shap.LinearExplainer(model, bg_x)
                shap_vals = explainer.shap_values(sample_x)
                method_label = "shap_linear"

            if shap_vals is not None:
                if isinstance(shap_vals, list):
                    stacked = np.mean([np.abs(np.asarray(sv, dtype=float)) for sv in shap_vals], axis=0)
                else:
                    arr = np.asarray(shap_vals, dtype=float)
                    if arr.ndim == 3:
                        stacked = np.mean(np.abs(arr), axis=2)
                    else:
                        stacked = np.abs(arr)
                mean_abs = np.mean(stacked, axis=0)
                if len(mean_abs) == len(feature_names):
                    imp = self._normalize_feature_vector(mean_abs, feature_names)
                    if imp:
                        return imp, method_label
        except Exception as exc:
            logger.debug(f"SHAP explainer fallback for {type(model).__name__}: {exc}")

        return {}, "none"

    def _extract_feature_importances(
        self,
        model: Any,
        feature_names: List[str],
        X_test: Optional[np.ndarray] = None,
        y_test: Optional[np.ndarray] = None,
        task_type: Optional[TaskType] = None,
    ) -> Dict[str, float]:
        """Extracts normalized feature importances via native attributes, permutation importance, or loadings."""
        importances: Dict[str, float] = {}
        if not feature_names or isinstance(model, (DummyClassifier, DummyRegressor)):
            return importances

        if hasattr(model, "feature_importances_"):
            try:
                imp = self._normalize_feature_vector(model.feature_importances_, feature_names)
                if imp:
                    return imp
            except Exception:
                pass

        if hasattr(model, "coef_"):
            try:
                coef = np.atleast_2d(model.coef_)
                imp = self._normalize_feature_vector(np.mean(np.abs(coef), axis=0), feature_names)
                if imp:
                    return imp
            except Exception:
                pass

        if (
            X_test is not None
            and y_test is not None
            and len(X_test) >= 2
            and len(y_test) == len(X_test)
            and hasattr(model, "predict")
        ):
            try:
                if len(X_test) > 300:
                    rng = np.random.default_rng(42)
                    idx = rng.choice(len(X_test), size=300, replace=False)
                    X_eval = X_test[idx]
                    y_eval = y_test[idx]
                else:
                    X_eval = X_test
                    y_eval = y_test

                scoring = "accuracy" if task_type == TaskType.CLASSIFICATION else "neg_mean_absolute_error"
                perm = permutation_importance(
                    model,
                    X_eval,
                    y_eval,
                    n_repeats=3,
                    random_state=42,
                    scoring=scoring,
                    n_jobs=1,
                )
                imp = self._normalize_feature_vector(perm.importances_mean, feature_names)
                if imp:
                    return imp
            except Exception as exc:
                logger.debug(f"Permutation importance skipped for {type(model).__name__}: {exc}")

        if hasattr(model, "components_"):
            try:
                comps = np.atleast_2d(model.components_)
                if comps.shape[1] == len(feature_names):
                    imp = self._normalize_feature_vector(np.mean(np.abs(comps), axis=0), feature_names)
                    if imp:
                        return imp
            except Exception:
                pass

        if hasattr(model, "cluster_centers_"):
            try:
                centers = np.atleast_2d(model.cluster_centers_)
                if centers.shape[0] > 1 and centers.shape[1] == len(feature_names):
                    imp = self._normalize_feature_vector(np.std(centers, axis=0), feature_names)
                    if imp:
                        return imp
            except Exception:
                pass

        return importances


automl_engine = AutoMLEngine()
