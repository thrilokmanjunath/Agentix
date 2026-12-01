"""
Agentix AutoML Engine - Leak-Free Preprocessing Pipeline
Prepares tabular data with strict train-only fitting for encoders, imputers,
and scalers to prevent test data contamination and feature leakage.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import LabelEncoder, StandardScaler

from core.automl.types import TaskType

logger = logging.getLogger("agentix_v2")


class PreprocessedSplit:
    """Container for leak-free processed training and testing partitions."""

    def __init__(
        self,
        X_train: np.ndarray,
        X_test: np.ndarray,
        y_train: Optional[np.ndarray],
        y_test: Optional[np.ndarray],
        feature_names: List[str],
        scaler: Optional[StandardScaler] = None,
        imputer: Optional[SimpleImputer] = None,
        label_encoder: Optional[LabelEncoder] = None,
        target_scaler: Optional[StandardScaler] = None,
        classes: Optional[List[Any]] = None,
        raw_columns: Optional[List[str]] = None,
        encoding_spec: Optional[Dict[str, Any]] = None,
        raw_X_train: Optional[pd.DataFrame] = None,
        raw_X_test: Optional[pd.DataFrame] = None,
    ):
        self.X_train = X_train
        self.X_test = X_test
        self.y_train = y_train
        self.y_test = y_test
        self.feature_names = feature_names
        self.scaler = scaler
        self.imputer = imputer
        self.label_encoder = label_encoder
        self.target_scaler = target_scaler
        self.classes = classes
        self.raw_columns = raw_columns or list(feature_names)
        self.encoding_spec = encoding_spec or {}
        self.raw_X_train = raw_X_train
        self.raw_X_test = raw_X_test


class LeakFreePreprocessor:
    """
    Transforms raw datasets into model-ready tensors while strictly enforcing
    data partition hygiene: all encoders, imputers, and scalers fit on training data only.
    """

    def __init__(self, test_size: float = 0.2, random_state: int = 42):
        self.test_size = test_size
        self.random_state = random_state

    def prepare(
        self,
        df: pd.DataFrame,
        task_type: TaskType,
        target_column: Optional[str] = None,
    ) -> PreprocessedSplit:
        return self.prepare_data(
            df=df,
            task_type=task_type,
            target_column=target_column,
            test_size=self.test_size,
            random_state=self.random_state,
        )

    @staticmethod
    def fit_transform_fold(
        X_train_raw: pd.DataFrame,
        X_val_raw: pd.DataFrame,
    ) -> Tuple[np.ndarray, np.ndarray, List[str], SimpleImputer, StandardScaler, Dict[str, Any]]:
        """Fit categorical encoders, median imputer, and scaler strictly on X_train_raw."""
        tr_df = X_train_raw.copy()
        va_df = X_val_raw.copy()

        cat_cols = list(tr_df.select_dtypes(exclude=[np.number, bool]).columns)
        encoding_spec: Dict[str, Any] = {
            "raw_columns": list(X_train_raw.columns),
            "one_hot_cols": {},
            "freq_maps": {},
            "bool_cols": list(tr_df.select_dtypes(include=[bool]).columns),
        }

        for bcol in encoding_spec["bool_cols"]:
            tr_df[bcol] = tr_df[bcol].astype(float)
            va_df[bcol] = va_df[bcol].astype(float)

        for col in cat_cols:
            tr_series = tr_df[col].fillna("__MISSING__").astype(str)
            va_series = va_df[col].fillna("__MISSING__").astype(str)
            uniq = sorted(tr_series.unique().tolist())
            if len(uniq) <= 20:
                categories = uniq[1:] if len(uniq) > 1 else uniq
                encoding_spec["one_hot_cols"][col] = categories
                tr_df = tr_df.drop(columns=[col])
                va_df = va_df.drop(columns=[col])
                for cat_val in categories:
                    dummy_name = f"{col}_{cat_val}"
                    tr_df[dummy_name] = (tr_series == cat_val).astype(float)
                    va_df[dummy_name] = (va_series == cat_val).astype(float)
            else:
                freq = tr_series.value_counts(normalize=True).to_dict()
                encoding_spec["freq_maps"][col] = freq
                tr_df[col] = tr_series.map(freq).astype(float).fillna(0.0)
                va_df[col] = va_series.map(freq).astype(float).fillna(0.0)

        tr_num = tr_df.select_dtypes(include=[np.number])
        feature_names = list(tr_num.columns)
        if not feature_names:
            raise ValueError("No numeric features could be constructed from dataset for modeling.")

        va_num = va_df.reindex(columns=feature_names, fill_value=np.nan)

        imputer = SimpleImputer(strategy="median")
        X_tr_imp = imputer.fit_transform(tr_num)
        X_va_imp = imputer.transform(va_num)

        scaler = StandardScaler()
        X_tr_scaled = scaler.fit_transform(X_tr_imp)
        X_va_scaled = scaler.transform(X_va_imp)

        return X_tr_scaled, X_va_scaled, feature_names, imputer, scaler, encoding_spec

    @staticmethod
    def transform_inference_rows(
        rows: List[Dict[str, Any]],
        artifact: Dict[str, Any],
    ) -> np.ndarray:
        """Transform new inference records using stored train-only encoding/imputation/scaler."""
        raw_columns: List[str] = artifact.get("raw_columns") or artifact.get("feature_names") or []
        feature_names: List[str] = artifact.get("feature_names") or []
        spec: Dict[str, Any] = artifact.get("encoding_spec") or {}
        imputer: Optional[SimpleImputer] = artifact.get("imputer")
        scaler: Optional[StandardScaler] = artifact.get("scaler")

        df = pd.DataFrame(rows)
        for col in raw_columns:
            if col not in df.columns:
                df[col] = np.nan
        df = df[raw_columns].copy()

        for bcol in spec.get("bool_cols", []):
            if bcol in df.columns:
                df[bcol] = df[bcol].astype(float)

        for col, categories in spec.get("one_hot_cols", {}).items():
            if col in df.columns:
                s = df[col].fillna("__MISSING__").astype(str)
                df = df.drop(columns=[col])
                for cat_val in categories:
                    df[f"{col}_{cat_val}"] = (s == cat_val).astype(float)

        for col, freq_map in spec.get("freq_maps", {}).items():
            if col in df.columns:
                s = df[col].fillna("__MISSING__").astype(str)
                df[col] = s.map(freq_map).astype(float).fillna(0.0)

        for col in feature_names:
            if col not in df.columns:
                df[col] = np.nan
        X_df = df[feature_names].apply(pd.to_numeric, errors="coerce")

        X_arr = X_df.to_numpy(dtype=float)
        if imputer is not None:
            X_arr = imputer.transform(X_arr)
        if scaler is not None:
            X_arr = scaler.transform(X_arr)
        return X_arr

    @staticmethod
    def prepare_data(
        df: pd.DataFrame,
        task_type: TaskType,
        target_column: Optional[str] = None,
        test_size: float = 0.2,
        random_state: int = 42,
    ) -> PreprocessedSplit:
        """Executes strictly leak-free train/test splitting before any encoding, imputation, or scaling."""
        df_clean = df.copy()

        if task_type in (TaskType.CLUSTERING, TaskType.DIMENSIONALITY_REDUCTION):
            drop_cols = [target_column] if target_column and target_column in df_clean.columns else []
            raw_df = df_clean.drop(columns=drop_cols) if drop_cols else df_clean
            X_scaled, _, feature_names, imputer, scaler, encoding_spec = LeakFreePreprocessor.fit_transform_fold(
                raw_df, raw_df
            )
            return PreprocessedSplit(
                X_train=X_scaled,
                X_test=X_scaled,
                y_train=None,
                y_test=None,
                feature_names=feature_names,
                scaler=scaler,
                imputer=imputer,
                raw_columns=list(raw_df.columns),
                encoding_spec=encoding_spec,
                raw_X_train=raw_df,
                raw_X_test=raw_df,
            )

        if not target_column or target_column not in df_clean.columns:
            raise ValueError(f"Target column '{target_column}' is required for supervised task '{task_type}'.")

        y_raw = df_clean[target_column].copy()
        valid_mask = y_raw.notna()
        df_clean = df_clean[valid_mask].reset_index(drop=True)
        y_raw = y_raw[valid_mask].reset_index(drop=True)

        feature_cols = [c for c in df_clean.columns if c != target_column]
        X_raw_df = df_clean[feature_cols].copy()

        label_encoder = None
        target_scaler = None
        classes = None

        if task_type == TaskType.CLASSIFICATION:
            label_encoder = LabelEncoder()
            y_encoded = label_encoder.fit_transform(y_raw.astype(str))
            classes = list(label_encoder.classes_)

            if len(classes) < 2:
                raise ValueError("Target has fewer than 2 distinct classes; cannot train classification models.")

            stratify = y_encoded if min(np.bincount(y_encoded)) >= 2 and len(y_encoded) * test_size >= len(classes) else None
            X_train_raw, X_test_raw, y_train_final, y_test_final = train_test_split(
                X_raw_df, y_encoded, test_size=test_size, random_state=random_state, stratify=stratify
            )
        elif task_type == TaskType.TIME_SERIES:
            split_idx = max(2, int(len(X_raw_df) * (1.0 - test_size)))
            X_train_raw = X_raw_df.iloc[:split_idx].reset_index(drop=True)
            X_test_raw = X_raw_df.iloc[split_idx:].reset_index(drop=True)
            y_train_final = y_raw.iloc[:split_idx].to_numpy(dtype=float)
            y_test_final = y_raw.iloc[split_idx:].to_numpy(dtype=float)
        else:
            y_vals = y_raw.to_numpy(dtype=float)
            X_train_raw, X_test_raw, y_train_final, y_test_final = train_test_split(
                X_raw_df, y_vals, test_size=test_size, random_state=random_state
            )
            target_scaler = StandardScaler()
            target_scaler.fit(y_train_final.reshape(-1, 1))

        X_train_scaled, X_test_scaled, feature_names, imputer, scaler, encoding_spec = (
            LeakFreePreprocessor.fit_transform_fold(
                X_train_raw.reset_index(drop=True),
                X_test_raw.reset_index(drop=True),
            )
        )

        return PreprocessedSplit(
            X_train=X_train_scaled,
            X_test=X_test_scaled,
            y_train=y_train_final,
            y_test=y_test_final,
            feature_names=feature_names,
            scaler=scaler,
            imputer=imputer,
            label_encoder=label_encoder,
            target_scaler=target_scaler,
            classes=classes,
            raw_columns=list(X_raw_df.columns),
            encoding_spec=encoding_spec,
            raw_X_train=X_train_raw.reset_index(drop=True),
            raw_X_test=X_test_raw.reset_index(drop=True),
        )
