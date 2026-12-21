import os
import traceback
import pandas as pd
import numpy as np
from typing import Any, Dict, List, Optional
from pydantic import BaseModel
from core.agents.base import BaseAgent
from core.services.data_service import data_service
from core.engines.base import ProcessingEngine
import logging
logger = logging.getLogger("agentix_v2")
from sklearn.linear_model import SGDClassifier, SGDRegressor
from sklearn.model_selection import train_test_split
from sklearn.metrics import accuracy_score, f1_score, mean_absolute_error, mean_squared_error, r2_score
from sklearn.preprocessing import StandardScaler, LabelEncoder

class PipelineInput(BaseModel):
    dataset_name: str
    file_path: Optional[str] = None
    user_id: Optional[str] = "guest_user"

class PipelineOutput(BaseModel):
    status: str
    message: str
    result: Dict[str, Any]

# 1. Upload Agent
class UploadAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        if validated_data.file_path and not os.path.exists(validated_data.file_path):
            raise FileNotFoundError(f"File not found: {validated_data.file_path}")
        return PipelineOutput(status="success", message="Uploaded successfully", result={"file_path": validated_data.file_path})
        
    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass

# 2. Parser Agent
class ParserAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data

    @staticmethod
    def _try_stream_jsonl(file_path: str, parquet_path: str, ingest: Dict[str, Any]) -> bool:
        from core import jobs
        from core.engines.columnar import StreamingUnsupported, jsonl_to_parquet

        try:
            ingest.update(jsonl_to_parquet(file_path, parquet_path, should_stop=jobs.is_cancelled,
                                           on_progress=jobs.stage_progress_callback("ParserAgent")))
            return True
        except StreamingUnsupported as exc:
            logger.info(f"[ParserAgent] JSONL needs the pandas loader ({exc}); falling back")
            return False
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        from core import jobs
        from core.engines.columnar import (
            JSONL_STREAM_MIN_BYTES,
            ShortRowsDetected,
            StreamingUnsupported,
            csv_to_parquet,
            jsonl_to_parquet,
            ml_max_rows,
            parquet_shape,
            parquet_to_parquet,
            sample_parquet,
        )
        from core.engines.format_detector import DatasetFormat, FormatDetector

        file_path = validated_data.file_path
        parquet_path = f"{file_path}.parquet"
        ingest: Dict[str, Any] = {}

        meta = FormatDetector.validate_and_detect(file_path)
        if meta.format in (DatasetFormat.CSV, DatasetFormat.TSV):
            # Streaming Arrow conversion: bounded memory regardless of file size.
            delimiter = meta.delimiter or ("," if meta.format == DatasetFormat.CSV else "\t")
            try:
                ingest = csv_to_parquet(
                    file_path, parquet_path, delimiter=delimiter, encoding=meta.encoding or "utf-8",
                    should_stop=jobs.is_cancelled, on_progress=jobs.stage_progress_callback("ParserAgent"),
                )
                ingest["engine"] = "arrow-streaming"
            except ShortRowsDetected:
                # Rows with missing trailing fields: pandas pads them with NaN.
                # Keep exact semantics via the format-specific loader.
                data_obj = engine.load_dataset(file_path)
                engine.save_dataset(data_obj, parquet_path)
                del data_obj
                ingest = {"engine": f"{type(engine).__name__} (short-row fallback)"}
        elif meta.format == DatasetFormat.PARQUET:
            ingest = parquet_to_parquet(
                file_path, parquet_path, should_stop=jobs.is_cancelled,
                on_progress=jobs.stage_progress_callback("ParserAgent"),
            )
        elif (meta.format == DatasetFormat.JSONL or getattr(meta, "json_subtype", None) == "lines") and \
                os.path.getsize(file_path) >= JSONL_STREAM_MIN_BYTES and self._try_stream_jsonl(file_path, parquet_path, ingest):
            pass
        else:
            # JSON arrays / XLSX / small JSONL keep the format-specific loaders.
            data_obj = engine.load_dataset(file_path)
            engine.save_dataset(data_obj, parquet_path)
            del data_obj
            ingest["engine"] = type(engine).__name__

        rows, cols = parquet_shape(parquet_path)
        import pyarrow.parquet as pq
        target_column = pq.ParquetFile(parquet_path).schema_arrow.names[-1]

        # Canonical full-fidelity copy (preview, profiling, reports) vs. the
        # working copy for cleaning/FE/AutoML: above AGENTIX_ML_MAX_ROWS the
        # working copy is a uniform random sample, reported explicitly.
        working_path = parquet_path
        sample_info = {"sampled": False, "rows": rows, "source_rows": rows}
        cap = ml_max_rows()
        if rows > cap:
            working_path = f"{parquet_path}.mlsample.parquet"
            sample_info = sample_parquet(parquet_path, working_path, cap)

        size_bytes = os.path.getsize(file_path) if file_path and os.path.exists(file_path) else 0
        data_service.store_dataset(
            validated_data.dataset_name,
            {
                "parquet_path": working_path,
                "raw_parquet_path": parquet_path,
                "target_column": target_column,
                "rows": rows,
                "columns": cols,
                "size_bytes": size_bytes,
                "ml_sample": sample_info,
            },
            change_summary="Parsed dataset to parquet",
        )
        return PipelineOutput(status="success", message="Parsed and stored as Parquet", result={
            "rows": rows,
            "cols": cols,
            "parquet_path": parquet_path,
            "target_column": target_column,
            "ingestion": ingest,
            "ml_working_set": sample_info,
        })

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass


