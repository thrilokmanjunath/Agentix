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



_MAX_ROW_GROUP_BYTES = 256 * 1024 * 1024


def iter_parquet_batches(pf: pq.ParquetFile, batch_size: int = 131_072, columns: Optional[List[str]] = None):
    """Bounded-memory Parquet scan.

    ``ParquetFile.iter_batches`` with threads reads ahead aggressively (measured:
    ~390 MB of Arrow buffers held while scanning a 1 GB file). Reading one row
    group at a time holds ~11 MB at the same throughput. Files whose row groups
    are themselves huge fall back to a single-threaded batch reader."""
    md = pf.metadata
    huge = any(md.row_group(i).total_byte_size > _MAX_ROW_GROUP_BYTES for i in range(md.num_row_groups))
    if huge:
        yield from pf.iter_batches(batch_size=batch_size, columns=columns, use_threads=False)
        return
    for i in range(md.num_row_groups):
        tbl = pf.read_row_group(i, columns=columns)
        for b in tbl.to_batches(max_chunksize=batch_size):
            yield b
        del tbl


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
    # Leave headroom for the UI, Ollama and the OS, and keep fanless laptops
    # (e.g. MacBook Air) out of sustained thermal throttling: 10 cores -> 6.
    n = os.cpu_count() or 2
    return max(1, min(n - 2, n // 2 + 1))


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


class JobCancelled(Exception):
    """Raised inside long-running conversions when the user cancels the job."""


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
    should_stop=None,
    on_progress=None,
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
        fh = open(src, "rb")
        total_bytes = max(1, os.path.getsize(src))
        try:
            reader = pacsv.open_csv(
                fh,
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
                if should_stop is not None and should_stop():
                    raise JobCancelled("cancelled during CSV conversion")
                tbl = pa.Table.from_batches([batch]).rename_columns(names)
                writer.write_table(tbl)
                rows += tbl.num_rows
                if on_progress is not None:
                    try:  # reader reads ahead, so this is an upper bound (<= ~40 blocks ahead)
                        on_progress(min(1.0, fh.tell() / total_bytes), rows)
                    except (OSError, ValueError):
                        pass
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
            try:
                fh.close()
            except Exception:
                pass
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    raise RuntimeError("CSV conversion did not converge")


JSONL_STREAM_MIN_BYTES = 200 * 1024 * 1024


class StreamingUnsupported(Exception):
    """The file needs the pandas loader for exact semantics (e.g. nested objects)."""


def jsonl_to_parquet(src: str, dest: str, block_size: int = DEFAULT_BLOCK_BYTES, should_stop=None,
                     on_progress=None, max_type_retries: int = 64) -> Dict[str, Any]:
    """Stream flat JSON Lines into Parquet with bounded memory.

    Used for large files only (see JSONL_STREAM_MIN_BYTES); smaller files keep
    the pandas loader so their behaviour is unchanged. Nested objects/arrays or
    schema drift the streaming reader cannot express raise StreamingUnsupported
    and the caller falls back to the pandas path."""
    import pyarrow.json as pajson

    forced: Dict[str, pa.DataType] = {}
    for attempt in range(max_type_retries + 1):
        tmp = dest + ".partial"
        writer = None
        rows = 0
        fh = open(src, "rb")
        total_bytes = max(1, os.path.getsize(src))
        try:
            reader = pajson.open_json(
                fh,
                read_options=pajson.ReadOptions(block_size=block_size),
                parse_options=pajson.ParseOptions(
                    explicit_schema=pa.schema(list(forced.items())) if forced else None,
                    newlines_in_values=False,
                ),
            )
            schema = reader.schema
            if any(pa.types.is_struct(f.type) or pa.types.is_list(f.type) or pa.types.is_large_list(f.type) for f in schema):
                raise StreamingUnsupported("nested JSON values")
            temporal = [f.name for f in schema if _is_temporal(f.type) and f.name not in forced]
            if temporal:
                for n in temporal:
                    forced[n] = pa.string()
                continue
            names = clean_column_names(schema.names)
            writer = pq.ParquetWriter(tmp, pa.schema([pa.field(n, f.type) for n, f in zip(names, schema)]), compression="snappy")
            for batch in reader:
                if should_stop is not None and should_stop():
                    raise JobCancelled("cancelled during JSONL conversion")
                if batch.schema.names != schema.names:
                    raise StreamingUnsupported("fields vary between records")
                writer.write_table(pa.Table.from_batches([batch]).rename_columns(names))
                rows += batch.num_rows
                if on_progress is not None:
                    try:
                        on_progress(min(1.0, fh.tell() / total_bytes), rows)
                    except (OSError, ValueError):
                        pass
            writer.close()
            writer = None
            os.replace(tmp, dest)
            return {"rows": rows, "cols": len(names), "widened_columns": {k: str(v) for k, v in forced.items()},
                    "engine": "arrow-streaming-jsonl"}
        except pa.ArrowInvalid as exc:
            msg = str(exc)
            import re as _re

            m = _re.search(r"Column\(/([^)/]+)\) changed from (\w+) to (\w+)", msg)
            if not m or attempt >= max_type_retries:
                raise StreamingUnsupported(msg) from exc
            col, kinds = m.group(1), {m.group(2), m.group(3)}
            # null->number or number->number: float64 (what pandas yields);
            # anything involving strings/booleans: text.
            nxt = pa.float64() if kinds <= {"null", "number"} else pa.string()
            if forced.get(col) == nxt:
                nxt = pa.string()
            if forced.get(col) == pa.string():
                raise StreamingUnsupported(msg) from exc
            forced[col] = nxt
        finally:
            if writer is not None:
                writer.close()
            fh.close()
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    raise StreamingUnsupported("JSONL conversion did not converge")


def parquet_to_parquet(src: str, dest: str, batch_rows: int = 131_072, should_stop=None, on_progress=None) -> Dict[str, Any]:
    """Re-write an uploaded Parquet batch by batch with sanitized headers
    (pandas index columns dropped, as pandas would turn them into the index)."""
    pf = pq.ParquetFile(src)
    keep = [n for n in pf.schema_arrow.names if not str(n).startswith("__index_level_")]
    names = clean_column_names(keep)
    tmp = dest + ".partial"
    total = max(1, pf.metadata.num_rows)
    writer = None
    rows = 0
    try:
        for batch in iter_parquet_batches(pf, batch_rows, keep):
            if should_stop is not None and should_stop():
                raise JobCancelled("cancelled during Parquet ingestion")
            t = pa.Table.from_batches([batch]).rename_columns(names)
            if writer is None:
                writer = pq.ParquetWriter(tmp, t.schema, compression="snappy")
            writer.write_table(t)
            rows += t.num_rows
            if on_progress is not None:
                on_progress(rows / total, rows)
        if writer is None:
            writer = pq.ParquetWriter(tmp, pf.schema_arrow.empty_table().select(keep).rename_columns(names).schema)
        writer.close()
        writer = None
        os.replace(tmp, dest)
        return {"rows": rows, "cols": len(names), "engine": "arrow-streaming-parquet"}
    finally:
        if writer is not None:
            writer.close()
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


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
        for batch in iter_parquet_batches(pf, batch_rows):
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


def profile_memory_budget_bytes() -> int:
    """Working-memory budget for exact profiling (AGENTIX_PROFILE_MEM_MB, default 256)."""
    try:
        return max(16, int(os.getenv("AGENTIX_PROFILE_MEM_MB", "256"))) * 1024 * 1024
    except ValueError:
        return 256 * 1024 * 1024


def _column_batches(pf: pq.ParquetFile, col: str, batch_rows: int):
    """Finite float64 values of one column, batch by batch (nulls and NaN removed)."""
    for b in iter_parquet_batches(pf, batch_rows, [col]):
        arr = b.column(0)
        if arr.null_count:
            arr = pc.drop_null(arr)
        v = arr.to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
        if v.size and np.isnan(v).any():
            v = v[~np.isnan(v)]
        if v.size:
            yield v


def _order_statistics(pf: pq.ParquetFile, col: str, ks: List[int], budget_values: int, batch_rows: int,
                      lo: float, hi: float, bins: int = 65536) -> Dict[int, float]:
    """Exact k-th smallest values (0-based) of a column without holding it in memory.

    Histogram refinement: bucket counts over [lo, hi] locate the bucket holding
    each rank; values of that bucket are collected (bounded by budget_values)
    and sorted. Over-full buckets are refined recursively. Exact, O(passes * N)."""
    out: Dict[int, float] = {}
    pending = sorted(set(ks))
    ranges = [(lo, hi, 0, pending)]  # (range_lo, range_hi, rank_offset, ranks)
    for _ in range(64):
        if not ranges:
            break
        next_ranges = []
        for rlo, rhi, offset, rks in ranges:
            if rlo == rhi:
                for k in rks:
                    out[k] = rlo
                continue
            edges = np.linspace(rlo, rhi, bins + 1)
            counts = np.zeros(bins, dtype=np.int64)
            below = 0
            for v in _column_batches(pf, col, batch_rows):
                below += int(np.count_nonzero(v < rlo))
                inside = v[(v >= rlo) & (v <= rhi)]
                if inside.size:
                    counts += np.histogram(inside, bins=edges)[0]
            cum = np.cumsum(counts)
            # group requested ranks by bucket
            by_bucket: Dict[int, List[int]] = {}
            for k in rks:
                local = k - below
                b_idx = int(np.searchsorted(cum, local, side="right"))
                b_idx = min(b_idx, bins - 1)
                by_bucket.setdefault(b_idx, []).append(k)
            for b_idx, bks in by_bucket.items():
                b_lo, b_hi = edges[b_idx], edges[b_idx + 1]
                start = below + (int(cum[b_idx - 1]) if b_idx > 0 else 0)
                n_in = int(counts[b_idx])
                if n_in <= budget_values:
                    last = b_idx == bins - 1
                    parts = []
                    for v in _column_batches(pf, col, batch_rows):
                        m = (v >= b_lo) & ((v <= b_hi) if last else (v < b_hi))
                        if m.any():
                            parts.append(v[m])
                    vals = np.sort(np.concatenate(parts)) if parts else np.empty(0)
                    for k in bks:
                        out[k] = float(vals[k - start])
                else:
                    # Over-full bucket: tighten to the values actually present.
                    # Heavy ties (e.g. a 0/1 label) collapse to bmin == bmax,
                    # which answers every rank in the bucket at once.
                    last = b_idx == bins - 1
                    bmin, bmax = np.inf, -np.inf
                    for v in _column_batches(pf, col, batch_rows):
                        m = (v >= b_lo) & ((v <= b_hi) if last else (v < b_hi))
                        if m.any():
                            sel = v[m]
                            bmin = min(bmin, float(sel.min()))
                            bmax = max(bmax, float(sel.max()))
                    if bmin == bmax:
                        for k in bks:
                            out[k] = bmin
                    else:
                        next_ranges.append((bmin, bmax, start, bks))
        ranges = [(a, b, 0, ks_) for a, b, _, ks_ in next_ranges]
    if len(out) != len(pending):
        raise RuntimeError(f"order statistic selection did not converge for column {col}")
    return out


def _exact_iqr_outliers(pf: pq.ParquetFile, col: str, budget: int, batch_rows: int) -> int:
    """IQR outlier count identical to pandas ``Series.quantile`` (linear) + bounds."""
    n = 0
    vmin, vmax = np.inf, -np.inf
    for v in _column_batches(pf, col, batch_rows):
        n += v.size
        vmin = min(vmin, float(v.min()))
        vmax = max(vmax, float(v.max()))
    if n < 4:
        return 0
    budget_values = max(1024, budget // 8)

    def quantile(q: float, stats: Dict[int, float]) -> float:
        h = (n - 1) * q
        f = int(np.floor(h))
        c = min(f + 1, n - 1)
        return stats[f] + (h - f) * (stats[c] - stats[f])

    ranks = []
    for q in (0.25, 0.75):
        h = (n - 1) * q
        ranks += [int(np.floor(h)), min(int(np.floor(h)) + 1, n - 1)]
    if n <= budget_values:
        vals = np.empty(n, dtype=np.float64)
        pos = 0
        for v in _column_batches(pf, col, batch_rows):
            vals[pos:pos + v.size] = v
            pos += v.size
        vals.sort()  # in place
        stats = {k: float(vals[k]) for k in ranks}
        del vals
    else:
        stats = _order_statistics(pf, col, ranks, budget_values, batch_rows, vmin, vmax)
    q1, q3 = quantile(0.25, stats), quantile(0.75, stats)
    iqr = q3 - q1
    if iqr <= 0:
        return 0
    lo_b, hi_b = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    return int(sum(int(np.count_nonzero((v < lo_b) | (v > hi_b))) for v in _column_batches(pf, col, batch_rows)))


def _exact_duplicate_count(pf: pq.ParquetFile, batch_rows: int, budget: int, workdir: str,
                           on_batch=None) -> Tuple[int, Dict[str, int], int, int, int]:
    """Exact duplicate-row count with bounded memory.

    64-bit row hashes are partitioned by their top bits into 2^b spill files so
    each partition fits the budget; partitions are then sorted independently.
    Memory O(budget) instead of O(8 B x rows); disk 8 B/row, removed afterwards."""
    names = pf.schema_arrow.names
    total = pf.metadata.num_rows
    nulls = {n: 0 for n in names}
    rows = 0
    mem_bytes = 0
    parts_needed = max(1, -(-(total * 8) // budget))
    bits = max(0, int(np.ceil(np.log2(parts_needed))))
    k = 1 << bits
    import tempfile

    spill_dir = tempfile.mkdtemp(prefix="agentix-dupes-", dir=workdir) if k > 1 else None
    files = [open(os.path.join(spill_dir, f"p{i}.u64"), "wb") for i in range(k)] if k > 1 else []
    in_mem = np.empty(total, dtype=np.uint64) if k == 1 else None
    try:
        for batch in iter_parquet_batches(pf, batch_rows):
            n = batch.num_rows
            mem_bytes += batch.nbytes
            for i, name in enumerate(names):
                nulls[name] += batch.column(i).null_count
            h = _hash_frame(batch).astype(np.uint64, copy=False)
            if k == 1:
                in_mem[rows:rows + n] = h
            else:
                part = (h >> np.uint64(64 - bits)).astype(np.int64)
                order = np.argsort(part, kind="stable")
                hs, ps = h[order], part[order]
                bounds = np.searchsorted(ps, np.arange(k + 1))
                for i in range(k):
                    if bounds[i + 1] > bounds[i]:
                        hs[bounds[i]:bounds[i + 1]].tofile(files[i])
            rows += n
            if on_batch:
                on_batch(rows, total)
        dups = 0
        if k == 1:
            arr = in_mem[:rows]
            arr.sort()
            dups = int(rows - (1 + np.count_nonzero(arr[1:] != arr[:-1]))) if rows else 0
        else:
            for f in files:
                f.close()
            for i in range(k):
                arr = np.fromfile(os.path.join(spill_dir, f"p{i}.u64"), dtype=np.uint64)
                if arr.size:
                    arr.sort()
                    dups += int(arr.size - (1 + np.count_nonzero(arr[1:] != arr[:-1])))
                del arr
        return dups, nulls, rows, mem_bytes, k
    finally:
        for f in files:
            try:
                f.close()
            except Exception:
                pass
        if spill_dir:
            import shutil

            shutil.rmtree(spill_dir, ignore_errors=True)


def profile_parquet(path: str, dataset_name: str, batch_rows: int = 131_072,
                    memory_budget: Optional[int] = None) -> Dict[str, Any]:
    """Exact profile equivalent to the pandas ProfilingAgent output, in bounded memory.

    * nulls / rows: one streaming pass;
    * duplicates: exact, hash partitions spilled to disk when 8 B/row exceeds the budget;
    * IQR outliers: exact linear-interpolated quartiles via order-statistic
      selection over column batches (never the whole column above the budget).
    All statistics are exact (up to 64-bit row-hash collisions, p ~ N^2/2^65)."""
    budget = memory_budget or profile_memory_budget_bytes()
    pf = pq.ParquetFile(path)
    schema = pf.schema_arrow
    names = schema.names
    workdir = os.path.dirname(os.path.abspath(path))
    duplicates, nulls, rows, mem_bytes, partitions = _exact_duplicate_count(pf, batch_rows, budget, workdir)

    numeric_cols = [f.name for f in schema if _is_numeric(f.type)]
    outliers = 0
    for col in numeric_cols:
        outliers += _exact_iqr_outliers(pf, col, budget, batch_rows)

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
            "Profiling engine": "arrow-streaming-exact",
            "Approximate statistics": False,
            "Duplicate hash partitions": partitions,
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
