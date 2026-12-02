# Data Scalability Plan

## Where the 500 MB limit comes from

| Limit | Location | Status after plan |
|---|---|---|
| `MAX_FILE_SIZE_MB = 500` (declared size at init, real bytes at reassembly) | `routes_data.py:33-34,119,182` | → `Settings.AGENTIX_MAX_UPLOAD_GB` (default 10) **plus** free-disk gate (≥ 2.5× file size free) |
| 16 MB per chunk | `routes_data.py:136` | kept |
| 100 MB per request (Content-Length) | `security.py:186-191` | kept — chunks are 2 MB |
| Engine routing pandas < 500 MB & < RAM/3 | `engines/execution.py:28-41` | CSV/TSV/JSONL always stream to Parquet; pandas only on the Parquet result's needed columns |
| JSON ≤ 20 MB fully loaded in format detection | `format_detector.py:305` | kept (detection only) |
| UI text "up to 500MB", dropzone no `maxSize` | `data-dock/page.tsx:246,167` | text from backend config |
| `MAX_ROWS = 2M` declared, never enforced | `routes_data.py:36` | removed from claims; not enforced |

The constant is not the real ceiling. The real ceiling is RAM: every pipeline stage loads the full frame (2–8 copies), sanitize is per-cell Python, and preview reads the whole file.

## Adaptive modes (thresholds to be set from the benchmark tiers, not guessed)

| Tier | Ingestion | Profiling | Preview | ML |
|---|---|---|---|---|
| Small | streaming convert (cheap) | full exact | row-group slice | full data |
| Medium/Large/Very large | streaming convert, bounded batches (≈64 MB blocks) | single pass over Parquet batches; exact counts, hashed duplicates | row-group slice + Parquet metadata counts | stratified sample capped by `AGENTIX_AUTOML_MAX_ROWS` |

## Upload lifecycle (additive, old clients keep working)

1. `POST /dataset/upload/init {file_name,total_chunks,total_size[,chunk_size,sha256]}` → `upload_id`; free-disk check; session metadata persisted as `session.json` in the upload dir (survives restart).
2. `POST /dataset/upload/chunk` writes at `index*chunk_size` into `data.part` (idempotent → retry-safe); optional `chunk_sha256` verified; out-of-range or oversized chunks rejected.
3. `GET /dataset/upload/{id}/status` → received indices, bytes → client resumes.
4. `POST /dataset/upload/complete` → verifies every index present and size == declared (and sha256 if given) → atomic rename → job queued. Incomplete upload is **never** marked ingested.
5. Sweeper removes sessions idle > 24 h.

## Format notes (documented practical limits, no "unlimited" claims)

* CSV/TSV/JSONL/Parquet: streaming → bounded memory; limited by disk.
* JSON array: needs full parse; practical limit ≈ RAM/6 — recommend JSONL/Parquet for large data.
* XLSX: openpyxl read-only streaming; slow (≈ tens of MB/min); xlsx itself caps at 1,048,576 rows.
* PDF/DOCX/PPTX/images: document pipeline, page-wise; separate cap.

## Verification

`backend/benchmarks/bench_ingestion.py` tiers 100 MB / 500 MB / 1 GB / 2 GB / 5 GB (disk-gated), recording upload s, processing s, peak RSS (100 ms sampling of the process tree), disk used, failure/recovery behaviour, output correctness (row counts). Results in `LARGE_DATA_BENCHMARKS.md`.
