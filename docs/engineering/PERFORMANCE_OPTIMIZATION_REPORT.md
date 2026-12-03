# Performance Optimization Report

Each row lists a root cause found in the audit, the change, and before/after numbers measured with the harnesses in `backend/benchmarks/`. Environment: Linux x86_64, 2 vCPU, 7 GB RAM, unless the row says otherwise.

## 1. Interactivity (the lag the user feels)

| Root cause | Change | Before | After |
|---|---|---|---|
| 49 `async def` handlers did blocking work on the single event loop. The log shows a 50 s app-wide freeze | Converted to `def` (threadpool), or the blocking work offloaded with `asyncio.to_thread`. Enforced by a static test | `/health` blocked **2,248 ms** behind a 2.5 s LLM call | < 250 ms (test); **p99 19 ms** during a 250 MB pipeline (end-to-end run) |
| `/ai/status` stampedes: polled every 15 s, on every window focus and by 5 components, with no coalescing | Server-side single-flight + 5 s TTL, invalidated when config changes; frontend polls every 30 s, focus refresh throttled, paused while hidden | 6 concurrent requests → 6 registry scans (1.0–1.6 s each, once a minute) | 1 scan; cached hit about 2 ms |
| Model discovery on every chat request (`/api/tags`, `/api/ps`, one `/api/show` per model) | 10 s TTL list cache (2 s when empty), cleared on pull and delete | O(M) HTTP calls per message | Cached |
| Chat re-rendered the 1,948-line console plus every message's markdown on **each token** | At most one React commit per animation frame; memoised markdown rows; instant scroll while streaming | About 140 commits per answer (log: 1,416 send spans across 10 streams) | ≤ 60 commits per second; only the streaming row re-parses. *Measured manually; no automated frontend benchmark* |
| Per-request telemetry instrumentation ran even with telemetry off (about 8 spans per request); 30% of traffic was CORS preflights | Instrumentation only when an exporter is configured; CORS `max_age=600`; no log line per `/health` | `/health` p50 1.95 ms, idle RSS 167.6 MB | 1.43 ms, 152.7 MB |
| Job polls stalled up to 9.9 s during 2 GB ingestion (GIL held by `np.unique` in profiling) | Arrow-compute quantiles; in-place sort | max poll 9,870 ms | **88 ms** |

## 2. Startup (frozen sidecar)

The source-level backend starts in about 1.1 s (`bench_startup.py`). The packaged app is slower because of how PyInstaller packs it. I built the shared `packaging/pyinstaller/backend.spec` both ways on Linux. PaddleOCR is not installed in this environment, so the archive is smaller than the Mac's 507 MB.

| Build | Artifact | Spawn → READY (median of 5, warm cache) | Spawn → `/health` | Idle RSS | `--smoke-check` |
|---|---|---|---|---|---|
| **onefile (shipping today)** | 681 MB single file | **5.21 s** | 5.28 s | 158.7 MB | 8.3 s, PASS |
| **onedir** (`AGENTIX_PYI_MODE=onedir`) | 1.4 GB folder | **1.23 s** (4.2× faster) | 1.30 s | 158.3 MB | 3.2 s, PASS |

- **Why onefile is slow.** It decompresses the whole archive into a new `_MEI*` folder on **every** launch, even when the OS file cache is warm. On macOS each newly extracted, unsigned dylib at a new path is also scanned by Gatekeeper/XProtect. That adds more time and is not reproducible here: **UNVERIFIED** until `scripts/bench/macos_startup_probe.sh` runs on the Mac.
- **Disk leak, reproduced.** The old shutdown sent SIGTERM and then SIGKILL 250 ms later. That killed the bootloader before it could clean up, leaving **a 1.4 GB `_MEI*` folder behind on every quit**. The new `wait_for_exit` waits up to 3 s for the process to exit and returns as soon as it does; with it, no folder is left. On your Mac, check `du -sh $TMPDIR/_MEI*` for leftovers from earlier versions.
- **Onedir is not the default yet.** The Tauri `externalBin` and Windows `build_backend.bat` expect one file, and onedir changes code-signing and notarization. It is opt-in and needs measuring on the Mac. The recommended rollout is in `ARCHITECTURE_EVOLUTION_PLAN.md` §D5.
- **Spec changes.**
  - `polars` is dropped from the bundle; the backend never imports it.
  - `--smoke-check` now imports `core.api.main`. It verified the real app imports in **both** frozen builds; before, a frozen build with a missing app import still passed CI.
- **Port race fixed.** The sidecar now binds its listening socket before printing the READY handshake. Before, it could print READY before the port was open, so the shell's first request could be refused. The reviewer saw the sidecar lifecycle test flake for this reason.

## 3. Data ingestion

See `LARGE_DATA_BENCHMARKS.md`. In short: 100 MB went from **351.9 s / 4.6 GB** peak to **45.1 s / 1.26 GB**. 500 MB to 2 GB were rejected before; they now finish in **61–101 s with peak memory flat at about 1.2–1.5 GB**. Preview takes 60–67 ms at any size (was 250 ms for 100 MB).

## 4. AI inference

| Change | Effect |
|---|---|
| `keep_alive=30m` | Ollama keeps the model loaded between turns. The log's cold-load first tokens (19.9 s and 27.8 s TTFT) are the target |
| `num_ctx` sized to the prompt, grow-only per model, capped by the model's own limit and `AGENTIX_OLLAMA_MAX_CTX` (16k) | Long grounded prompts (about 13.5k characters) are no longer silently truncated. Grow-only avoids reloading the model when the context changes between turns |
| One pooled keep-alive HTTP session for Ollama | No new TCP connection per call |
| In-band Ollama errors raise; an empty generation shows as an error | No more "Analysis complete." placeholder |
| Chat history uses the most recent 12 turns; regenerate no longer duplicates the user turn | Correctness (tests) |
| Local-only mode never calls cloud providers, not even to list models; picking a model can't change the privacy policy | Privacy (tests) |
| PaddleOCR prediction serialised; document jobs run on a bounded dedicated worker; uploads read with a cap | Thread-safety and memory |

Time-to-first-token and tokens/second need a live Ollama, which is not available in this workspace. **UNVERIFIED.** On the Mac, the sidecar logs `ollama_stream_metrics` (`load_duration`, `eval_count`, `eval_duration`) on every stream, so the numbers can be read straight from the log.

## Trade-offs I accepted

- **AutoML parallelism.** `n_jobs` is capped at cpu−2 to keep the UI and Ollama responsive. On a 2-vCPU host that means 1 worker, so the 10 MB tier is about 6 s slower (38 s vs 32 s). On an 8-core Mac it is 6 workers.
- **Sampling.** ML on large data uses a uniform sample (default 200k rows). This is disclosed in every stage output (`sampled`, `source_rows`). Profile, preview and counts always use the full data.
- **Staleness.** `/ai/status` can be up to 5 s stale, and a newly pulled model appears within 10 s. Both caches are invalidated by config, pull and delete.
