#!/usr/bin/env python3
"""
Agentix Desktop Sidecar Entrypoint
==================================
Production-grade backend launcher for the Agentix Desktop application.
Features:
  - Ephemeral or static port binding strictly on 127.0.0.1
  - Per-session cryptographic token validation across HTTP and WebSocket scopes
  - Isolated OS user application data directory management via core.paths
  - Clean SQLite WAL checkpoint & shutdown handling on SIGTERM, SIGINT, or HTTP POST
  - Optional --smoke-check self-test mode for verifying packaged PyInstaller runtimes
"""

import argparse
import asyncio
import json
import multiprocessing
import os
import secrets
import signal
import socket
import sys
from pathlib import Path

# Add backend directory to path for both normal execution and PyInstaller bundles
if hasattr(sys, "_MEIPASS"):
    sys.path.insert(0, sys._MEIPASS)
else:
    sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))


def get_default_data_dir() -> Path:
    """Returns platform-standard application data directory for Agentix."""
    app_name = "Agentix"
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / app_name
    if sys.platform == "win32":
        app_data = os.getenv("APPDATA")
        return Path(app_data) / app_name if app_data else home / "AppData" / "Roaming" / app_name
    xdg_data = os.getenv("XDG_DATA_HOME")
    return Path(xdg_data) / app_name if xdg_data else home / ".local" / "share" / app_name


def ensure_desktop_jwt_secret(config_dir: Path) -> str:
    """Load existing per-install 64-char JWT secret or create one securely."""
    env_secret = (os.getenv("JWT_SECRET_KEY") or os.getenv("JWT_SECRET") or "").strip()
    if len(env_secret) >= 32:
        return env_secret

    config_dir.mkdir(parents=True, exist_ok=True)
    secret_path = config_dir / ".jwt_secret"
    if secret_path.exists():
        try:
            existing = secret_path.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        except OSError:
            pass

    generated = secrets.token_hex(32)
    try:
        secret_path.write_text(generated, encoding="utf-8")
        if os.name == "posix":
            os.chmod(secret_path, 0o600)
    except OSError:
        pass
    return generated


