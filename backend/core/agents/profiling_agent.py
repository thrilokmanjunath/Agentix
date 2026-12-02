from typing import Any, Dict, List, Optional
from pydantic import BaseModel
from core.agents.base import BaseAgent
from core.engines.base import ProcessingEngine
import os
import pandas as pd
import numpy as np

class ProfilingInput(BaseModel):
    dataset_name: str
    file_path: Optional[str] = None
    user_id: Optional[str] = "guest_user"

class ProfilingOutput(BaseModel):
    rows: int
    cols: int
    missing: int
    duplicates: int
    outliers: int
    data_schema: Dict[str, str]
    full_profile: Dict[str, Any]

class ProfilingAgent(BaseAgent[ProfilingInput, ProfilingOutput]):
    def validate(self, data: Any) -> ProfilingInput:
        if isinstance(data, dict):
            return ProfilingInput(**data)
        elif isinstance(data, ProfilingInput):
            return data
        raise ValueError("Invalid input format for ProfilingAgent")

    def _profile_streaming(self, dataset_name: str, chunks_iter: Any, engine: ProcessingEngine) -> ProfilingOutput:
        """
        Stream-profile large datasets chunk-by-chunk in bounded RAM.
        Row/column/null counts are exact; duplicates beyond 250k rows and
        IQR outlier counts use bounded reservoir sampling and are explicitly
        disclosed as approximate in the returned metadata.
        """
        rows = 0
        cols = 0
        col_names: List[str] = []
        schema_dict: Dict[str, str] = {}
        null_counts: Dict[str, int] = {}
        numeric_cols: List[str] = []
        categorical_cols: List[str] = []
        total_mem_bytes = 0

        dup_cap = 250_000
        seen_hashes: set = set()
        exact_dup_count = 0
        dup_approx = False

        reservoir_cap = 50_000
        rng = np.random.default_rng(42)
        reservoirs: Dict[str, List[float]] = {}
        numeric_seen: Dict[str, int] = {}

        for chunk in chunks_iter:
            if chunk is None or len(chunk) == 0:
                continue
            if not col_names:
                col_names = [str(c) for c in chunk.columns]
                cols = len(col_names)
                schema_dict = {str(col): str(dtype) for col, dtype in chunk.dtypes.items()}
                null_counts = {c: 0 for c in col_names}
                numeric_cols = [str(c) for c in chunk.select_dtypes(include=[np.number]).columns]
                categorical_cols = [str(c) for c in chunk.select_dtypes(exclude=[np.number]).columns]
                reservoirs = {c: [] for c in numeric_cols}
                numeric_seen = {c: 0 for c in numeric_cols}

            chunk_len = len(chunk)
            rows += chunk_len
            total_mem_bytes += int(chunk.memory_usage(deep=False).sum())

            chunk_nulls = chunk.isna().sum()
            for c in col_names:
                null_counts[c] = null_counts.get(c, 0) + int(chunk_nulls.get(c, 0))

            # Bounded duplicate detection (exact up to dup_cap rows, disclosed approximate beyond)
            row_hashes = pd.util.hash_pandas_object(chunk, index=False).to_numpy()
            if not dup_approx and len(seen_hashes) + len(row_hashes) <= dup_cap:
                for h in row_hashes:
                    hi = int(h)
                    if hi in seen_hashes:
                        exact_dup_count += 1
                    else:
                        seen_hashes.add(hi)
            else:
                dup_approx = True
                # Sample up to 10k hashes from chunk against seen_hashes to estimate duplicate rate
                probe = row_hashes[: min(len(row_hashes), 10_000)]
                hits = sum(1 for h in probe if int(h) in seen_hashes)
                if len(probe) > 0:
                    exact_dup_count += int(round((hits / len(probe)) * len(row_hashes)))

            # Reservoir sampling for approximate IQR outlier estimation
            for c in numeric_cols:
                vals = chunk[c].dropna().to_numpy(dtype=np.float64, copy=False)
                if len(vals) == 0:
                    continue
                res = reservoirs[c]
                seen_n = numeric_seen[c]
                if len(res) < reservoir_cap:
                    need = reservoir_cap - len(res)
                    take = vals[:need]
                    res.extend(take.tolist())
                    seen_n += len(take)
                    vals = vals[need:]
                if len(vals) > 0:
                    for v in vals:
                        seen_n += 1
                        j = int(rng.integers(0, seen_n))
                        if j < reservoir_cap:
                            res[j] = float(v)
                numeric_seen[c] = seen_n

        if rows == 0:
            raise ValueError(f"Dataset {dataset_name} is empty")

        missing = sum(null_counts.values())
        outliers_count = 0
        for c in numeric_cols:
            arr = np.asarray(reservoirs.get(c, []), dtype=np.float64)
            if len(arr) >= 4:
                q1 = float(np.quantile(arr, 0.25))
                q3 = float(np.quantile(arr, 0.75))
                iqr = q3 - q1
                if iqr > 0:
                    lower = q1 - 1.5 * iqr
                    upper = q3 + 1.5 * iqr
                    sample_outliers = int(np.sum((arr < lower) | (arr > upper)))
                    scale = max(1.0, numeric_seen[c] / max(1, len(arr)))
                    outliers_count += int(round(sample_outliers * scale))

        mem_mb = total_mem_bytes / (1024 * 1024)
        profile = {
            "dataset_name": dataset_name,
            "metadata_summary": {
                "Rows": rows,
                "Columns": cols,
                "Memory usage": f"{mem_mb:.2f} MB (streamed)",
                "Column names": col_names,
                "Data types": schema_dict,
                "Null count": null_counts,
                "Duplicate count": exact_dup_count,
                "Outlier count": outliers_count,
                "Numeric columns": numeric_cols,
                "Categorical columns": categorical_cols,
                "Profiling mode": "streaming_approximate",
                "Approximate statistics": True,
                "Duplicate count approximate": dup_approx,
                "Outlier count approximate": True,
                "Sample size per column": reservoir_cap,
            },
        }
        return ProfilingOutput(
            rows=rows,
            cols=cols,
            missing=missing,
            duplicates=exact_dup_count,
            outliers=outliers_count,
            data_schema=schema_dict,
            full_profile=profile,
        )

    def execute(self, validated_data: ProfilingInput, engine: ProcessingEngine) -> ProfilingOutput:
        from collections.abc import Iterator
        from core.services.data_service import data_service
        from core.context import current_user_id

        token = current_user_id.set(validated_data.user_id)
        try:
            dataset_info = data_service.get_dataset(validated_data.dataset_name) or {}
            canonical = dataset_info.get("raw_parquet_path")
            if canonical and os.path.exists(canonical):
                # Single-pass, bounded-memory profile of the canonical Parquet
                # (previously the raw CSV was parsed a second time here).
                from core.engines.columnar import profile_parquet
                return ProfilingOutput(**profile_parquet(canonical, validated_data.dataset_name))
            if validated_data.file_path:
                loaded = engine.load_dataset(validated_data.file_path)
            else:
                dataset_info = data_service.get_dataset(validated_data.dataset_name)
                if not dataset_info or "parquet_path" not in dataset_info:
                    raise ValueError(f"Dataset {validated_data.dataset_name} not found or parquet path missing")
                loaded = engine.load_dataset(dataset_info["parquet_path"])

            if loaded is None:
                raise ValueError(f"Dataset {validated_data.dataset_name} not found")

            # Use bounded-memory streaming profiler whenever engine yields chunks
            if isinstance(loaded, Iterator) and not isinstance(loaded, pd.DataFrame):
                return self._profile_streaming(validated_data.dataset_name, loaded, engine)

            df = engine.compute(loaded)
                
            missing = int(df.isna().sum().sum())
            duplicates = int(df.duplicated().sum())
            rows, cols = df.shape
            
            numeric_df = df.select_dtypes(include=[np.number])
            outliers_count = 0
            for col in numeric_df.columns:
                series = numeric_df[col].dropna()
                if len(series) >= 4:
                    q1 = float(series.quantile(0.25))
                    q3 = float(series.quantile(0.75))
                    iqr = q3 - q1
                    if iqr > 0:
                        lower = q1 - 1.5 * iqr
                        upper = q3 + 1.5 * iqr
                        outliers_count += int(((series < lower) | (series > upper)).sum())

            schema_dict = {col: str(dtype) for col, dtype in df.dtypes.items()}
            
            profile = {
                "dataset_name": validated_data.dataset_name,
                "metadata_summary": {
                    "Rows": rows,
                    "Columns": cols,
                    "Memory usage": engine.get_memory_usage(df),
                    "Column names": list(df.columns),
                    "Data types": schema_dict,
                    "Null count": {col: int(val) for col, val in df.isna().sum().items()},
                    "Duplicate count": duplicates,
                    "Outlier count": outliers_count,
                    "Numeric columns": list(numeric_df.columns),
                    "Categorical columns": list(df.select_dtypes(exclude=[np.number]).columns)
                }
            }
            
            return ProfilingOutput(
                rows=rows,
                cols=cols,
                missing=missing,
                duplicates=duplicates,
                outliers=outliers_count,
                data_schema=schema_dict,
                full_profile=profile
            )
        finally:
            current_user_id.reset(token)

    def cleanup(self) -> None:
        pass
        
    def rollback(self) -> None:
        pass
