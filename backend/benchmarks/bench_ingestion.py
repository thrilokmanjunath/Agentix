#!/usr/bin/env python3
"""End-to-end dataset ingestion benchmark (upload -> pipeline -> preview).

Generates a reproducible synthetic CSV (mixed types, ~3% missing values, ~1%
duplicate rows, skewed categorical, a few malformed numeric cells) of a target
size, starts an isolated sidecar (``desktop_entry.py``) in a temp data dir,
registers a throwaway user, uploads through the real chunked API, polls the job
to completion, and records:

  upload_s, processing_s, end_to_end_s, peak server RSS (process tree),
  preview latency, throughput MB/s, final job status / error.

Peak RSS is sampled every 100 ms with psutil. Generated data and the temp data
directory are deleted afterwards (pass --keep to retain the CSV).

    python benchmarks/bench_ingestion.py --sizes 10,50,100 --json out.json
"""
from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil

BACKEND_DIR = Path(__file__).resolve().parents[1]
CHUNK = 8 * 1024 * 1024
TIER_TIMEOUT = 1800
PROTOCOL = 1  # set by --protocol; v2 = offset writes / resumable (new backend only)


def generate_csv(path: Path, target_mb: int, seed: int = 7) -> int:
    rnd = random.Random(seed)
    cats = ["north", "south", "east", "west"] + [f"region_{i}" for i in range(40)]
    weights = [40, 25, 15, 10] + [0.25] * 40
    header = "id,ts,amount,qty,score,category,flag,comment,label\n"
    target = target_mb * 1024 * 1024
    written = 0
    i = 0
    prev = None
    with open(path, "w", encoding="utf-8") as f:
        f.write(header)
        written += len(header)
        buf = []
        while written < target:
            if prev is not None and rnd.random() < 0.01:
                line = prev  # duplicate row
            else:
                amt = "" if rnd.random() < 0.03 else f"{rnd.lognormvariate(3, 1):.2f}"
                qty = "n/a" if rnd.random() < 0.001 else str(rnd.randint(0, 50))
                score = "" if rnd.random() < 0.03 else f"{rnd.random():.5f}"
                cat = rnd.choices(cats, weights)[0]
                flag = "true" if rnd.random() < 0.3 else "false"
                comment = "" if rnd.random() < 0.5 else f"note {rnd.randint(0, 99999)}"
                label = "1" if rnd.random() < 0.2 else "0"
                line = f"{i},2025-{rnd.randint(1,12):02d}-{rnd.randint(1,28):02d}T{rnd.randint(0,23):02d}:00:00,{amt},{qty},{score},{cat},{flag},{comment},{label}\n"
            prev = line
            buf.append(line)
            written += len(line)
            i += 1
            if len(buf) >= 50_000:
                f.write("".join(buf))
                buf.clear()
        f.write("".join(buf))
    return os.path.getsize(path)


class RssSampler(threading.Thread):
    def __init__(self, pid: int):
        super().__init__(daemon=True)
        self.proc = psutil.Process(pid)
        self.peak = 0.0
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            total = 0
            try:
                for p in [self.proc] + self.proc.children(recursive=True):
                    try:
                        total += p.memory_info().rss
                    except psutil.Error:
                        pass
            except psutil.Error:
                break
            self.peak = max(self.peak, total / 1048576)
            time.sleep(0.1)


