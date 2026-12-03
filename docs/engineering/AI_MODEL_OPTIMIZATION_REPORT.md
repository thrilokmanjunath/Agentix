# AI / Model Optimization Report

See also `PERFORMANCE_OPTIMIZATION_REPORT.md` §4. Each change has a regression test unless marked otherwise.

| Problem (evidence) | Fix | Test |
|---|---|---|
| Chat history sent the **oldest** 12 messages (`ORDER BY asc LIMIT 12`) | Most recent 12, in chronological order | `test_history_uses_most_recent_turns_in_order` |
| Regenerate sent the user turn twice | The answered turn is dropped from history | `test_regenerate_does_not_duplicate_user_turn` |
| An empty or errored Ollama stream was shown as "Analysis complete." | Error event; empty agent messages are not saved; the frontend placeholder is removed | `test_empty_generation_is_an_error_not_an_answer`, `test_ollama_in_band_stream_error_is_raised` |
| Picking any cloud model persisted `allow_cloud_fallback: true` globally; cloud discovery ran in local-only mode | The picker sends only provider and model; policy fields are admin-only; no cloud calls in local mode | `test_local_only_mode_never_contacts_cloud_providers`, `test_ai_policy_change_requires_admin` |
| No `keep_alive` or `num_ctx`: models unloaded and long prompts truncated (TTFT up to 27.8 s in the log) | `keep_alive=30m`; context sized to the prompt, grow-only, capped by the model's limit and 16k | `test_ollama_options_keep_model_warm_and_size_context` |
| Discovery (`/api/tags`, `/api/ps`, one `/api/show` per model) on every chat request; `/ai/status` stampedes | TTL caches plus single-flight | `test_ai_status_is_single_flight_under_stampede` |
| A new TCP connection per Ollama call | Pooled `requests.Session` | — |
| PaddleOCR `predict` shared across threads without a lock | Re-entrant predict lock | — (Paddle is not installed in this workspace) |
| Document ingestion was unbounded and read whole uploads into memory | Dedicated single-worker executor; capped read | Full suite |
| FTS grounding was unranked and not scoped to the selected documents | `AND document_id IN (…) ORDER BY rank`; tokens are quoted | — |
| Blocking LLM, AutoML and OCR calls ran on the event loop | `def` handlers or `to_thread` | Event-loop tests |
| AutoML on all rows with `n_jobs=-1` (309 s in the log) | Capped working set; `n_jobs=cpu−2` | Ingestion tier benchmarks |

**UNVERIFIED (needs live Ollama on the Mac):** the actual TTFT and tokens/s improvement from `keep_alive`, and OCR throughput. Every stream now logs `ollama_stream_metrics` (`load_duration`, `prompt_eval_count`, `eval_count`, `eval_duration`), so before/after numbers can be read straight from the sidecar log.

**Not changed (documented):**

- The in-memory hashed bag-of-words RAG store is still indexed on each chat with a dataset, and nothing queries it. It is safe to remove, but that is a product decision.
- Unused `embedding_json` is still computed for the first 8 chunks.
