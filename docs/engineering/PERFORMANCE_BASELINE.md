# Performance Baseline

All numbers come from repeatable harnesses in this repo, not estimates.

## Environment

| | |
|---|---|
| Host | Linux x86_64 cloud workspace, ~7 GB RAM |
| Python | 3.12, with the same package versions as the Mac's `backend/.venv` (frozen list taken from the user's machine) |
| Backend | Runs from source: `desktop_entry.py`, the same entry point the Tauri shell launches, with an isolated temp data dir |

**Not measurable here: the native macOS bundle.** That includes the Tauri shell, the PyInstaller onefile extraction and the Gatekeeper scan. Use `scripts/bench/macos_startup_probe.sh` on the Mac; until then these items are **UNVERIFIED**. Absolute times on an M-series Mac will differ; the ratios are what carry over.

## 1. Evidence of lag from the user's real runtime log

The log is `logs/backend.log`: 70 minutes of the desktop WebView's traffic.

| Symptom | Evidence |
|---|---|
| App-wide freeze | 15:18:57.077 → 15:19:47.5: no request completed for **50.4 s**. insights, eda, xai and recommendations all finished within 20 ms of each other, which is the event loop being blocked by one synchronous LLM call. Similar freezes of 8.8 s and 7.5 s appear elsewhere in the log |
| Polling stampede | `/ai/status`: 158 GETs, median gap 15 s, but 53 of 177 gaps were under 1 s, with up to 6 identical requests in 100 ms. A 1.0–1.6 s slow path fires about once a minute (39 SLA breaches, average 1,242 ms) |
| Slow preview | 1,254 ms to preview a 20 MB CSV (the whole file was loaded) |
| Slow first token | TTFT p50 2.55 s, max 27.8 s (cold model after a model switch or document embedding) |
| Training dominates | TrainingAgent took 309 s on a 47.6 MB Parquet |

## 2. Sidecar startup and idle latency

Harness: `backend/benchmarks/bench_startup.py --runs 3 --samples 200`.

| Metric (median of 3 runs) | Baseline | After phase D |
|---|---|---|
| Spawn → `[AGENTIX_BACKEND_READY]` | 1.23 s | 0.93 s |
| Spawn → first `/health` 200 | 1.33 s | 1.06 s |
| Idle RSS | 167.6 MB | 152.7 MB |
| `/health` p50 / p99 | 1.95 / 4.06 ms | 1.43 / 3.04 ms |
| Token-gated `/api/v1/system/health` p50 | 1.09 ms | 0.95 ms |

The Python import time of `core.api.main` is about 1.1 s; pandas is about 250 ms of that.

**Implication:** the source-level backend starts in about 1 s. The startup lag the user feels in the packaged app has to come from the frozen onefile archive (507 MB) being extracted on every launch. That is analysed separately in `PERFORMANCE_OPTIMIZATION_REPORT.md` §Frozen build.

## 3. Event-loop responsiveness under a slow request

Harness: `tests/test_event_loop_responsiveness.py` (real uvicorn server, a mocked 2.5 s LLM call).

| | Baseline | After |
|---|---|---|
| `/health` latency while `/platform/chat` waits on the LLM | **2,248 ms** (blocked for the whole call) | < 250 ms (test passes) |
| `async def` handlers doing purely synchronous work | 49 (static scan of baseline) | 0 (enforced by test) |
| `/ai/status` registry scans for a burst of 6 concurrent requests | 6 | 1 |

## 4. Dataset ingestion (end to end: upload → 9-stage pipeline → preview)

Harness: `backend/benchmarks/bench_ingestion.py`. The synthetic CSV has 9 mixed-type columns, about 3% missing values, about 1% duplicate rows, a skewed categorical column and malformed numeric cells. Peak RSS is sampled every 100 ms across the sidecar process tree.

| Tier | Baseline end-to-end | Baseline peak RSS | Baseline preview |
|---|---|---|---|
| 10 MB | 32.3 s | 1,117 MB | 52 ms |
| 100 MB | **351.9 s** | **4,643 MB** (46× the file size) | 250 ms |
| 500 MB | **rejected at init** (hard 500 MB cap) | — | — |
| 1 GB, 2 GB | rejected (cap); extrapolated from 100 MB, RAM would be exhausted on a 7 GB machine | — | — |

Post-optimisation results are in `LARGE_DATA_BENCHMARKS.md`.