_NUMERIC_TEXT_SHARE = 0.95


def _is_text(series: pd.Series) -> bool:
    """True for text columns under pandas 2 (object / "string") and pandas 3 ("str")."""
    return not pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series) and (
        pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)
    )


def _coerce_numeric_text_columns(df: pd.DataFrame, exclude: set) -> Dict[str, Any]:
    """Turn text columns that are really numbers into numbers, in place.

    Exports often write a number column with a few blank cells (" "), so the
    whole column arrives as text and was then one-hot or frequency encoded as if
    it were a category (seen on the churn file's TotalCharges). A column is
    converted when at least 95% of its non-blank values parse as numbers; the
    blanks become missing values and are reported.
    """
    changed: Dict[str, Any] = {}
    for col in df.columns:
        if col in exclude or not _is_text(df[col]):
            continue
        text = df[col].astype("string").str.strip()
        blank = text.isna() | (text == "")
        non_blank = int((~blank).sum())
        if non_blank == 0:
            continue
        parsed = pd.to_numeric(text.where(~blank), errors="coerce")
        ok = int(parsed.notna().sum())
        if ok / non_blank >= _NUMERIC_TEXT_SHARE:
            df[col] = parsed.astype(float)
            changed[col] = {
                "blank_to_missing": int((blank & df[col].isna()).sum()),
                "unparseable_to_missing": int(non_blank - ok),
            }
    return changed


def _identifier_columns(df: pd.DataFrame, exclude: set) -> List[str]:
    """Columns that only name a row (customer IDs, UUIDs) and carry no signal.

    Text columns where nearly every value is distinct, and integer columns whose
    name says ``id`` with every value distinct. Kept in the data and the
    profile; left out of modelling only.
    """
    n = len(df)
    if n < 50:
        return []
    out: List[str] = []
    for col in df.columns:
        if col in exclude:
            continue
        s = df[col]
        uniq = s.nunique(dropna=True)
        name = str(col).lower()
        if _is_text(s):
            if uniq >= 0.9 * n:
                out.append(col)
        elif pd.api.types.is_integer_dtype(s) and uniq == n and (name == "id" or name.endswith("_id") or name.endswith("id")):
            out.append(col)
    return out


