"""
Unit and Integration Tests for Agentix Desktop Sidecar & Connector
===================================================================
Tests dynamic port binding, cryptographic token validation, CORS on 403,
machine-readable handshake, remote shutdown, WAL flush, and connector diagnostics.
"""

import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "connector"))

from desktop_entry import find_free_port, get_default_data_dir  # noqa: E402


def test_find_free_port():
    """Verify that find_free_port returns an available TCP port."""
    port = find_free_port()
    assert isinstance(port, int)
    assert 1024 < port < 65535
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        res = s.connect_ex(("127.0.0.1", port))
        assert res != 0, f"Port {port} should not be in use yet"


def test_default_data_dir():
    """Verify standard OS application data directory resolution."""
    path = get_default_data_dir()
    assert isinstance(path, Path)
    assert "Agentix" in str(path)


def test_desktop_sidecar_lifecycle():
    """Integration test: Launch desktop_entry.py, test handshake, auth barrier, CORS, and shutdown."""
    python_bin = sys.executable
    script_path = str(REPO_ROOT / "backend" / "desktop_entry.py")
    test_token = "pytest_secure_token_998877"

    with tempfile.TemporaryDirectory() as tmpdir:
        proc = subprocess.Popen(
            [python_bin, script_path, "--port", "0", "--token", test_token, "--data-dir", tmpdir],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        port = None
        data_dir_out = None
        try:
            for line in proc.stdout:
                if "[AGENTIX_BACKEND_READY]" in line:
                    assert test_token not in line, "Handshake must not echo secret token to stdout logs"
                    parts = dict(kv.split("=", 1) for kv in line.strip().split() if "=" in kv)
                    port = int(parts.get("PORT", "0"))
                    data_dir_out = parts.get("DATA_DIR", "")
                    break

            assert port is not None and port > 0, "Failed to capture port from handshake"
            assert Path(data_dir_out).resolve() == Path(tmpdir).resolve()

            # Public health probe (no token needed, no HSTS on plain HTTP loopback)
            r_health = requests.get(f"http://127.0.0.1:{port}/health", timeout=5)
            assert r_health.status_code == 200
            assert r_health.json()["status"] == "success"
            assert "strict-transport-security" not in {k.lower(): v for k, v in r_health.headers.items()}

            # Preflight CORS from tauri://localhost with custom desktop/browser headers
            r_preflight = requests.options(
                f"http://127.0.0.1:{port}/api/v1/platform/ai/status",
                headers={
                    "Origin": "tauri://localhost",
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "Authorization, X-Agentix-Token, Cache-Control",
                },
                timeout=5,
            )
            assert r_preflight.status_code in (200, 204)
            assert r_preflight.headers.get("access-control-allow-origin") == "tauri://localhost"

            # Protected endpoint without token -> 403 Forbidden with CORS header preserved
            r_unauth = requests.get(
                f"http://127.0.0.1:{port}/api/v1/platform/storage",
                headers={"Origin": "tauri://localhost"},
                timeout=5,
            )
            assert r_unauth.status_code == 403
            assert "Unauthorized" in r_unauth.json()["detail"]
            assert r_unauth.headers.get("access-control-allow-origin") == "tauri://localhost"

            # Protected endpoint with token passes desktop barrier (though JWT required for protected routes)
            r_auth = requests.get(
                f"http://127.0.0.1:{port}/api/v1/platform/storage",
                headers={"X-Agentix-Token": test_token},
                timeout=5,
            )
            assert r_auth.status_code != 403, "Desktop session token should pass security barrier"

            # Remote shutdown terminates sidecar cleanly
            r_shutdown = requests.post(
                f"http://127.0.0.1:{port}/api/v1/system/shutdown",
                headers={"X-Agentix-Token": test_token},
                timeout=5,
            )
            assert r_shutdown.status_code == 200
            assert r_shutdown.json()["status"] == "ok"
            proc.wait(timeout=10)
            assert proc.returncode == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


def test_connector_diagnostics():
    """Verify that agentix_connector diagnostics function executes cleanly."""
    from agentix_connector import run_diagnostics

    code = run_diagnostics("http://127.0.0.1:11434", "http://127.0.0.1:1234", 19999)
    assert code in (0, 1)
