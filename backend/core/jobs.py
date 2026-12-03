"""Process-wide control for long-running dataset pipelines.

* A bounded worker pool (``AGENTIX_PIPELINE_CONCURRENCY``, default 1): uploads
  queue instead of running concurrently, so two multi-GB ingestions can never
  stack their memory use on a 16 GB laptop that is also running Ollama.
* Cooperative cancellation: stages and the streaming converters poll
  ``is_cancelled`` between batches.
* Live progress inside a stage (fraction + rows) for ``GET /jobs/{id}``.

Job state of record stays in the ``workflow_runs`` / ``pipeline_stages`` tables;
this module only holds transient, in-process signals.
"""
from __future__ import annotations

import contextvars
import os
import threading
import time
import queue
from typing import Any, Callable, Dict, Optional

current_run_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("agentix_current_run_id", default=None)

_lock = threading.Lock()
_cancelled: set = set()
_progress: Dict[str, Dict[str, Any]] = {}
_queue: "queue.Queue" = queue.Queue()
_workers: list = []


def _worker_loop() -> None:
    while True:
        item = _queue.get()
        if item is None:
            return
        try:
            item()
        except Exception:  # the orchestrator records failures in the DB itself
            pass
        finally:
            _queue.task_done()


def _ensure_workers() -> None:
    # Daemon threads (unlike ThreadPoolExecutor's): quitting the app never
    # blocks on an in-flight AutoML fit; the startup reaper then records the
    # interrupted run as failed with a reason.
    with _lock:
        _workers[:] = [t for t in _workers if t.is_alive()]
        try:
            n = max(1, int(os.getenv("AGENTIX_PIPELINE_CONCURRENCY", "1")))
        except ValueError:
            n = 1
        while len(_workers) < n:
            t = threading.Thread(target=_worker_loop, name=f"agentix-pipeline-{len(_workers)}", daemon=True)
            t.start()
            _workers.append(t)


def inline_mode() -> bool:
    """Tests run pipelines synchronously inside the request's background task."""
    return os.getenv("AGENTIX_PIPELINE_INLINE", "").lower() in ("1", "true")


def submit(run_id: str, fn: Callable[..., Any], *args: Any) -> None:
    def _runner():
        token = current_run_id.set(run_id)
        try:
            return fn(*args)
        finally:
            current_run_id.reset(token)
            with _lock:
                _cancelled.discard(run_id)
                _progress.pop(run_id, None)

    if inline_mode():
        _runner()
        return None
    set_progress(run_id, stage="queued", fraction=0.0)
    _ensure_workers()
    _queue.put(_runner)
    return None


def request_cancel(run_id: str) -> None:
    with _lock:
        _cancelled.add(run_id)


def is_cancelled(run_id: Optional[str] = None) -> bool:
    rid = run_id or current_run_id.get()
    if not rid:
        return False
    with _lock:
        return rid in _cancelled


def set_progress(run_id: Optional[str] = None, **fields: Any) -> None:
    rid = run_id or current_run_id.get()
    if not rid:
        return
    with _lock:
        entry = _progress.setdefault(rid, {})
        entry.update(fields)
        entry["updated_at"] = time.time()


def get_progress(run_id: str) -> Dict[str, Any]:
    with _lock:
        return dict(_progress.get(run_id, {}))


def stage_progress_callback(stage: str):
    """Rate-limited progress reporter (<= 4 updates/s) for streaming loops."""
    last = [0.0]

    def _cb(fraction: float, rows: int) -> None:
        now = time.monotonic()
        if now - last[0] >= 0.25 or fraction >= 1.0:
            last[0] = now
            set_progress(stage=stage, fraction=round(float(fraction), 4), rows=int(rows))

    return _cb


def shutdown(wait_seconds: float = 2.0) -> None:
    """Cancel queued and running pipelines; give the running one a moment to
    stop at a batch boundary (daemon workers never block process exit)."""
    with _lock:
        _cancelled.update(k for k in _progress.keys())
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        with _lock:
            if not _progress:
                return
        time.sleep(0.05)