# 4. Cleaning Agent
class CleaningAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        dataset_info = data_service.get_dataset(validated_data.dataset_name)
        parquet_path = dataset_info["parquet_path"]
        
        df = engine.compute(engine.load_dataset(parquet_path))
        target_column = dataset_info.get("target_column")

        numeric_coercions = _coerce_numeric_text_columns(df, exclude={target_column} if target_column else set())
        identifier_columns = _identifier_columns(df, exclude={target_column} if target_column else set())

        # The model gets the typed data WITHOUT these fills: AutoML's own
        # imputer and encoders are fitted on the training split only, so filling
        # here (with statistics that include the test rows) would leak.
        model_input_path = f"{parquet_path}.model_input.parquet"
        engine.save_dataset(df.drop(columns=identifier_columns), model_input_path)

        num_cols = df.select_dtypes(include=[np.number]).columns
        cat_cols = df.select_dtypes(exclude=[np.number]).columns

        # Justify the imputation strategy per column instead of a blind constant fill,
        # which corrupts numeric columns with impossible values (e.g. age/income = 0).
        imputation: Dict[str, Any] = {}
        for col in num_cols:
            missing_count = int(df[col].isna().sum())
            if missing_count == 0:
                continue
            if missing_count == len(df):
                # Column has zero observed values - mean()/median() are themselves NaN
                # here (no data to average), so fillna(NaN) is a silent no-op that would
                # otherwise be reported as a successful fill. Report the true state
                # instead of a false "filled: N" success claim.
                imputation[col] = {
                    "method": "none",
                    "filled": 0,
                    "reason": "column has no observed values at all; no mean/median could be computed, so it was left as-is",
                }
                continue
            skew = df[col].skew()
            skew = 0.0 if pd.isna(skew) else float(skew)
            if abs(skew) > 0.5:
                fill_value = df[col].median()
                method, reason = "median", f"skew={skew:.2f} exceeds 0.5, median is robust to the skew"
            else:
                fill_value = df[col].mean()
                method, reason = "mean", f"skew={skew:.2f} is near-symmetric, mean is representative"
            df[col] = df[col].fillna(fill_value)
            imputation[col] = {"method": method, "filled": missing_count, "reason": reason}

        for col in cat_cols:
            missing_count = int(df[col].isna().sum())
            if missing_count == 0:
                continue
            mode_series = df[col].mode(dropna=True)
            fill_value = mode_series.iloc[0] if not mode_series.empty else "Unknown"
            df[col] = df[col].fillna(fill_value)
            imputation[col] = {"method": "mode", "filled": missing_count, "reason": f"categorical column, most frequent value is '{fill_value}'"}

        new_parquet_path = f"{parquet_path}.cleaned.parquet"
        engine.save_dataset(df, new_parquet_path)

        # Merge rather than replace - overwriting would silently drop
        # target_column (set by ParserAgent), breaking target selection
        # further down the pipeline.
        data_service.store_dataset(
            validated_data.dataset_name,
            {**dataset_info, "parquet_path": new_parquet_path, "model_input_path": model_input_path, "identifier_columns": identifier_columns},
            change_summary="Cleaned dataset",
        )
        return PipelineOutput(status="success", message="Cleaning complete", result={
            "cleaned": True,
            "imputation": imputation,
            "numeric_coercions": numeric_coercions,
            "identifier_columns": identifier_columns,
        })

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass

# 5. EDA Agent
class EDAAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        dataset_info = data_service.get_dataset(validated_data.dataset_name)
        parquet_path = dataset_info["parquet_path"]
        df = engine.compute(engine.load_dataset(parquet_path))
        
        num_cols = df.select_dtypes(include=[np.number]).columns

        corr_matrix = {}
        if len(num_cols) > 1:
            df_sample = df[list(num_cols)].sample(frac=0.1) if len(df) > 1000 else df[list(num_cols)]
            corr = df_sample.corr().fillna(0).to_dict()
            corr_matrix = corr

        statistics = {}
        for col in num_cols:
            series = df[col].dropna()
            if series.empty:
                continue
            skew = series.skew()
            statistics[col] = {
                "mean": float(series.mean()),
                "std": float(series.std()) if len(series) > 1 else 0.0,
                "min": float(series.min()),
                "max": float(series.max()),
                "missing": int(df[col].isna().sum()),
                "skew": 0.0 if pd.isna(skew) else float(skew),
            }

        sample_info = dataset_info.get("ml_sample") or {}
        return PipelineOutput(status="success", message="EDA complete", result={
            "correlations": corr_matrix,
            "statistics": statistics,
            "computed_on_rows": int(len(df)),
            "sampled": bool(sample_info.get("sampled")),
            "source_rows": sample_info.get("source_rows", int(len(df))),
        })

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass

