#!/usr/bin/env python3
"""Reproducible backend startup + idle-latency benchmark for the Agentix sidecar.

Spawns ``desktop_entry.py`` (or a frozen sidecar binary via --binary) against an
isolated temporary data directory, then measures:

* time from process spawn to the ``[AGENTIX_BACKEND_READY]`` handshake line
* time from spawn to the first successful ``GET /health``
* resident memory (RSS) of the process tree once idle
* P50/P95/P99 latency of ``GET /health`` and token-gated ``GET /api/v1/system/health``

Usage:
    python benchmarks/bench_startup.py --runs 5 --json out.json
    python benchmarks/bench_startup.py --binary /path/to/agentix-backend --runs 3

Nothing here touches the user's real data directory.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import psutil

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
    return s[k]


def _get(url: str, token: str | None = None, timeout: float = 5.0) -> int:
    req = urllib.request.Request(url)
    if token:
        req.add_header("X-Agentix-Token", token)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read()
        return r.status


def _tree_rss_mb(proc: psutil.Process) -> float:
    total = 0
    for p in [proc] + proc.children(recursive=True):
        try:
            total += p.memory_info().rss
        except psutil.Error:
            pass
    return total / (1024 * 1024)


def one_run(binary: str | None, latency_samples: int) -> dict:
    data_dir = Path(tempfile.mkdtemp(prefix="agentix-bench-"))
    token = secrets.token_hex(16)
    port = 0
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    cmd = [binary] if binary else [sys.executable, str(BACKEND_DIR / "desktop_entry.py")]
    cmd += ["--port", str(port), "--token", token, "--data-dir", str(data_dir)]
    env = dict(os.environ)
    env.pop("DATABASE_URL", None)
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, cwd=BACKEND_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    ready_s = None
    log_lines: list[str] = []
    try:
        # Read handshake line
        deadline = t0 + 180
        while time.perf_counter() < deadline:
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    raise RuntimeError("sidecar exited early:\n" + "".join(log_lines[-40:]))
                continue
            log_lines.append(line)
            if "[AGENTIX_BACKEND_READY]" in line:
                ready_s = time.perf_counter() - t0
                break
        # drain stdout in background so the pipe never blocks the server
        import threading

        threading.Thread(target=lambda: [log_lines.append(l) for l in proc.stdout], daemon=True).start()

        base = f"http://127.0.0.1:{port}"
        health_s = None
        while time.perf_counter() < deadline:
            try:
                if _get(base + "/health", timeout=1) == 200:
                    health_s = time.perf_counter() - t0
                    break
            except Exception:
                time.sleep(0.02)
        time.sleep(1.0)
        ps = psutil.Process(proc.pid)
        idle_rss = _tree_rss_mb(ps)
        cpu_idle = ps.cpu_percent(interval=2.0)

        lat: dict[str, list[float]] = {"/health": [], "/api/v1/system/health": []}
        for path in lat:
            for _ in range(latency_samples):
                t = time.perf_counter()
                _get(base + path, token=token)
                lat[path].append((time.perf_counter() - t) * 1000)

        return {
            "handshake_s": ready_s,
            "first_health_s": health_s,
            "idle_rss_mb": round(idle_rss, 1),
            "idle_cpu_pct": cpu_idle,
            "latency_ms": {
                k: {"p50": round(_pct(v, 50), 2), "p95": round(_pct(v, 95), 2), "p99": round(_pct(v, 99), 2), "n": len(v)}
                for k, v in lat.items()
            },
            "log_bytes": sum(len(l) for l in log_lines),
        }
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
        shutil.rmtree(data_dir, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--samples", type=int, default=200)
    ap.add_argument("--binary", default=None)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    runs = [one_run(a.binary, a.samples) for _ in range(a.runs)]
    summary = {
        "runs": runs,
        "median_handshake_s": round(statistics.median(r["handshake_s"] for r in runs), 3),
        "median_first_health_s": round(statistics.median(r["first_health_s"] for r in runs), 3),
        "median_idle_rss_mb": round(statistics.median(r["idle_rss_mb"] for r in runs), 1),
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
    }
    out = json.dumps(summary, indent=2)
    print(out)
    if a.json:
        Path(a.json).write_text(out)


if __name__ == "__main__":
    main()