def find_free_port() -> int:
    """Finds an available ephemeral port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        return s.getsockname()[1]


def parse_arguments():
    parser = argparse.ArgumentParser(description="Agentix Desktop Backend Sidecar")
    parser.add_argument("--port", type=int, default=0, help="Port to bind to (0 = dynamic free port)")
    parser.add_argument("--token", type=str, default="", help="DEPRECATED (visible in ps): prefer AGENTIX_SESSION_TOKEN env")
    parser.add_argument("--instance", type=str, default="", help="Non-secret instance tag used by the desktop supervisor")
    parser.add_argument("--data-dir", type=str, default="", help="Directory for local database and storage")
    parser.add_argument("--cors-origin", type=str, default="", help="Additional CORS origins to permit")
    parser.add_argument("--smoke-check", action="store_true", help="Verify runtime imports and exit cleanly")
    return parser.parse_args()


def _preload_macos_openmp() -> None:
    if sys.platform != "darwin" or not hasattr(sys, "_MEIPASS"):
        return
    import ctypes
    for rel in (os.path.join("xgboost", "lib", "libomp.dylib"), "libomp.dylib"):
        cand = os.path.join(sys._MEIPASS, rel)
        if os.path.isfile(cand):
            try:
                ctypes.CDLL(cand, mode=getattr(ctypes, "RTLD_GLOBAL", 0))
                break
            except OSError:
                pass


def _run_smoke_check() -> int:
    import tempfile
    # Importing the app initialises a DB: keep it in a throwaway directory so a
    # smoke check never touches a real installation's data.
    _smoke_dir = tempfile.mkdtemp(prefix="agentix-smoke-")
    os.environ["AGENTIX_DATA_DIR"] = _smoke_dir
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_smoke_dir, "smoke.db")
    os.environ.setdefault("JWT_SECRET_KEY", secrets.token_hex(32))
    os.environ.setdefault("ENVIRONMENT", "production")
    os.environ.setdefault("TELEMETRY_ENABLED", "false")
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    os.environ.setdefault("FLAGS_enable_pir_api", "0")
    _preload_macos_openmp()
    results = {}
    for mod in [
        "fastapi",
        "uvicorn",
        "sqlalchemy",
        "cryptography",
        "keyring",
        "qrcode",
        "pandas",
        "sklearn",
        "xgboost",
        "lightgbm",
        "catboost",
        "shap",
        "pymupdf",
        "docx",
        "pptx",
        "reportlab",
        "PIL",
        "core.security.credentials",
        "core.system.backup",
        "core.documents.pipeline",
        "core.api.main",  # the real app: catches missing hidden imports in frozen builds
    ]:
        try:
            __import__(mod)
            results[mod] = "ok"
        except Exception as exc:
            cause = getattr(exc, "__cause__", None)
            results[mod] = f"error: {exc}" + (f" (cause: {cause})" if cause else "")

    for optional_mod in ["paddle", "paddleocr", "paddlex"]:
        try:
            __import__(optional_mod)
            results[optional_mod] = "ok"
        except Exception as exc:
            results[optional_mod] = f"unavailable: {exc}"
    try:
        from paddlex.utils.deps import get_dep_version
        results["paddlex_ocr_deps"] = (
            "ok"
            if get_dep_version("opencv-contrib-python") and get_dep_version("pypdfium2")
            else "unavailable"
        )
    except Exception as exc:
        results["paddlex_ocr_deps"] = f"unavailable: {exc}"

    print(json.dumps({"smoke_check": results}, indent=2))
    failed_core = [
        k
        for k, v in results.items()
        if k not in ("paddle", "paddleocr", "paddlex", "paddlex_ocr_deps") and not v.startswith("ok")
    ]
    return 1 if failed_core else 0


class DesktopTokenASIMiddleware:
    """Pure ASGI middleware enforcing per-session X-Agentix-Token on HTTP and WebSockets."""

    PUBLIC_PATHS = {
        "/health",
        "/metrics",
        "/docs",
        "/redoc",
        "/api/v1/openapi.json",
        "/api/v1/system/health",
        "/api/v1/system/liveness",
        "/api/v1/system/readiness",
    }

    def __init__(self, app, session_token: str, allowed_origins: list[str]):
        self.app = app
        self.session_token = session_token
        self.allowed_origins = set(allowed_origins)

    def _extract_token_from_scope(self, scope) -> str:
        headers = dict(scope.get("headers") or [])
        hdr_tok = headers.get(b"x-agentix-token")
        if hdr_tok:
            return hdr_tok.decode("utf-8", errors="ignore").strip()

        raw_qs = (scope.get("query_string") or b"").decode("utf-8", errors="ignore")
        if raw_qs:
            from urllib.parse import parse_qs
            qs = parse_qs(raw_qs)
            vals = qs.get("token")
            if vals:
                return vals[0].strip()
        return ""

    async def __call__(self, scope, receive, send):
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET")

        if scope_type == "http" and (path in self.PUBLIC_PATHS or method == "OPTIONS"):
            await self.app(scope, receive, send)
            return

        incoming = self._extract_token_from_scope(scope)
        if not incoming or not secrets.compare_digest(incoming, self.session_token):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 4403})
                return

            headers = dict(scope.get("headers") or [])
            origin = headers.get(b"origin", b"").decode("utf-8", errors="ignore")
            resp_headers = [(b"content-type", b"application/json")]
            if origin and (
                origin in self.allowed_origins
                or origin == "tauri://localhost"
                or origin in ("http://tauri.localhost", "https://tauri.localhost")
                or origin.startswith("http://127.0.0.1:")
                or origin.startswith("http://localhost:")
            ):
                resp_headers.extend([
                    (b"access-control-allow-origin", origin.encode("utf-8")),
                    (b"access-control-allow-credentials", b"true"),
                ])

            body = json.dumps({
                "status": "error",
                "detail": "Unauthorized local client: valid X-Agentix-Token header required.",
            }).encode("utf-8")
            await send({"type": "http.response.start", "status": 403, "headers": resp_headers})
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


def main():
    multiprocessing.freeze_support()
    _preload_macos_openmp()
    try:
        from core.services.http_utils import sanitize_tls_and_proxy_env
        sanitize_tls_and_proxy_env()
    except Exception:
        pass

    if sys.platform == "darwin":
        extra_paths = [
            "/opt/homebrew/bin",
            "/opt/homebrew/sbin",
            "/usr/local/bin",
            "/Applications/Ollama.app/Contents/Resources",
        ]
        current_path = os.environ.get("PATH", "")
        parts = [p for p in current_path.split(os.pathsep) if p]
        for p in reversed(extra_paths):
            if p not in parts and os.path.isdir(p):
                parts.insert(0, p)
        os.environ["PATH"] = os.pathsep.join(parts)

    args = parse_arguments()
    if args.smoke_check:
        sys.exit(_run_smoke_check())

    # 1. Determine Port & Session Token
    # Bind the listening socket NOW and hand it to uvicorn: no window in which
    # another process can take the port (find-then-bind race), and the socket
    # is already accepting into its backlog when the READY handshake is printed,
    # so the shell's first request can never be refused.
    listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name != "nt":
        listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listen_sock.bind(("127.0.0.1", args.port if args.port > 0 else 0))
    listen_sock.listen(2048)
    port = listen_sock.getsockname()[1]
    session_token = (
        (os.environ.get("AGENTIX_SESSION_TOKEN") or "").strip()
        or args.token.strip()
        or secrets.token_hex(24)
    )

    # 2. Prepare Persistent OS Application Data Directory
    data_dir = Path(args.data_dir).expanduser().resolve() if args.data_dir else get_default_data_dir().resolve()
    os.environ["AGENTIX_DATA_DIR"] = str(data_dir)
    os.environ["AGENTIX_SESSION_TOKEN"] = session_token
    os.environ["AGENTIX_DESKTOP_MODE"] = "true"
    os.environ["PORT"] = str(port)
    if not (os.getenv("OTEL_TRACES_EXPORTER_ENDPOINT") or "").strip():
        os.environ.setdefault("TELEMETRY_ENABLED", "false")

    from core.paths import (
        configure_runtime_env,
        get_attachments_dir,
        get_backups_dir,
        get_config_dir,
        get_datasets_dir,
        get_db_path,
        get_documents_dir,
        get_logs_dir,
        get_paddleocr_models_dir,
        get_reports_dir,
        get_temp_uploads_dir,
    )

    configure_runtime_env()
    for path_fn in (
        get_temp_uploads_dir,
        get_datasets_dir,
        get_documents_dir,
        get_attachments_dir,
        get_paddleocr_models_dir,
        get_reports_dir,
        get_backups_dir,
        get_logs_dir,
        get_config_dir,
    ):
        path_fn()

    # 3. Configure Security, Database & Origins BEFORE loading FastAPI / SQLAlchemy
    db_path = get_db_path()
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["JWT_SECRET_KEY"] = ensure_desktop_jwt_secret(get_config_dir())
    os.environ.setdefault("ENVIRONMENT", "production")

    allowed_origins = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "http://localhost:1420",
        "http://127.0.0.1:1420",
    ]
    if args.cors_origin:
        allowed_origins.extend([o.strip() for o in args.cors_origin.split(",") if o.strip()])
    os.environ["ALLOWED_ORIGINS"] = ",".join(allowed_origins)
    os.environ.setdefault("ALLOWED_ORIGIN_REGEX", r"^(https?://(127\.0\.0\.1|localhost|tauri\.localhost)(:\d+)?|tauri://localhost)$")

    # 4. Import Core Application
    import uvicorn
    from fastapi import Request
    from core.api.main import app
    from core.repositories.database import checkpoint_wal

    # 5. Graceful Shutdown Endpoint (flushes WAL checkpoint cleanly before exit)
    @app.post("/api/v1/system/shutdown")
    async def trigger_shutdown(request: Request):
        try:
            checkpoint_wal()
        except Exception:
            pass
        loop = asyncio.get_running_loop()
        loop.call_later(0.1, lambda: setattr(server, "should_exit", True))
        return {"status": "ok", "message": "Agentix desktop backend is shutting down."}

    # 6. Handshake emission when FastAPI startup completes
    @app.on_event("startup")
    async def on_startup():
        handshake_msg = (
            f"[AGENTIX_BACKEND_READY] "
            f"PORT={port} "
            f"DATA_DIR={data_dir} "
            f"PID={os.getpid()}"
        )
        print(handshake_msg, flush=True)

    @app.on_event("shutdown")
    async def on_shutdown():
        # Stop pipeline workers at their next batch boundary so quitting the app
        # never waits for (or is SIGKILLed during) a multi-GB ingestion. The
        # interrupted run is recorded 'cancelled'/'failed' and can be re-run.
        try:
            from core import jobs
            jobs.shutdown(wait_seconds=2.0)
        except Exception:
            pass
        checkpoint_wal()

    # Wrap with pure ASGI desktop token gate (supports HTTP, WebSockets, and CORS-safe 403)
    protected_app = DesktopTokenASIMiddleware(app, session_token=session_token, allowed_origins=allowed_origins)

    # 7. Configure & Start Uvicorn
    config = uvicorn.Config(
        app=protected_app,
        host="127.0.0.1",
        port=port,
        log_level="info",
        access_log=False,
    )
    server = uvicorn.Server(config)

    def handle_signal(sig, frame):
        print(f"\n[AGENTIX_BACKEND] Received signal {sig}, terminating gracefully...", flush=True)
        try:
            checkpoint_wal()
        except Exception:
            pass
        server.should_exit = True

    signal.signal(signal.SIGINT, handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_signal)

    try:
        server.run(sockets=[listen_sock])
    except Exception as e:
        print(f"[AGENTIX_BACKEND_ERROR] Server crash: {e}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