# 6. Feature Engineering Agent
class FeatureEngineeringAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        dataset_info = data_service.get_dataset(validated_data.dataset_name)
        parquet_path = dataset_info["parquet_path"]
        target_column = dataset_info.get("target_column")
        df = engine.compute(engine.load_dataset(parquet_path))

        # The target column must never be encoded/dropped here - it has to
        # reach TrainingAgent unchanged and by its original name. Encoding it
        # would also mean training on a mangled/derived version of the very
        # thing being predicted.
        cat_cols = df.select_dtypes(exclude=[np.number]).columns
        if target_column is not None:
            cat_cols = cat_cols.drop(target_column, errors="ignore")

        # One-hot encoding a column with many distinct values (e.g. a raw ID
        # or a per-row-unique timestamp string) creates one new column per
        # distinct value. On real-world messy data this explodes into tens
        # of thousands of columns, which then OOMs StandardScaler/training
        # downstream (confirmed: a 50K-row dataset with a near-unique ID
        # column drove this stage's memory past 2.8GB before being killed).
        # Cap one-hot encoding to genuinely low-cardinality columns; anything
        # above the cap is frequency-encoded instead (one safe numeric
        # column), and constant columns (zero information) are dropped.
        MAX_ONEHOT_CARDINALITY = 50

        onehot_cols, freq_encoded_cols, dropped_constant_cols = [], [], []
        for col in cat_cols:
            n_unique = df[col].nunique(dropna=True)
            if n_unique <= 1:
                df = df.drop(columns=[col])
                dropped_constant_cols.append(col)
            elif n_unique <= MAX_ONEHOT_CARDINALITY:
                df[col] = df[col].astype('category')
                onehot_cols.append(col)
            else:
                freq = df[col].value_counts(normalize=True)
                df[col] = df[col].map(freq).astype(float)
                freq_encoded_cols.append(col)

        if onehot_cols:
            df = pd.get_dummies(df, columns=onehot_cols)

        new_parquet_path = f"{parquet_path}.fe.parquet"
        engine.save_dataset(df, new_parquet_path)

        # Merge rather than replace - see the same note in CleaningAgent.
        data_service.store_dataset(validated_data.dataset_name, {**dataset_info, "parquet_path": new_parquet_path}, change_summary="Feature engineering")
        return PipelineOutput(status="success", message="FE complete", result={
            "features": list(df.columns),
            "onehot_encoded_columns": onehot_cols,
            "frequency_encoded_columns": freq_encoded_cols,
            "dropped_constant_columns": dropped_constant_cols,
        })

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass

def _record_model_artifact(dataset_name: str, owner_id: Optional[str], artifact_path: Optional[str]) -> None:
    """Point the dataset at the model the pipeline just trained.

    Without this, a full pipeline run trained and saved a model but /predict
    and the XAI page still said "Run AutoML first", because only the separate
    AutoML endpoint wrote the path.
    """
    if not artifact_path:
        return
    try:
        from core.models.models import Dataset
        from core.repositories.database import SessionLocal

        db = SessionLocal()
        try:
            q = db.query(Dataset).filter_by(name=dataset_name)
            if owner_id and owner_id not in ("guest_user", "default", "default-user"):
                q = q.filter_by(owner_id=owner_id)
            ds = q.order_by(Dataset.created_at.desc()).first()
            if ds is not None:
                ds.model_artifact_path = artifact_path
                db.commit()
        finally:
            db.close()
    except Exception as exc:  # never fail training over bookkeeping
        logger.warning(f"Could not record model artifact for {dataset_name}: {exc}")

