# Large-Data Benchmarks

Harness: `backend/benchmarks/bench_ingestion.py`. It runs the real sidecar (`desktop_entry.py`) against an isolated data dir and exercises the real HTTP API: register, chunked upload (8 MB chunks), the 9-stage pipeline, then preview. Peak RSS is sampled every 100 ms across the process tree. The synthetic tall CSV has 9 columns of mixed types, about 3% missing values, about 1% duplicate rows, a skewed 44-level categorical column and rare malformed numeric cells (`n/a`). Generation is seeded with seed 7, so runs are reproducible.

Environment: Linux x86_64 workspace with **2 vCPU and 7 GB RAM**, Python 3.12, running from source. That is weaker than an M-series Mac, so these numbers are conservative. Thresholds: `AGENTIX_ML_MAX_ROWS=200000` (default) and `n_jobs = max(1, cpu−2)`.

## Results

| Tier | Baseline status | Baseline end-to-end | Baseline peak RSS | Optimised status | Upload | Processing | **End-to-end** | **Peak RSS** | Preview | Max job-poll latency | Disk used |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 10 MB | ok | 32.3 s | 1,117 MB | ok | 0.1 s | 38.2 s | 38.3 s | 947 MB | 26 ms | 30 ms | 20 MB |
| 100 MB | ok | **351.9 s** | **4,643 MB** | ok | 1.2 s | 43.9 s | **45.1 s** (7.8× faster) | **1,256 MB** (3.7× less) | 67 ms (was 250) | 100 ms | 149 MB |
| 500 MB | **rejected** (500 MB cap) | — | — | ok | 5.1 s | 55.6 s | **60.7 s** | **1,210 MB** | 63 ms | 72 ms | 694 MB |
| 1 GB | rejected | — | — | ok | 9.3 s | 66.2 s | **75.5 s** | **1,167 MB** | 62 ms | 76 ms | 1,373 MB |
| 2 GB | rejected | — | — | ok | 19.5 s | 81.9 s | **101.4 s** | **1,516 MB** | 60 ms | 88 ms | 2,729 MB |
| 5 GB (81 M rows) | rejected | — | — | ok* | 53.4 s | 159.0 s | **212.4 s** | **2,963 MB** | 70 ms | 113 ms | 6,799 MB |

\* The first 5 GB run **failed** in CleaningAgent. The orchestrator chose the processing engine from the raw file size (5 GB, more than 2/3 of RAM), so the 200k-row working sample was routed to the Dask engine. That surfaced a TypeError in Dask's cleaning path, which predates this work. **Fix:** after parsing, the engine is chosen by the size of the working Parquet (`PipelineOrchestrator._engine_for_working_set`). The re-run above completed.

The 1 GB file holds 16.3 M rows and the 2 GB file 32.4 M rows. The end-to-end pipeline is 250 MB in the production journey run.

**Peak memory is about flat (1.2–1.5 GB) from 100 MB to 2 GB.** The floor is model training on the capped 200k-row working set plus the Python, pandas and scikit-learn runtime. The baseline grew at about 46× the file size.

**Not fully constant above 2 GB.** Exact profiling keeps 8 bytes per row of row hashes (exact duplicate count) plus one numeric column (exact IQR quantiles), so memory grows by about 16 bytes per row. At 5 GB (81 M rows) that is about 1.3 GB, which explains the 3.0 GB peak. On an 8 GB MacBook that is also running Ollama, 5 GB is near the practical ceiling; it is O(N). **Next step (not implemented):** above a configurable row count, switch to approximate statistics (HyperLogLog duplicate estimate, t-digest quantiles) with O(1) memory, and label them as estimates.

### The first optimised round had a hidden scaling problem, fixed in round 2

The first optimised round still scaled with file size: peak RSS went 1.2 → 1.5 → 2.2 → 3.3 GB, and job polls stalled for up to 9.9 s. Measuring each stage separately on the 1 GB file found two causes.

| Stage (1 GB file) | Peak RSS | GIL stall | Time | Cause / fix |
|---|---|---|---|---|
| CSV → Parquet, 32 MB blocks | 2,090 MB | 5 ms | 12.8 s | Arrow's streaming reader keeps about 40 blocks in flight (measured: allocation is about 40× the block size and does not depend on file size). **Fix: 4 MB blocks** |
| CSV → Parquet, 4 MB blocks | **341 MB** | 4 ms | 11.3 s | — |
| Profile, pandas `np.unique` | 1,647 MB | **2,343 ms** | 22.0 s | List of hashes, then concatenate, then unique, which held the GIL. **Fix: preallocated in-place sort, plus Arrow-compute quantiles** |
| Profile, Arrow compute | **856 MB** | **5 ms** | **7.4 s** | Exact duplicate count unchanged (162,681) |

The fix was confirmed at 2 GB: conversion added about 35 MB of RSS and profiling took 14.5 s, both scaling linearly in time and not in memory.

## Correctness checks (pandas parity)

`tests/test_ingestion_v2.py`:

- the streamed Parquet is byte-for-byte equal to the `pd.read_csv` frame on fixtures, including a late type conflict;
- an int column that later contains a float is widened to float64, and a column that starts all-null is widened to float64, as pandas does;
- latin-1 bytes late in a file are re-decoded;
- files with short rows fall back to the pandas loader, so they are padded with NaN exactly as before;
- profile missing and duplicate counts equal pandas;
- duplicate hashing is stable across batches when nulls are present;
- the preview returns exactly the window `[offset, offset+limit)`.

## Failure and recovery behaviour

From `benchmarks/e2e_production_journey.py`, 35/35 PASS:

| Injected failure | Observed behaviour |
|---|---|
| Sidecar `kill -9` halfway through a 250 MB upload | Restart on the same data dir; `/upload/{id}/status` reported 16/32 chunks kept; `/complete` refused with 409 while incomplete; resume uploaded only the missing chunks; integrity verified |
| Corrupted chunk (per-chunk SHA-256 mismatch) | 422, chunk not written |
| Whole-file checksum mismatch | 422 at `/complete`, never finalised |
| Missing chunk (legacy v1 client) | 409 (before: a silently corrupted file) |
| Sidecar `kill -9` mid-pipeline | On restart the run is marked `failed` with a reason, never left "running"; other datasets intact; sessions persist |
| Insufficient disk | 507 at `/upload/init` (needs 2.5× the file size free) |
| `/health` during a 250 MB pipeline | p50 2.9 ms, p99 19.0 ms |

## Practical limits (no "unlimited" claim)

- **CSV, TSV and Parquet:** limited by free disk (about 2.5× the file size) and `AGENTIX_MAX_UPLOAD_GB` (default 10).
- **Memory:** stays about flat; the ML stages use a disclosed uniform sample above 200k rows.
- **JSON arrays and XLSX:** still need a full parse (the pandas loaders). Use JSONL, CSV or Parquet for multi-GB data.
- **5 GB and larger:** measured at 5 GB (above). Beyond that, memory is bounded by the profiling cost of 16 bytes per row until approximate statistics are added.
