"""Shared HTTP, TLS CA-bundle, and loopback proxy-bypass utilities."""

from __future__ import annotations

import logging
import os
import socket
from typing import Any, Callable, Dict, Tuple, TypeVar
from urllib.parse import urlparse

import requests

logger = logging.getLogger("agentix_v2")

T = TypeVar("T")

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_CA_ENV_VARS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")
_PROXY_ENV_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
NO_PROXY_OVERRIDES: Dict[str, Any] = {"http": None, "https": None}


def _is_port_reachable(host: str, port: int, timeout: float = 0.08) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def sanitize_tls_and_proxy_env() -> None:
    """Scrub stale sandbox CA bundles / dead loopback proxies and enforce NO_PROXY for localhost."""
    for var in _CA_ENV_VARS:
        if var in os.environ:
            val = (os.environ.get(var) or "").strip()
            if not val or not os.path.exists(val):
                logger.info(f"[http_utils] Removing invalid/empty TLS CA bundle env {var}={val}")
                os.environ.pop(var, None)

    for var in _PROXY_ENV_VARS:
        if var not in os.environ:
            continue
        val = (os.environ.get(var) or "").strip()
        if not val:
            os.environ.pop(var, None)
            continue
        try:
            parsed = urlparse(val if "://" in val else f"http://{val}")
            host = (parsed.hostname or "").lower()
            port = parsed.port
            if host in LOOPBACK_HOSTS and port and not _is_port_reachable(host, port):
                logger.info(f"[http_utils] Removing unreachable local proxy env {var}={val}")
                os.environ.pop(var, None)
        except Exception:
            continue

    for np_var in ("NO_PROXY", "no_proxy"):
        existing = [x.strip() for x in (os.environ.get(np_var) or "").split(",") if x.strip()]
        changed = False
        for host in LOOPBACK_HOSTS:
            if host not in existing:
                existing.append(host)
                changed = True
        if changed or not os.environ.get(np_var):
            os.environ[np_var] = ",".join(existing)


def clean_subprocess_env() -> Dict[str, str]:
    """Return an environment dictionary safe for spawning local daemons like `ollama serve`."""
    sanitize_tls_and_proxy_env()
    env = os.environ.copy()
    for var in _PROXY_ENV_VARS:
        env.pop(var, None)
    return env


def local_request_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure local loopback requests never route through any HTTP/HTTPS proxy."""
    out = dict(kwargs)
    out.setdefault("proxies", dict(NO_PROXY_OVERRIDES))
    return out


def cloud_verify_arg() -> Any:
    """Return a valid CA bundle path if env vars were poisoned, else True."""
    sanitize_tls_and_proxy_env()
    for var in _CA_ENV_VARS:
        val = (os.environ.get(var) or "").strip()
        if val and os.path.exists(val):
            return val
    try:
        import certifi
        ca_path = certifi.where()
        if ca_path and os.path.exists(ca_path):
            return ca_path
    except Exception:
        pass
    return True


def call_with_cloud_resilience(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Execute a requests call, scrubbing broken CA bundles and retrying direct on ProxyError."""
    sanitize_tls_and_proxy_env()
    call_kw = dict(kwargs)
    call_kw.setdefault("verify", cloud_verify_arg())
    try:
        return fn(*args, **call_kw)
    except requests.exceptions.ProxyError:
        call_kw["proxies"] = dict(NO_PROXY_OVERRIDES)
        return fn(*args, **call_kw)
    except OSError as exc:
        if "CA certificate bundle" in str(exc) or "Could not find a suitable TLS" in str(exc):
            for var in _CA_ENV_VARS:
                os.environ.pop(var, None)
            call_kw["verify"] = cloud_verify_arg()
            return fn(*args, **call_kw)
        raise