def start_sidecar(data_dir: Path):
    token = secrets.token_hex(16)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = dict(os.environ)
    env.pop("DATABASE_URL", None)
    log = open(data_dir / "sidecar.log", "w")
    proc = subprocess.Popen(
        [sys.executable, str(BACKEND_DIR / "desktop_entry.py"), "--port", str(port), "--token", token, "--data-dir", str(data_dir / "appdata")],
        cwd=BACKEND_DIR, stdout=log, stderr=subprocess.STDOUT, env=env,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            if httpx.get(base + "/health", timeout=1).status_code == 200:
                return proc, base, token
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("sidecar did not become healthy")


def run_one(csv_path: Path, size_mb: int) -> dict:
    work = Path(tempfile.mkdtemp(prefix="agentix-ingest-"))
    proc, base, token = start_sidecar(work)
    sampler = RssSampler(proc.pid)
    sampler.start()
    result: dict = {"size_mb": size_mb, "bytes": csv_path.stat().st_size}
    try:
        h = {"X-Agentix-Token": token}
        with httpx.Client(base_url=base, headers=h, timeout=600) as c:
            email = f"bench_{secrets.token_hex(4)}@example.com"
            r = c.post("/api/v1/auth/register", json={"email": email, "password": "Bench-pass-123!", "full_name": "Bench"})
            r.raise_for_status()
            c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
            total = csv_path.stat().st_size
            n_chunks = (total + CHUNK - 1) // CHUNK
            t0 = time.perf_counter()
            init_body = {"file_name": csv_path.name, "total_chunks": n_chunks, "total_size": total}
            if PROTOCOL == 2:
                init_body["chunk_size"] = CHUNK
            r = c.post("/api/v1/dataset/upload/init", json=init_body)
            if r.status_code != 200:
                result.update(status="rejected_at_init", http=r.status_code, error=r.text[:300])
                return result
            upload_id = r.json()["upload_id"]
            with open(csv_path, "rb") as f:
                for idx in range(n_chunks):
                    data = f.read(CHUNK)
                    r = c.post("/api/v1/dataset/upload/chunk", data={"upload_id": upload_id, "chunk_index": str(idx)}, files={"chunk": ("blob", data)})
                    r.raise_for_status()
            r = c.post("/api/v1/dataset/upload/complete", json={"upload_id": upload_id, "file_name": csv_path.name})
            t_up = time.perf_counter()
            result["upload_s"] = round(t_up - t0, 2)
            if r.status_code != 200:
                result.update(status="rejected_at_complete", http=r.status_code, error=r.text[:300])
                return result
            body = r.json()
            job_id = body.get("job_id")
            ds_name = body.get("dataset_name")
            status = None
            poll_lat = []
            while time.perf_counter() - t_up < TIER_TIMEOUT:
                tp = time.perf_counter()
                jr = c.get(f"/api/v1/jobs/{job_id}")
                poll_lat.append((time.perf_counter() - tp) * 1000)
                j = jr.json()
                status = j.get("status")
                if status in ("completed", "failed", "error"):
                    result["job_error"] = (str(j.get("error"))[:300] if j.get("error") else None)
                    result["job_response_bytes"] = len(jr.content)
                    break
                time.sleep(0.5)
            t_done = time.perf_counter()
            result["processing_s"] = round(t_done - t_up, 2)
            result["end_to_end_s"] = round(t_done - t0, 2)
            result["status"] = status
            result["job_poll_ms_max"] = round(max(poll_lat), 1) if poll_lat else None
            tp = time.perf_counter()
            pr = c.get(f"/api/v1/dataset/{ds_name}/preview", params={"limit": 20})
            result["preview_ms"] = round((time.perf_counter() - tp) * 1000, 1)
            result["preview_http"] = pr.status_code
            result["throughput_mb_s"] = round(size_mb / max(result["end_to_end_s"], 1e-6), 2)
    except Exception as e:  # record failure behaviour rather than crash the suite
        result.setdefault("status", "exception")
        result["error"] = repr(e)[:300]
    finally:
        sampler.stop.set()
        time.sleep(0.2)
        result["peak_rss_mb"] = round(sampler.peak, 1)
        alive = proc.poll() is None
        result["sidecar_alive_after"] = alive
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
        du = sum(p.stat().st_size for p in (work / "appdata").rglob("*") if p.is_file()) if (work / "appdata").exists() else 0
        result["disk_used_mb"] = round(du / 1048576, 1)
        shutil.rmtree(work, ignore_errors=True)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="10,50,100")
    ap.add_argument("--json", default=None)
    ap.add_argument("--datadir", default=None, help="where to put generated CSVs")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--protocol", type=int, default=1, choices=[1, 2])
    ap.add_argument("--timeout-s", type=int, default=1800, help="per-tier processing timeout")
    a = ap.parse_args()
    global PROTOCOL, TIER_TIMEOUT
    PROTOCOL = a.protocol
    TIER_TIMEOUT = a.timeout_s
    gen_dir = Path(a.datadir or tempfile.mkdtemp(prefix="agentix-gen-"))
    gen_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for s in [int(x) for x in a.sizes.split(",")]:
        p = gen_dir / f"synthetic_{s}mb.csv"
        if not p.exists():
            generate_csv(p, s)
        free_gb = shutil.disk_usage(gen_dir).free / 1e9
        if free_gb < (s * 2.6) / 1000 + 1:  # raw .part + Parquet + working set
            out.append({"size_mb": s, "status": "skipped_insufficient_disk", "free_gb": round(free_gb, 1)})
            continue
        r = run_one(p, s)
        print(json.dumps(r), flush=True)
        out.append(r)
        if not a.keep:
            p.unlink(missing_ok=True)
    if a.json:
        Path(a.json).write_text(json.dumps({"platform": sys.platform, "cpu_count": os.cpu_count(), "results": out}, indent=2))


if __name__ == "__main__":
    main()
