"""Event-loop responsiveness regression tests.

Root cause of the 50 s app-wide freeze seen in the user's log: ``async def``
route handlers that perform synchronous work (LLM HTTP calls, SQLAlchemy,
pandas, joblib, PaddleOCR) run directly on the single uvicorn event loop, so
one slow call blocks every other request, including /health.

1. Static guard: every ``async def`` HTTP handler must actually ``await``
   something. A coroutine handler that never awaits is pure synchronous work on
   the event loop and must be declared ``def`` (FastAPI then runs it in the
   threadpool) or offload explicitly via ``asyncio.to_thread``.
2. Dynamic guard: while a deliberately slow request is in flight, /health must
   still answer quickly against a real uvicorn server.
"""
import ast
import inspect
import socket
import textwrap
import threading
import time

import httpx
import pytest
import uvicorn

from core.api.main import app

# Framework-provided handlers (FastAPI docs) and trivially non-blocking ones.
ALLOWED_ASYNC_WITHOUT_AWAIT = {"openapi", "swagger_ui_html", "swagger_ui_redirect", "redoc_html"}


def _walk(routes):
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from _walk(inner.routes)
            continue
        sub = getattr(r, "routes", None)
        if sub and not hasattr(r, "endpoint"):
            yield from _walk(sub)
            continue
        yield r


def _async_handlers_without_await():
    offenders = []
    for r in _walk(app.routes):
        ep = getattr(r, "endpoint", None)
        if ep is None or not inspect.iscoroutinefunction(ep) or ep.__name__ in ALLOWED_ASYNC_WITHOUT_AWAIT:
            continue
        if type(r).__name__ == "APIWebSocketRoute":
            continue
        fn = ast.parse(textwrap.dedent(inspect.getsource(ep))).body[0]
        if not any(isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for n in ast.walk(fn)):
            offenders.append(f"{getattr(r, 'path', '?')} -> {ep.__module__}.{ep.__name__}")
    return offenders


def test_route_walker_sees_application_routes():
    paths = {getattr(r, "path", "") for r in _walk(app.routes)}
    assert {"/chat", "/insights", "/health"} <= paths, "walker must descend into included routers"


def test_no_async_handler_runs_purely_synchronous_work():
    offenders = _async_handlers_without_await()
    assert not offenders, "async handlers that never await (block the event loop):\n" + "\n".join(offenders)


@pytest.fixture
def live_server(monkeypatch):
    from core.auth import get_current_user
    from core.models.models import User

    def _fake_user():
        return User(id="loop-probe", email="loop@probe.local", hashed_password="!", role="user", is_active=True)

    app.dependency_overrides[get_current_user] = _fake_user
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=10)
    app.dependency_overrides.pop(get_current_user, None)


def test_health_stays_responsive_while_slow_llm_call_in_flight(live_server, monkeypatch):
    import core.api.v1.routes_platform as rp

    def slow_resolve(*a, **k):
        time.sleep(2.5)  # stands in for a cold Ollama model load / slow cloud call
        raise rp.LLMUnavailableError("probe: no model")

    monkeypatch.setattr(rp, "_resolve_active_llm", slow_resolve, raising=True)
    monkeypatch.setattr(rp, "llm_generate", lambda *a, **k: (time.sleep(2.5), "x")[1], raising=True)

    results = {}

    def fire_slow():
        try:
            t0 = time.perf_counter()
            r = httpx.post(f"{live_server}/api/v1/platform/chat", json={"query": "hi"}, timeout=30)
            results["slow_status"] = r.status_code
            results["slow_s"] = time.perf_counter() - t0
        except Exception as exc:  # pragma: no cover - diagnostic
            results["slow_error"] = repr(exc)

    th = threading.Thread(target=fire_slow)
    th.start()
    time.sleep(0.3)  # let the slow request reach its blocking section
    lat = []
    for _ in range(10):
        t0 = time.perf_counter()
        assert httpx.get(f"{live_server}/health", timeout=10).status_code == 200
        lat.append((time.perf_counter() - t0) * 1000)
        time.sleep(0.1)
    th.join(timeout=30)
    assert results.get("slow_s", 0) >= 2.0, f"probe request did not exercise the slow path: {results}"
    assert max(lat) < 250, f"/health blocked behind a slow request: {[round(x) for x in lat]} ms"


def test_ai_status_is_single_flight_under_stampede(live_server, monkeypatch):
    """6 identical /ai/status requests arriving together (seen in the user's log)
    must trigger ONE registry scan, not six."""
    import core.api.v1.routes_platform as rp

    calls = {"n": 0}

    def slow_scan():
        calls["n"] += 1
        time.sleep(0.4)
        return {"local_ollama_models": [], "probe": True}

    monkeypatch.setattr(rp, "_compute_ai_status", slow_scan)
    rp.invalidate_ai_status_cache()
    out = []
    ths = [threading.Thread(target=lambda: out.append(httpx.get(f"{live_server}/api/v1/platform/ai/status", timeout=10).status_code)) for _ in range(6)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert out == [200] * 6
    assert calls["n"] == 1, f"registry scanned {calls['n']} times for one burst"
    rp.invalidate_ai_status_cache()
