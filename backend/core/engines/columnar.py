"""Bounded-memory columnar primitives for large-dataset ingestion.

Everything here streams record batches through Apache Arrow so peak memory is
proportional to the batch size (and, for profiling, to ONE column at a time),
never to the whole dataset. Complexity notes live in
docs/engineering/ALGORITHM_COMPLEXITY_REGISTER.md.

* ``csv_to_parquet``  – O(N·C) time, O(block) memory. pandas ``read_csv`` held
  the full frame plus a per-cell Python ``str()`` copy (≈10-40× file size).
* ``sample_parquet``  – single pass Bernoulli sample, O(N) time, O(sample) memory.
* ``profile_parquet`` – nulls/rows in one pass over batches; duplicates by
  64-bit row hashes (O(N) memory of 8 bytes/row, sort-unique O(N log N));
  outliers via per-column projection (O(N) for one column at a time).
* ``preview_parquet`` – row-group slicing; reads only the groups that overlap
  the requested window (O(limit + row_group) memory).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

logger = logging.getLogger("agentix_v2")

# Same NA tokens pandas.read_csv recognises by default (parity with the old path).
PANDAS_NA_VALUES = [
    "", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND", "1.#QNAN",
    "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null",
]

# Arrow's streaming CSV reader keeps ~40 blocks in flight (measured: peak Arrow
# allocation = 40x block size, independent of file size). 4 MB blocks bound
# conversion at ~170 MB with <10% throughput cost vs 32 MB blocks.
DEFAULT_BLOCK_BYTES = 4 * 1024 * 1024


def ml_max_rows() -> int:
    """Rows used for cleaning / feature engineering / AutoML on large datasets."""
    try:
        return max(1000, int(os.getenv("AGENTIX_ML_MAX_ROWS", "200000")))
    except ValueError:
        return 200000


def ml_n_jobs() -> int:
    """Parallelism for model fitting: leave headroom for the UI, Ollama and the OS
    instead of ``n_jobs=-1`` (which saturated every core on the user's Mac)."""
    env = os.getenv("AGENTIX_ML_N_JOBS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    return max(1, (os.cpu_count() or 2) - 2)


def clean_column_names(names: Iterable[Any]) -> List[str]:
    """Same header rules as sanitize_dataframe_columns: non-empty, unique strings."""
    out: List[str] = []
    seen = set()
    for i, col in enumerate(names):
        c = str(col).strip() if col is not None else f"col_{i}"
        if not c or c == "nan":
            c = f"col_{i}"
        base, n = c, 1
        while c in seen:
            c = f"{base}_{n}"
            n += 1
        seen.add(c)
        out.append(c)
    return out


def _is_temporal(t: pa.DataType) -> bool:
    return pa.types.is_timestamp(t) or pa.types.is_date(t) or pa.types.is_time(t)


class ShortRowsDetected(Exception):
    """Rows with fewer fields than the header: pandas pads them with NaN, Arrow
    cannot - the caller falls back to the pandas loader for exact parity."""


class _InvalidRowCounter:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self, row) -> str:  # pyarrow InvalidRow handler
        if row.actual_columns < row.expected_columns:
            return "error"  # surfaces as ArrowInvalid -> ShortRowsDetected
        self.count += 1  # too many fields: pandas would fail the whole file; skip and report
        return "skip"


def csv_to_parquet(
    src: str,
    dest: str,
    delimiter: str = ",",
    encoding: str = "utf-8",
    block_size: int = DEFAULT_BLOCK_BYTES,
    max_type_retries: int = 64,
) -> Dict[str, Any]:
    """Stream a delimited text file into Parquet with bounded memory.

    Type inference happens on the first block (like pandas' chunked reader).
    If a later block contradicts an inferred type (e.g. ``n/a`` handled, but
    ``"12a"`` in an int column), that column is re-read as string and the
    conversion restarts - correctness over speed, bounded by ``max_type_retries``.
    Date/time-like columns stay strings for parity with pandas (which never
    auto-parses dates). Rows with a wrong field count are skipped and counted.
    """
    enc = (encoding or "utf-8").lower().replace("_", "-")
    if enc in ("utf-8-sig",):
        enc = "utf-8"  # Arrow strips the BOM itself
    forced: Dict[str, pa.DataType] = {}
    encodings_tried = [enc]
    for attempt in range(max_type_retries + 1):
        tmp = dest + ".partial"
        invalid = _InvalidRowCounter()
        rows = 0
        writer: Optional[pq.ParquetWriter] = None
        names: Optional[List[str]] = None
        reader = None
        try:
            reader = pacsv.open_csv(
                src,
                read_options=pacsv.ReadOptions(block_size=block_size, encoding=enc),
                parse_options=pacsv.ParseOptions(
                    delimiter=delimiter, newlines_in_values=True, invalid_row_handler=invalid
                ),
                convert_options=pacsv.ConvertOptions(
                    null_values=PANDAS_NA_VALUES,
                    strings_can_be_null=True,
                    column_types=forced or None,
                    timestamp_parsers=[],
                ),
            )
            schema = reader.schema
            temporal = [f.name for f in schema if _is_temporal(f.type) and f.name not in forced]
            if temporal:
                for n in temporal:
                    forced[n] = pa.string()  # pandas never auto-parses dates
                continue
            names = clean_column_names(schema.names)
            out_schema = pa.schema([pa.field(n, f.type) for n, f in zip(names, schema)])
            writer = pq.ParquetWriter(tmp, out_schema, compression="snappy")
            for batch in reader:
                tbl = pa.Table.from_batches([batch]).rename_columns(names)
                writer.write_table(tbl)
                rows += tbl.num_rows
            writer.close()
            writer = None
            binary_cols = [f.name for f in schema if pa.types.is_binary(f.type) or pa.types.is_large_binary(f.type)]
            if binary_cols:
                # Arrow yields binary when bytes are not valid in the detected
                # encoding (detection only samples the head of the file).
                nxt = next((e for e in ("cp1252", "latin-1") if e not in encodings_tried), None)
                if nxt is None:
                    raise ValueError(f"Columns {binary_cols} contain undecodable bytes; re-save the file as UTF-8.")
                logger.info("[columnar] undecodable bytes in %s; retrying with %s", binary_cols, nxt)
                enc = nxt
                encodings_tried.append(nxt)
                continue
            os.replace(tmp, dest)
            return {
                "rows": rows,
                "cols": len(names),
                "malformed_rows_skipped": invalid.count,
                "widened_columns": {k: str(v) for k, v in sorted(forced.items())},
                "encoding": enc,
                "type_retries": attempt,
            }
        except pa.ArrowInvalid as exc:
            msg = str(exc)
            if "Expected" in msg and "columns, got" in msg:
                raise ShortRowsDetected(msg) from exc
            if "invalid UTF8" in msg or "invalid utf8" in msg.lower():
                nxt = next((e for e in ("cp1252", "latin-1") if e not in encodings_tried), None)
                if nxt is None:
                    raise ValueError("File contains bytes that are not valid text; re-save it as UTF-8.") from exc
                logger.info("[columnar] invalid UTF-8 for %s; retrying with %s", enc, nxt)
                enc = nxt
                encodings_tried.append(nxt)
                continue
            bad = None
            # e.g. "In CSV column #3: Row #12: CSV conversion error to int64: invalid value 'x'"
            if "column #" in msg and reader is not None:
                try:
                    idx = int(msg.split("column #", 1)[1].split(":", 1)[0])
                    src_names = reader.schema.names
                    bad = src_names[idx] if idx < len(src_names) else None
                except Exception:
                    bad = None
            if bad is None or attempt >= max_type_retries:
                raise
            current = forced.get(bad) or reader.schema.field(bad).type
            # Widen like pandas would: int/null -> float64 -> string (last resort).
            if (pa.types.is_integer(current) or pa.types.is_null(current) or pa.types.is_boolean(current)) and "to string" not in msg:
                nxt_type = pa.float64()
            elif pa.types.is_string(current):
                raise
            else:
                nxt_type = pa.string()
            logger.info("[columnar] column %r: %s conflicts; widening to %s", bad, current, nxt_type)
            forced[bad] = nxt_type
        finally:
            if writer is not None:
                writer.close()
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    raise RuntimeError("CSV conversion did not converge")


def parquet_shape(path: str) -> Tuple[int, int]:
    md = pq.ParquetFile(path).metadata
    return md.num_rows, md.num_columns


def sample_parquet(src: str, dest: str, max_rows: int, seed: int = 42, batch_rows: int = 262_144) -> Dict[str, Any]:
    """Uniform Bernoulli sample (single pass, bounded memory). Class proportions
    are preserved in expectation; the exact sampled row count is reported."""
    pf = pq.ParquetFile(src)
    total = pf.metadata.num_rows
    if total <= max_rows:
        return {"sampled": False, "rows": total, "source_rows": total}
    p = max_rows / float(total)
    rng = np.random.default_rng(seed)
    tmp = dest + ".partial"
    writer = pq.ParquetWriter(tmp, pf.schema_arrow, compression="snappy")
    kept = 0
    try:
        for batch in pf.iter_batches(batch_size=batch_rows):
            mask = rng.random(batch.num_rows) < p
            if mask.any():
                t = pa.Table.from_batches([batch]).filter(pa.array(mask))
                writer.write_table(t)
                kept += t.num_rows
    finally:
        writer.close()
    os.replace(tmp, dest)
    return {"sampled": True, "rows": kept, "source_rows": total, "fraction": round(p, 6), "seed": seed}


def _pandas_dtype_names(schema: pa.Schema) -> Dict[str, str]:
    empty = schema.empty_table().to_pandas()
    return {str(c): str(t) for c, t in empty.dtypes.items()}


def _is_numeric(t: pa.DataType) -> bool:
    return (pa.types.is_integer(t) or pa.types.is_floating(t)) and not pa.types.is_boolean(t)


def _hash_frame(batch: pa.RecordBatch):
    """Row hashes with a dtype-stable representation across batches (an int
    column is int64 in a batch without nulls but float64 with nulls in pandas)."""
    import pandas as pd

    cols = []
    for col in batch.columns:
        t = col.type
        if pa.types.is_integer(t) or pa.types.is_boolean(t) or pa.types.is_floating(t):
            col = pc.cast(col, pa.float64())
        cols.append(col)
    frame = pa.RecordBatch.from_arrays(cols, names=batch.schema.names).to_pandas()
    return pd.util.hash_pandas_object(frame, index=False).to_numpy()


def profile_parquet(path: str, dataset_name: str, batch_rows: int = 131_072) -> Dict[str, Any]:
    """Single-pass profile equivalent to the pandas ProfilingAgent output.

    Memory: one batch + 8 bytes/row of hashes (exact duplicate count) + one
    numeric column at a time for quantiles (Arrow compute, GIL released)."""
    pf = pq.ParquetFile(path)
    schema = pf.schema_arrow
    names = schema.names
    total = pf.metadata.num_rows
    nulls = {n: 0 for n in names}
    hashes = np.empty(total, dtype=np.uint64)
    rows = 0
    mem_bytes = 0
    for batch in pf.iter_batches(batch_size=batch_rows):
        n = batch.num_rows
        mem_bytes += batch.nbytes
        for i, name in enumerate(names):
            nulls[name] += batch.column(i).null_count
        hashes[rows:rows + n] = _hash_frame(batch)
        rows += n
    hashes = hashes[:rows]
    hashes.sort(kind="stable" if rows < 1_000_000 else "quicksort")  # in place
    duplicates = int(rows - (1 + np.count_nonzero(hashes[1:] != hashes[:-1]))) if rows else 0
    del hashes

    numeric_cols = [f.name for f in schema if _is_numeric(f.type)]
    outliers = 0
    for col in numeric_cols:  # one column in memory at a time
        arr = pf.read(columns=[col]).column(0)
        if pa.types.is_floating(arr.type):
            arr = pc.filter(arr, pc.invert(pc.is_nan(arr)))
        arr = pc.drop_null(arr)
        if len(arr) >= 4:
            q1, q3 = pc.quantile(arr, q=[0.25, 0.75], interpolation="linear").to_pylist()
            iqr = q3 - q1
            if iqr > 0:
                lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
                outliers += int(pc.sum(pc.or_(pc.less(arr, lo), pc.greater(arr, hi)).cast(pa.int64())).as_py() or 0)
        del arr

    dtypes = _pandas_dtype_names(schema)
    missing = int(sum(nulls.values()))
    categorical = [n for n in names if n not in numeric_cols]
    profile = {
        "dataset_name": dataset_name,
        "metadata_summary": {
            "Rows": rows,
            "Columns": len(names),
            "Memory usage": round(mem_bytes / (1024 * 1024), 2),
            "Column names": list(names),
            "Data types": dtypes,
            "Null count": {k: int(v) for k, v in nulls.items()},
            "Duplicate count": duplicates,
            "Outlier count": outliers,
            "Numeric columns": numeric_cols,
            "Categorical columns": categorical,
            "Profiling engine": "arrow-streaming",
        },
    }
    return {
        "rows": rows,
        "cols": len(names),
        "missing": missing,
        "duplicates": duplicates,
        "outliers": outliers,
        "data_schema": dtypes,
        "full_profile": profile,
    }


def preview_parquet(path: str, offset: int = 0, limit: int = 20) -> Dict[str, Any]:
    """Return ``limit`` rows starting at ``offset`` without loading the file."""
    pf = pq.ParquetFile(path)
    md = pf.metadata
    total = md.num_rows
    offset = max(0, min(offset, total))
    limit = max(0, limit)
    pieces = []
    start = 0
    need_from, need_to = offset, min(total, offset + limit)
    for rg in range(md.num_row_groups):
        n = md.row_group(rg).num_rows
        end = start + n
        if end > need_from and start < need_to:
            t = pf.read_row_group(rg)
            lo = max(0, need_from - start)
            hi = min(n, need_to - start)
            pieces.append(t.slice(lo, hi - lo))
        if end >= need_to:
            break
        start = end
    tbl = pa.concat_tables(pieces) if pieces else pf.schema_arrow.empty_table()
    return {
        "table": tbl,
        "total_rows": total,
        "total_columns": md.num_columns,
        "column_names": pf.schema_arrow.names,
        "dtypes": _pandas_dtype_names(pf.schema_arrow),
        "offset": offset,
    }