# 7. Training Agent
class TrainingAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        dataset_info = data_service.get_dataset(validated_data.dataset_name)
        # Train on CleaningAgent's typed copy (identifiers dropped, nothing
        # imputed or encoded): AutoML's leak-free preprocessor fits imputation
        # and encoding on the training split. The feature-engineered file is the
        # fallback for runs that predate that copy.
        parquet_path = dataset_info.get("model_input_path") or dataset_info["parquet_path"]

        df = engine.compute(engine.load_dataset(parquet_path))
        columns = list(df.columns)

        if not columns:
            raise ValueError("Dataset has no columns to train on.")

        # Use the target column name captured by ParserAgent before any
        # column-reordering feature-engineering happened, instead of
        # re-deriving columns[-1] here. After one-hot encoding, the last
        # column is an arbitrary encoded dummy, not the real target -
        # re-deriving it here previously trained on the wrong column AND
        # leaked the real target in as an input feature.
        target = dataset_info.get("target_column")
        if target is None or target not in columns:
            raise ValueError(f"Target column '{target}' not found in dataset (available: {columns}).")

        # Execute Agentix AutoML multi-candidate search & evaluation
        from core.automl.engine import automl_engine
        summary = automl_engine.run_automl(
            df=df,
            target_column=target,
            dataset_name=validated_data.dataset_name,
            max_candidates=5,
        )

        problem_type = summary.task_type.value
        _record_model_artifact(validated_data.dataset_name, validated_data.user_id, summary.model_artifact_path)
        best_model_name = summary.best_model
        best_score = summary.best_score
        feature_importances = summary.best_feature_importances or {}
        y_test = summary.y_test
        y_pred = summary.y_pred
        leaderboard_data = [m.model_dump() for m in summary.leaderboard]
        recommended_candidates = [c.model_dump() for c in summary.recommended_candidates]

        # Stash the held-out predictions and complete multi-candidate AutoML summary for EvaluationAgent
        # and platform routes.
        data_service.store_dataset(validated_data.dataset_name, {
            **dataset_info,
            "problem_type": problem_type,
            "y_test": y_test,
            "y_pred": y_pred,
            "automl_summary": summary.model_dump(),
            "leaderboard": leaderboard_data,
            "recommended_candidates": recommended_candidates,
            "feature_importances": feature_importances,
            "best_model": best_model_name,
            "best_score": best_score,
            "primary_metric": summary.primary_metric,
            "attribution_method": summary.attribution_method,
            "model_artifact_path": summary.model_artifact_path,
        }, change_summary="AutoML Multi-Candidate Training Complete")

        return PipelineOutput(
            status="success",
            message=f"AutoML training complete: evaluated {len(leaderboard_data)} candidates ({problem_type}). Best: {best_model_name} ({summary.primary_metric}={best_score:.4f})",
            result={
                "model_id": f"automl_{summary.best_algorithm_id or 'best'}_v1",
                "model_type": best_model_name,
                "best_model": best_model_name,
                "target": target,
                "problem_type": problem_type,
                "feature_importances": feature_importances,
                "best_score": best_score,
                "primary_metric": summary.primary_metric,
                "leaderboard": leaderboard_data,
                "recommended_candidates": recommended_candidates,
                "attribution_method": summary.attribution_method,
                "model_artifact_path": summary.model_artifact_path,
                "cv_folds": summary.cv_folds,
                "raw_columns": summary.raw_columns or [],
                "n_features": len(summary.features or []),
                "trained_rows": int(len(df)),
                "test_size": 0.2,
            },
        )

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass

# 8. Evaluation Agent
class EvaluationAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data
        
    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        dataset_info = data_service.get_dataset(validated_data.dataset_name) or {}
        automl_summary = dataset_info.get("automl_summary")
        y_test = dataset_info.get("y_test")
        y_pred = dataset_info.get("y_pred")
        problem_type = dataset_info.get("problem_type")

        # If automl_summary is present, retrieve rich evaluation metrics directly from the winning model
        if automl_summary:
            leaderboard = automl_summary.get("leaderboard", [])
            winning_entry = next((m for m in leaderboard if m.get("is_best")), None) or (leaderboard[0] if leaderboard else None)
            if winning_entry and winning_entry.get("metrics"):
                metrics = winning_entry.get("metrics")
                result = {
                    "problem_type": problem_type,
                    "model": winning_entry.get("algorithm_name"),
                    "algorithm_id": winning_entry.get("algorithm_id"),
                    **metrics,
                }
                return PipelineOutput(status="success", message="Evaluation complete", result=result)

        if y_test is None or y_pred is None:
            raise ValueError("No held-out predictions found; TrainingAgent must run before EvaluationAgent.")

        def _clean(value: float) -> Optional[float]:
            # NaN is not valid JSON; r2_score is undefined (NaN) when the test split
            # has fewer than 2 samples, since it needs variance in y_true to compute.
            value = float(value)
            return None if np.isnan(value) else value

        if problem_type == "regression":
            mae = mean_absolute_error(y_test, y_pred)
            rmse = mean_squared_error(y_test, y_pred) ** 0.5
            r2 = r2_score(y_test, y_pred) if len(y_test) > 1 else float("nan")
            result = {"problem_type": problem_type, "mae": _clean(mae), "rmse": _clean(rmse), "r2": _clean(r2)}
        else:
            # sklearn's accuracy_score/f1_score call type_of_target on the raw
            # values first and reject anything it infers as "continuous" - which
            # includes a legitimate small-cardinality classification target that
            # happens to hold non-integer floats (e.g. -1.25/0/1.25, the same
            # label shape TrainingAgent had to LabelEncode around above).
            # Comparing as strings sidesteps that misclassification without
            # changing which rows count as correct: y_test/y_pred are compared
            # by value equality either way, and both come from the same
            # original label values (y_pred was decoded back via the training
            # LabelEncoder's own classes_), so string formatting is identical
            # for equal values.
            y_test_labels = pd.Series(y_test).astype(str)
            y_pred_labels = pd.Series(y_pred).astype(str)
            acc = accuracy_score(y_test_labels, y_pred_labels)
            f1 = f1_score(y_test_labels, y_pred_labels, average="weighted", zero_division=0)
            result = {"problem_type": problem_type, "accuracy": float(acc), "f1_score": float(f1)}

        return PipelineOutput(status="success", message="Evaluation complete", result=result)

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass

# 9. Report Agent
class ReportAgent(BaseAgent[PipelineInput, PipelineOutput]):
    def validate(self, data: Any) -> PipelineInput:
        return PipelineInput(**data) if isinstance(data, dict) else data

    def execute(self, validated_data: PipelineInput, engine: ProcessingEngine) -> PipelineOutput:
        """Assemble the run's report from the stage results stored before it.

        The same context feeds the Reports page and the PDF, Markdown, JSON and
        CSV downloads (core.reports.builder), so they always agree.
        """
        from core.reports.builder import build_report_context
        from core.reports.stages import latest_stage_results

        stages = latest_stage_results(validated_data.dataset_name, owner_id=validated_data.user_id)
        ctx = build_report_context(
            validated_data.dataset_name,
            profiling=stages.get("ProfilingAgent"),
            parser=stages.get("ParserAgent"),
            cleaning=stages.get("CleaningAgent"),
            training=stages.get("TrainingAgent"),
            evaluation=stages.get("EvaluationAgent"),
        )
        return PipelineOutput(status="success", message="Report ready", result=ctx)

    def cleanup(self) -> None:
        pass

    def rollback(self) -> None:
        pass
