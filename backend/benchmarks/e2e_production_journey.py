#!/usr/bin/env python3
"""End-to-end production-mode journey against a real sidecar process.

Spawns ``desktop_entry.py`` exactly as the Tauri supervisor does (session token
via env, isolated data dir => ENVIRONMENT=production, desktop mode) and walks a
real user journey, including failure injection:

  first-run owner bootstrap -> token gate -> second user -> RBAC -> admin ops ->
  logout revocation -> resumable large upload -> pipeline -> paged preview ->
  event-loop probe during processing -> chat without a model (must error, not
  fabricate) -> local-only privacy -> hard crash mid-pipeline (kill -9) ->
  restart on same data dir -> persistence + recovery checks -> graceful shutdown.

Prints one PASS/FAIL line per check and a JSON summary. Exit code 1 on any FAIL.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "benchmarks"))
from bench_ingestion import generate_csv  # noqa: E402

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"check": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)
    return ok


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(data_dir: Path, token: str, port: int, log_path: Path) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "ENVIRONMENT", "AGENTIX_DESKTOP_MODE")}
    env["AGENTIX_SESSION_TOKEN"] = token
    env.setdefault("AGENTIX_ML_MAX_ROWS", "200000")
    log = open(log_path, "a")
    p = subprocess.Popen(
        [sys.executable, str(BACKEND / "desktop_entry.py"), "--port", str(port), "--instance", "e2e", "--data-dir", str(data_dir)],
        cwd=BACKEND, stdout=log, stderr=subprocess.STDOUT, env=env,
    )
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return p
        except Exception:
            time.sleep(0.05)
    raise RuntimeError("sidecar failed to start; see " + str(log_path))


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="agentix-e2e-"))
    data_dir = work / "appdata"
    log_path = work / "sidecar.log"
    token = secrets.token_hex(24)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    H = {"X-Agentix-Token": token}
    proc = start(data_dir, token, port, log_path)
    c = httpx.Client(base_url=base, headers=H, timeout=120)
    try:
        # ---------------------------------------------------------------- token gate & argv hygiene
        r = httpx.get(base + "/api/v1/auth/desktop/status", timeout=5)
        check("token gate: request without X-Agentix-Token rejected", r.status_code in (401, 403), str(r.status_code))
        try:
            cmdline = " ".join(open(f"/proc/{proc.pid}/cmdline").read().split("\0"))
            check("session token not visible in process argv", token not in cmdline)
        except OSError:
            pass

        st = c.get("/api/v1/auth/desktop/status").json()
        check("fresh install requires first-run setup", st.get("requires_first_run_setup") is True, json.dumps({k: st.get(k) for k in ("user_count", "has_owner")}))

        # ---------------------------------------------------------------- bootstrap
        r = c.post("/api/v1/auth/desktop/onboarding", json={"email": "owner@example.com", "full_name": "Owner", "password": "short"})
        check("onboarding rejects weak password", r.status_code == 400, str(r.status_code))
        r = c.post("/api/v1/auth/desktop/onboarding", json={"email": "owner@example.com", "full_name": "Owner", "password": "Owner-pass-2026"})
        ok = r.status_code == 200 and r.json()["user"]["role"] == "owner"
        check("first-run onboarding creates owner", ok, str(r.status_code))
        owner_tok = r.json().get("access_token") if r.status_code == 200 else None
        r = c.post("/api/v1/auth/desktop/onboarding", json={"email": "owner@example.com", "full_name": "x", "password": "Hijack-pass-99"})
        check("second onboarding refused (no takeover)", r.status_code == 409, str(r.status_code))
        r = c.post("/api/v1/auth/desktop/quick-login")
        check("password-less quick-login removed", r.status_code == 410 and "access_token" not in r.text, str(r.status_code))
        r = c.post("/api/v1/auth/login", data={"username": "owner@example.com", "password": "Hijack-pass-99"})
        check("owner password unchanged by takeover attempt", r.status_code == 401, str(r.status_code))

        def login(email, pw):
            return c.post("/api/v1/auth/login", data={"username": email, "password": pw})

        r = login("owner@example.com", "Owner-pass-2026")
        check("owner password login", r.status_code == 200, str(r.status_code))
        owner_tok = r.json()["access_token"]
        OA = {"Authorization": f"Bearer {owner_tok}"}

        # ---------------------------------------------------------------- second user & RBAC
        r = c.post("/api/v1/auth/register", json={"email": "ana@example.com", "password": "Analyst-pass-1", "full_name": "Ana", "role": "admin"})
        check("registration ignores requested admin role", r.status_code == 200 and r.json()["user"]["role"] == "user", str(r.status_code))
        user_id = r.json()["user"]["id"]
        UA = {"Authorization": f"Bearer {r.json()['access_token']}"}
        check("standard user denied admin API", c.get("/api/v1/admin/users", headers=UA).status_code == 403)
        r = c.get("/api/v1/admin/users", headers=OA)
        check("owner lists accounts (no hashes)", r.status_code == 200 and "hashed_password" not in r.text, f"{len(r.json().get('users', []))} users")
        check("user cannot change AI privacy policy",
              c.post("/api/v1/platform/ai/config", headers=UA, json={"inference_mode": "auto", "allow_cloud_fallback": True}).status_code == 403)
        r = c.patch(f"/api/v1/admin/users/{user_id}", headers=OA, json={"role": "admin"})
        check("owner promotes user to admin", r.status_code == 200 and r.json()["user"]["role"] == "admin")
        c.patch(f"/api/v1/admin/users/{user_id}", headers=OA, json={"role": "user"})
        r = c.patch(f"/api/v1/admin/users/{user_id}", headers=OA, json={"is_active": False})
        check("owner disables account", r.status_code == 200)
        check("disabled account: token revoked", c.get("/api/v1/auth/me", headers=UA).status_code in (401, 403))
        check("disabled account: login refused", login("ana@example.com", "Analyst-pass-1").status_code == 403)
        c.patch(f"/api/v1/admin/users/{user_id}", headers=OA, json={"is_active": True})
        check("re-enabled account can log in", login("ana@example.com", "Analyst-pass-1").status_code == 200)

        # ---------------------------------------------------------------- logout revocation
        tmp_tok = login("owner@example.com", "Owner-pass-2026").json()["access_token"]
        c.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {tmp_tok}"})
        check("logout revokes token immediately", c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tmp_tok}"}).status_code == 401)
        owner_tok = login("owner@example.com", "Owner-pass-2026").json()["access_token"]
        OA = {"Authorization": f"Bearer {owner_tok}"}

        # ---------------------------------------------------------------- resumable upload of a 250 MB CSV
        csv = work / "journey_250mb.csv"
        generate_csv(csv, 250)
        data_len = csv.stat().st_size
        CH = 8 * 1024 * 1024
        n = -(-data_len // CH)
        r = c.post("/api/v1/dataset/upload/init", headers=OA, json={"file_name": csv.name, "total_size": data_len, "total_chunks": n, "chunk_size": CH})
        check("upload init (250 MB, protocol v2)", r.status_code == 200, str(r.status_code))
        uid = r.json()["upload_id"]
        with open(csv, "rb") as f:
            def send(i):
                f.seek(i * CH)
                piece = f.read(CH)
                return c.post("/api/v1/dataset/upload/chunk", headers=OA,
                              data={"upload_id": uid, "chunk_index": str(i), "chunk_sha256": hashlib.sha256(piece).hexdigest()},
                              files={"chunk": ("b", piece)})
            for i in range(0, n // 2):
                send(i)
            # --- crash the sidecar mid-upload, restart, resume
            proc.send_signal(signal.SIGKILL)
            proc.wait()
            proc = start(data_dir, token, port, log_path)
            st = c.get(f"/api/v1/dataset/upload/{uid}/status", headers=OA).json()
            check("upload survives sidecar crash (resume state persisted)", st.get("received_chunks") == list(range(n // 2)),
                  f"{len(st.get('received_chunks', []))}/{n} chunks kept")
            early = c.post("/api/v1/dataset/upload/complete", headers=OA, json={"upload_id": uid, "file_name": csv.name})
            check("incomplete upload never finalized", early.status_code == 409)
            t0 = time.perf_counter()
            for i in st["missing_chunks"]:
                send(i)
        done = c.post("/api/v1/dataset/upload/complete", headers=OA, json={"upload_id": uid, "file_name": csv.name})
        check("resumed upload completes with verified integrity", done.status_code == 200, done.text[:120])
        job_id, ds = done.json()["job_id"], done.json()["dataset_name"]

        # ---------------------------------------------------------------- event-loop probe during processing
        lat = []
        status = None
        t_job = time.perf_counter()
        while time.perf_counter() - t_job < 1800:
            t = time.perf_counter()
            c.get("/health")
            lat.append((time.perf_counter() - t) * 1000)
            j = c.get(f"/api/v1/jobs/{job_id}", headers=OA).json()
            status = j.get("status")
            if status in ("completed", "failed"):
                break
            time.sleep(0.25)
        proc_s = time.perf_counter() - t_job
        check("pipeline completes on 250 MB", status == "completed", f"{proc_s:.1f}s; error={str(j.get('error'))[:120]}")
        p99 = sorted(lat)[int(0.99 * (len(lat) - 1))] if lat else -1
        check("UI-facing /health stays responsive during processing (p99 < 250 ms)", p99 < 250,
              f"p50={statistics.median(lat):.1f}ms p99={p99:.1f}ms n={len(lat)}")

        pv = c.get(f"/api/v1/dataset/{ds}/preview", headers=OA, params={"offset": 1_000_000, "limit": 5})
        body = pv.json().get("dataset", {})
        check("paged preview from the middle of the dataset", pv.status_code == 200 and [r["id"] for r in body.get("preview", [])][:1] == [1_000_000],
              f"rows={body.get('rows')} cols={body.get('columns')} {pv.elapsed.total_seconds()*1000:.0f}ms")
        lst = c.get("/api/v1/dataset/list", headers=OA).json()["datasets"]
        mine = next((d for d in lst if d["name"] == ds), {})
        check("dataset list shows real row/column counts", (mine.get("rows") or 0) > 1_000_000, f"rows={mine.get('rows')}")
        parser = j["result"]["ParserAgent"]["result"]
        check("ML working set capped and disclosed", parser["ml_working_set"]["sampled"] is True,
              json.dumps(parser["ml_working_set"]))

        # ---------------------------------------------------------------- AI paths without a model
        r = c.post("/api/v1/platform/chat/stream", headers=OA, json={"query": "Summarise the dataset"})
        events = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]
        fabricated = any(e.get("type") == "done" and e.get("response") for e in events)
        check("chat with no model available returns an error, never a fabricated answer",
              (r.status_code >= 400 or (events and events[-1].get("type") == "error")) and not fabricated,
              f"http={r.status_code} last={events[-1] if events else r.text[:80]}")
        t = time.perf_counter()
        st = c.get("/api/v1/platform/ai/status", headers=OA)
        check("/ai/status answers (local-only mode)", st.status_code == 200, f"{(time.perf_counter()-t)*1000:.0f}ms")

        # ---------------------------------------------------------------- crash mid-pipeline & restart
        csv2 = work / "crash_60mb.csv"
        generate_csv(csv2, 60, seed=11)
        raw = csv2.read_bytes()
        n2 = -(-len(raw) // CH)
        uid2 = c.post("/api/v1/dataset/upload/init", headers=OA, json={"file_name": csv2.name, "total_size": len(raw), "total_chunks": n2, "chunk_size": CH}).json()["upload_id"]
        for i in range(n2):
            c.post("/api/v1/dataset/upload/chunk", headers=OA, data={"upload_id": uid2, "chunk_index": str(i)}, files={"chunk": ("b", raw[i * CH:(i + 1) * CH])})
        job2 = c.post("/api/v1/dataset/upload/complete", headers=OA, json={"upload_id": uid2, "file_name": csv2.name}).json()["job_id"]
        time.sleep(3)
        proc.send_signal(signal.SIGKILL)
        proc.wait()
        proc = start(data_dir, token, port, log_path)
        j2 = c.get(f"/api/v1/jobs/{job2}", headers=OA).json()
        check("job interrupted by crash is marked failed, not left running", j2.get("status") in ("failed", "completed"), j2.get("status", ""))
        check("first dataset intact after crash + restart", c.get(f"/api/v1/dataset/{ds}/preview", headers=OA, params={"limit": 3}).status_code == 200)
        check("owner session persists across restart", c.get("/api/v1/auth/me", headers=OA).status_code == 200)
        check("password login after restart", login("owner@example.com", "Owner-pass-2026").status_code == 200)

        # ---------------------------------------------------------------- graceful shutdown
        r = c.post("/api/v1/system/shutdown", headers=OA)
        t = time.time()
        while proc.poll() is None and time.time() - t < 15:
            time.sleep(0.1)
        check("graceful shutdown endpoint stops the sidecar", proc.poll() is not None, f"exit={proc.poll()}")
    finally:
        c.close()
        if proc.poll() is None:
            proc.kill()
        fails = [r for r in RESULTS if r["status"] == "FAIL"]
        summary = {"passed": len(RESULTS) - len(fails), "failed": len(fails), "checks": RESULTS, "log": str(log_path)}
        out = os.environ.get("E2E_JSON")
        if out:
            Path(out).write_text(json.dumps(summary, indent=2))
        print(json.dumps({"passed": summary["passed"], "failed": summary["failed"]}))
        if not fails:
            shutil.rmtree(work, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
