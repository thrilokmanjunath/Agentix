import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional
from urllib.parse import urlparse

import requests

from core.config import settings
from core.context import current_user_id
from core.paths import get_repo_root, get_runtime_config_path
from core.security.credentials import credential_store, mask_secret
from core.services.http_utils import (
    NO_PROXY_OVERRIDES,
    call_with_cloud_resilience,
    clean_subprocess_env,
    sanitize_tls_and_proxy_env,
)

logger = logging.getLogger("agentix_v2")

_DEFAULT_RUNTIME_CONFIG_PATH = str(get_runtime_config_path())
# Retained at module scope so tests or runtime callers can inspect or override it
_RUNTIME_CONFIG_PATH = _DEFAULT_RUNTIME_CONFIG_PATH

_KEY_FIELD_MAP = {
    "gemini_api_key": ("gemini", "GEMINI_API_KEY"),
    "openai_api_key": ("openai", "OPENAI_API_KEY"),
    "anthropic_api_key": ("anthropic", "ANTHROPIC_API_KEY"),
    "openai_compatible_api_key": ("openai_compatible", "OPENAI_COMPATIBLE_API_KEY"),
}


class LLMUnavailableError(Exception):
    """Raised when no LLM backend could service the request.
    Surfaced as an honest 'unavailable' state instead of fabricating responses."""

    pass


def _resolve_runtime_config_path() -> str:
    if _RUNTIME_CONFIG_PATH != _DEFAULT_RUNTIME_CONFIG_PATH:
        return _RUNTIME_CONFIG_PATH
    return str(get_runtime_config_path())


def _mask_secret(secret: Optional[str]) -> str:
    return mask_secret(secret)


def _sanitize_error_text(text: str) -> str:
    """Ensure API keys never leak in error logs or user-facing messages."""
    clean = re.sub(r"([?&]key=)[^&\s\"']+", r"\1[REDACTED]", str(text))
    clean = re.sub(r"(sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{10,})", "[REDACTED]", clean)
    return clean


def _validate_local_endpoint(url: str) -> None:
    """Validate that local inference endpoints point to safe loopback or private LAN (SSRF prevention)."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'")
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            raise ValueError("Invalid endpoint URL")

        if hostname in ("169.254.169.254", "metadata.google.internal", "instance-data", "fd00:ec2::254"):
            raise ValueError(f"Prohibited metadata destination: {hostname}")

        allowed = (
            hostname in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
            or hostname.startswith("192.168.")
            or hostname.startswith("10.")
            or any(hostname.startswith(f"172.{i}.") for i in range(16, 32))
        )
        if not allowed:
            raise ValueError(f"Endpoint '{hostname}' is not a permitted local inference interface.")
    except Exception as e:
        raise LLMUnavailableError(f"Endpoint validation failure: {e}")


def _validate_external_endpoint(url: str) -> None:
    """Validate custom OpenAI-compatible HTTP/HTTPS endpoint while blocking cloud metadata SSRF."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("Base URL must start with http:// or https://")
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            raise ValueError("Invalid endpoint hostname")
        if hostname in ("169.254.169.254", "metadata.google.internal", "instance-data", "fd00:ec2::254"):
            raise ValueError(f"Prohibited metadata destination: {hostname}")
    except Exception as e:
        raise LLMUnavailableError(f"Endpoint validation failure: {e}")


def _apply_config_to_settings(cfg: Dict[str, Any]) -> None:
    """Apply non-empty persisted AI runtime settings onto in-memory settings."""
    field_map = {
        "ai_provider": "AI_PROVIDER",
        "inference_mode": "AI_INFERENCE_MODE",
        "allow_cloud_fallback": "AI_ALLOW_CLOUD_FALLBACK",
        "ollama_base_url": "OLLAMA_BASE_URL",
        "ollama_model": "OLLAMA_MODEL",
        "lm_studio_base_url": "LM_STUDIO_BASE_URL",
        "lm_studio_model": "LM_STUDIO_MODEL",
        "gemini_model": "GEMINI_MODEL",
        "openai_model": "OPENAI_MODEL",
        "anthropic_model": "ANTHROPIC_MODEL",
        "openai_compatible_base_url": "OPENAI_COMPATIBLE_BASE_URL",
        "openai_compatible_model": "OPENAI_COMPATIBLE_MODEL",
    }
    for key, attr in field_map.items():
        if key in cfg and cfg[key] is not None:
            val = cfg[key]
            if key in ("ollama_base_url", "lm_studio_base_url") and isinstance(val, str) and val.strip():
                try:
                    _validate_local_endpoint(val.strip())
                except LLMUnavailableError:
                    logger.warning(f"Ignoring unsafe local URL in config for {key}")
                    continue
            if key == "openai_compatible_base_url" and isinstance(val, str) and val.strip():
                try:
                    _validate_external_endpoint(val.strip())
                except LLMUnavailableError:
                    logger.warning("Ignoring unsafe openai_compatible_base_url in config")
                    continue
            setattr(settings, attr, val)


def _hydrate_keys_from_credential_store() -> None:
    """Load cloud provider keys securely from OS Keychain / encrypted vault into in-memory settings."""
    for _, (prov, attr) in _KEY_FIELD_MAP.items():
        if not getattr(settings, attr, None):
            secret = credential_store.get_secret(prov)
            if secret:
                setattr(settings, attr, secret)


def load_runtime_ai_config() -> None:
    """Load non-secret runtime AI config and migrate any legacy plaintext keys to OS Keychain."""
    try:
        cfg_path = Path(_resolve_runtime_config_path())
        if cfg_path.exists():
            credential_store.migrate_plaintext_file(cfg_path)

        # Also scrub legacy workspace config path if present
        legacy_path = get_repo_root() / "backend" / "data" / "ai_runtime_config.json"
        if legacy_path.exists() and legacy_path.resolve() != cfg_path.resolve():
            credential_store.migrate_plaintext_file(legacy_path)

        target_path = cfg_path if cfg_path.exists() else (legacy_path if legacy_path.exists() else None)
        if target_path and target_path.exists():
            data = json.loads(target_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _apply_config_to_settings(data)

        _hydrate_keys_from_credential_store()
    except Exception as e:
        logger.warning(f"Failed to load persisted AI runtime config: {e}")


# Load on module import in runtime servers (skip during pytest runs for determinism)
if not os.getenv("PYTEST_CURRENT_TEST") and "pytest" not in sys.modules:
    sanitize_tls_and_proxy_env()
    load_runtime_ai_config()


def _supports_temperature(model: Optional[str]) -> bool:
    low = (model or "").strip().lower()
    return not low.startswith(("o1", "o3", "o4", "gpt-5"))


def find_ollama_binary() -> Optional[str]:
    ollama_bin = shutil.which("ollama")
    if ollama_bin:
        return ollama_bin
    for candidate in (
        "/opt/homebrew/bin/ollama",
        "/usr/local/bin/ollama",
        "/Applications/Ollama.app/Contents/Resources/ollama",
    ):
        if os.path.exists(candidate):
            return candidate
    return None


def ensure_ollama_running(wait_seconds: float = 3.5) -> bool:
    """Return True if Ollama daemon is reachable, starting `ollama serve` locally if installed."""
    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    try:
        _validate_local_endpoint(base_url)
    except LLMUnavailableError:
        return False

    try:
        r = requests.get(f"{base_url}/api/tags", proxies=NO_PROXY_OVERRIDES, timeout=0.4)
        if r.status_code == 200:
            return True
    except Exception:
        pass

    if os.getenv("ENVIRONMENT", "development") == "production" and os.getenv("AGENTIX_DESKTOP_MODE", "").lower() != "true":
        return False

    parsed = urlparse(base_url)
    if (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return False

    ollama_bin = find_ollama_binary()
    if not ollama_bin:
        return False

    try:
        subprocess.Popen(
            [ollama_bin, "serve"],
            env=clean_subprocess_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as exc:
        logger.warning(f"Failed to start Ollama daemon: {exc}")
        return False

    deadline = time.monotonic() + max(0.5, wait_seconds)
    while time.monotonic() < deadline:
        try:
            r = requests.get(f"{base_url}/api/tags", proxies=NO_PROXY_OVERRIDES, timeout=0.4)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def save_runtime_ai_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    """
    Persist AI provider/model/inference-mode updates server-side.
    API keys are stored exclusively in OS Keychain (never written to plaintext JSON).
    """
    if isinstance(updates.get("ollama_base_url"), str) and updates["ollama_base_url"].strip():
        _validate_local_endpoint(updates["ollama_base_url"].strip())
    if isinstance(updates.get("lm_studio_base_url"), str) and updates["lm_studio_base_url"].strip():
        _validate_local_endpoint(updates["lm_studio_base_url"].strip())
    if isinstance(updates.get("openai_compatible_base_url"), str) and updates["openai_compatible_base_url"].strip():
        _validate_external_endpoint(updates["openai_compatible_base_url"].strip())

    cfg_path = Path(_resolve_runtime_config_path())
    existing: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}

    merged: Dict[str, Any] = {k: v for k, v in existing.items() if not str(k).endswith("_api_key")}
    for k, v in updates.items():
        if v is None:
            continue
        if k in _KEY_FIELD_MAP:
            stripped = str(v).strip()
            if not stripped or "..." in stripped:
                continue
            prov, attr = _KEY_FIELD_MAP[k]
            credential_store.set_secret(prov, stripped)
            setattr(settings, attr, stripped)
            try:
                from core.hardware.models import ModelRegistry
                ModelRegistry.clear_cloud_cache(prov)
            except Exception:
                pass
        elif k.endswith("_api_key"):
            continue
        else:
            if k == "ai_provider" and isinstance(v, str):
                v = _normalize_provider_name(v)
            merged[k] = v

    if updates.get("openai_compatible_base_url") is not None:
        try:
            from core.hardware.models import ModelRegistry
            ModelRegistry.clear_cloud_cache("openai_compatible")
        except Exception:
            pass

    prov = str(merged.get("ai_provider") or settings.AI_PROVIDER).lower()
    active_model = updates.get("active_model")
    if active_model:
        model_key_map = {
            "gemini": "gemini_model",
            "openai": "openai_model",
            "anthropic": "anthropic_model",
            "ollama": "ollama_model",
            "lm_studio": "lm_studio_model",
            "openai_compatible": "openai_compatible_model",
            "local_connector": "connector_model",
            "connector": "connector_model",
        }
        if prov in model_key_map:
            merged[model_key_map[prov]] = active_model

    _apply_config_to_settings(merged)

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    try:
        os.chmod(cfg_path, 0o600)
    except Exception:
        pass

    return get_masked_ai_config()


def _normalize_provider_name(provider: str) -> str:
    clean = (provider or "").strip().lower()
    if clean in ("custom_openai", "custom-openai", "openai-compatible"):
        return "openai_compatible"
    return clean


def set_provider_api_key(provider: str, secret: str) -> Dict[str, Any]:
    prov = _normalize_provider_name(provider)
    attr_map = {p: attr for p, attr in _KEY_FIELD_MAP.values()}
    if prov not in attr_map:
        raise ValueError(f"Unsupported key provider: {provider}")
    clean = secret.strip()
    if not clean or "..." in clean:
        raise ValueError("Invalid API key value.")
    masked = credential_store.set_secret(prov, clean)
    setattr(settings, attr_map[prov], clean)
    try:
        from core.hardware.models import ModelRegistry
        ModelRegistry.clear_cloud_cache(prov)
    except Exception:
        pass
    return {
        "provider": prov,
        "configured": True,
        "masked": masked,
        "storage_backend": credential_store.storage_backend_name(),
    }


def delete_provider_api_key(provider: str) -> Dict[str, Any]:
    prov = _normalize_provider_name(provider)
    attr_map = {p: attr for p, attr in _KEY_FIELD_MAP.values()}
    if prov not in attr_map:
        raise ValueError(f"Unsupported key provider: {provider}")
    credential_store.delete_secret(prov)
    setattr(settings, attr_map[prov], None)
    try:
        from core.hardware.models import ModelRegistry
        ModelRegistry.clear_cloud_cache(prov)
    except Exception:
        pass
    return {
        "provider": prov,
        "configured": False,
        "masked": "",
        "storage_backend": credential_store.storage_backend_name(),
    }


def get_provider_key_status() -> Dict[str, Any]:
    """Return masked status per cloud provider combining OS Keychain and in-memory settings."""
    status: Dict[str, Any] = {}
    store_status = credential_store.get_masked_status()
    for _, (prov, attr) in _KEY_FIELD_MAP.items():
        s_val = getattr(settings, attr, None)
        entry = dict(store_status.get(prov, {"configured": False, "masked": ""}))
        if s_val and not entry.get("configured"):
            entry = {
                "configured": True,
                "masked": mask_secret(s_val),
                "backend": credential_store.storage_backend_name(),
            }
        status[prov] = entry
    return status


def get_active_model_for_provider(provider: Optional[str] = None) -> Optional[str]:
    prov = (provider or settings.AI_PROVIDER).lower()
    if prov == "gemini":
        return settings.GEMINI_MODEL
    if prov == "openai":
        return settings.OPENAI_MODEL
    if prov == "anthropic":
        return settings.ANTHROPIC_MODEL
    if prov == "ollama":
        return settings.OLLAMA_MODEL
    if prov == "lm_studio":
        return settings.LM_STUDIO_MODEL
    if prov == "openai_compatible":
        return getattr(settings, "OPENAI_COMPATIBLE_MODEL", None)
    if prov in ("local_connector", "connector"):
        return getattr(settings, "CONNECTOR_MODEL", None) or "local-default"
    return None


def get_masked_ai_config() -> Dict[str, Any]:
    """Return non-secret AI settings & masked key hints for safe frontend consumption."""
    return {
        "ai_provider": settings.AI_PROVIDER,
        "active_model": get_active_model_for_provider(settings.AI_PROVIDER),
        "inference_mode": settings.AI_INFERENCE_MODE,
        "allow_cloud_fallback": settings.AI_ALLOW_CLOUD_FALLBACK,
        "ollama_base_url": settings.OLLAMA_BASE_URL,
        "ollama_model": settings.OLLAMA_MODEL,
        "lm_studio_base_url": settings.LM_STUDIO_BASE_URL,
        "lm_studio_model": settings.LM_STUDIO_MODEL,
        "gemini_model": settings.GEMINI_MODEL,
        "openai_model": settings.OPENAI_MODEL,
        "anthropic_model": settings.ANTHROPIC_MODEL,
        "openai_compatible_base_url": getattr(settings, "OPENAI_COMPATIBLE_BASE_URL", None),
        "openai_compatible_model": getattr(settings, "OPENAI_COMPATIBLE_MODEL", None),
        "has_gemini_key": bool(settings.GEMINI_API_KEY),
        "gemini_key_masked": _mask_secret(settings.GEMINI_API_KEY),
        "has_openai_key": bool(settings.OPENAI_API_KEY),
        "openai_key_masked": _mask_secret(settings.OPENAI_API_KEY),
        "has_anthropic_key": bool(settings.ANTHROPIC_API_KEY),
        "anthropic_key_masked": _mask_secret(settings.ANTHROPIC_API_KEY),
        "has_openai_compatible_key": bool(getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None)),
        "openai_compatible_key_masked": _mask_secret(getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None)),
        "key_storage_backend": credential_store.storage_backend_name(),
        "key_status": get_provider_key_status(),
    }


def _extract_api_error(resp: requests.Response) -> Optional[str]:
    try:
        err_json = resp.json()
        if isinstance(err_json, dict):
            if isinstance(err_json.get("error"), dict):
                msg = err_json["error"].get("message")
                if msg:
                    return _sanitize_error_text(str(msg))
            elif err_json.get("error"):
                return _sanitize_error_text(str(err_json["error"]))
    except Exception:
        pass
    return None


def _build_chat_messages(
    prompt: str,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    history: List[Dict[str, Any]] = []
    if messages:
        for m in messages:
            role = str(m.get("role") or "user")
            if role not in ("system", "user", "assistant"):
                role = "user"
            history.append({"role": role, "content": str(m.get("content") or "")})
    if not history or history[-1].get("role") != "user":
        history.append({"role": "user", "content": prompt})
    elif prompt and prompt.strip() and not messages:
        history[-1]["content"] = prompt

    if images:
        history[-1]["images"] = images
    return history


_HTTP_SESSION_LOCK = threading.Lock()
_HTTP_SESSION: Optional[requests.Session] = None


def _ollama_http() -> requests.Session:
    """One pooled keep-alive session for the local Ollama daemon (was a new
    TCP connection per call)."""
    global _HTTP_SESSION
    with _HTTP_SESSION_LOCK:
        if _HTTP_SESSION is None:
            sess = requests.Session()
            sess.trust_env = False  # loopback: never route through a proxy
            adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=8)
            sess.mount("http://", adapter)
            _HTTP_SESSION = sess
        return _HTTP_SESSION


OLLAMA_KEEP_ALIVE = os.getenv("AGENTIX_OLLAMA_KEEP_ALIVE", "30m")
OLLAMA_MAX_CTX = int(os.getenv("AGENTIX_OLLAMA_MAX_CTX", "16384"))
_OLLAMA_CTX_BY_MODEL: Dict[str, int] = {}


def _ollama_options(messages_or_prompt: Any, model: str) -> Dict[str, Any]:
    """Keep the model resident between turns and size the context window to the
    prompt, so long grounded prompts are not silently truncated by Ollama's
    small default context. Memory-aware: only grows beyond the default when the
    prompt needs it, capped by the model's own limit and AGENTIX_OLLAMA_MAX_CTX."""
    if isinstance(messages_or_prompt, list):
        chars = sum(len(str(m.get("content", ""))) for m in messages_or_prompt)
    else:
        chars = len(str(messages_or_prompt or ""))
    est_tokens = int(chars / 3.5) + 1024
    extra: Dict[str, Any] = {"keep_alive": OLLAMA_KEEP_ALIVE}
    model_max = 0
    try:
        from core.hardware.models import _OLLAMA_SHOW_CACHE

        key = f"{settings.OLLAMA_BASE_URL.rstrip('/')}::{model}"
        info = (_OLLAMA_SHOW_CACHE.get(key) or (0, {}))[1]
        model_max = int(info.get("context_length") or 0)
    except Exception:
        pass
    # Sticky, grow-only context per model: Ollama reloads a model whenever
    # num_ctx changes, so never shrink between turns.
    current = _OLLAMA_CTX_BY_MODEL.get(model, 0)
    if est_tokens > max(4096, current):
        ctx = max(4096, current)
        while ctx < est_tokens and ctx < OLLAMA_MAX_CTX:
            ctx *= 2
        ctx = min(ctx, OLLAMA_MAX_CTX)
        if model_max:
            ctx = min(ctx, model_max)
        _OLLAMA_CTX_BY_MODEL[model] = max(current, ctx)
    if _OLLAMA_CTX_BY_MODEL.get(model):
        extra["options"] = {"num_ctx": _OLLAMA_CTX_BY_MODEL[model]}
    return extra


def _generate_ollama(
    prompt: str,
    model: str,
    timeout: int,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    _validate_local_endpoint(base_url)
    try:
        if messages or images:
            raw_msgs = _build_chat_messages(prompt, messages=messages, images=images)
            ollama_msgs = []
            for m in raw_msgs:
                entry: Dict[str, Any] = {"role": m["role"], "content": m["content"]}
                if m.get("images"):
                    entry["images"] = [img["base64"] for img in m["images"] if img.get("base64")]
                ollama_msgs.append(entry)
            resp = _ollama_http().post(
                f"{base_url}/api/chat",
                json={"model": model, "messages": ollama_msgs, "stream": False, **_ollama_options(ollama_msgs, model)},
                timeout=(5, timeout),
            )
            resp.raise_for_status()
            text = resp.json().get("message", {}).get("content", "").strip()
        else:
            resp = _ollama_http().post(
                f"{base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False, **_ollama_options(prompt, model)},
                timeout=(5, timeout),
            )
            resp.raise_for_status()
            text = resp.json().get("response", "").strip()

        if not text:
            raise LLMUnavailableError(f"Ollama model '{model}' returned an empty response.")
        return text
    except requests.RequestException as e:
        logger.warning(f"Ollama call failed: {e}")
        raise LLMUnavailableError(f"Ollama service error: {e}")


def _openai_style_messages(
    prompt: str,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    raw_msgs = _build_chat_messages(prompt, messages=messages, images=images)
    out: List[Dict[str, Any]] = []
    for m in raw_msgs:
        if m.get("images"):
            parts: List[Dict[str, Any]] = [{"type": "text", "text": str(m.get("content") or "")}]
            for img in m["images"]:
                b64 = img.get("base64")
                mime = img.get("mime_type") or "image/png"
                if b64:
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            out.append({"role": m["role"], "content": parts})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def _generate_openai_style(
    base_url: str,
    api_key: Optional[str],
    model: str,
    prompt: str,
    timeout: int,
    provider_label: str,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
    is_local: bool = False,
) -> str:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: Dict[str, Any] = {
        "model": model,
        "messages": _openai_style_messages(prompt, messages=messages, images=images),
        "stream": False,
    }
    if _supports_temperature(model):
        payload["temperature"] = 0.3
    try:
        req_kw: Dict[str, Any] = {
            "headers": headers,
            "json": payload,
            "timeout": (8, timeout),
        }
        if is_local:
            resp = requests.post(f"{base_url.rstrip('/')}/chat/completions", proxies=NO_PROXY_OVERRIDES, **req_kw)
        else:
            resp = call_with_cloud_resilience(requests.post, f"{base_url.rstrip('/')}/chat/completions", **req_kw)
        if not resp.ok:
            api_msg = _extract_api_error(resp) or f"HTTP {resp.status_code} from {provider_label}"
            raise LLMUnavailableError(f"{provider_label} service error: {api_msg}")
        data = resp.json()
        choices = data.get("choices", [])
        if not choices:
            raise LLMUnavailableError(f"{provider_label} returned no response choices.")
        return choices[0].get("message", {}).get("content", "").strip()
    except LLMUnavailableError:
        raise
    except Exception as e:
        safe = _sanitize_error_text(str(e))
        logger.warning(f"{provider_label} call failed: {safe}")
        raise LLMUnavailableError(f"{provider_label} service error: {safe}")


def _generate_lm_studio(
    prompt: str,
    model: str,
    timeout: int,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    base_url = settings.LM_STUDIO_BASE_URL.rstrip("/")
    _validate_local_endpoint(base_url)
    return _generate_openai_style(
        base_url, None, model, prompt, timeout, "LM Studio", messages=messages, images=images, is_local=True
    )


def _generate_openai(
    prompt: str,
    model: str,
    timeout: int,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    api_key = settings.OPENAI_API_KEY
    if not api_key:
        raise LLMUnavailableError("OpenAI API key is not configured.")
    return _generate_openai_style(settings.OPENAI_BASE_URL, api_key, model, prompt, timeout, "OpenAI", messages=messages, images=images)


def _generate_openai_compatible(
    prompt: str,
    model: str,
    timeout: int,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    base_url = getattr(settings, "OPENAI_COMPATIBLE_BASE_URL", None)
    api_key = getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None)
    if not base_url:
        raise LLMUnavailableError("Custom OpenAI-Compatible base URL is not configured.")
    _validate_external_endpoint(base_url)
    return _generate_openai_style(base_url, api_key, model, prompt, timeout, "Custom Provider", messages=messages, images=images)


def _gemini_payload(
    prompt: str,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    raw_msgs = _build_chat_messages(prompt, messages=messages, images=images)
    contents: List[Dict[str, Any]] = []
    system_texts: List[str] = []
    for m in raw_msgs:
        if m["role"] == "system":
            system_texts.append(m["content"])
            continue
        role = "model" if m["role"] == "assistant" else "user"
        parts: List[Dict[str, Any]] = []
        if m.get("content"):
            parts.append({"text": m["content"]})
        for img in m.get("images") or []:
            if img.get("base64"):
                parts.append({"inlineData": {"mimeType": img.get("mime_type") or "image/png", "data": img["base64"]}})
        contents.append({"role": role, "parts": parts or [{"text": ""}]})
    payload: Dict[str, Any] = {"contents": contents}
    if system_texts:
        payload["systemInstruction"] = {"parts": [{"text": "\n".join(system_texts)}]}
    return payload


def _generate_gemini(
    prompt: str,
    model: str,
    timeout: int,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    api_key = settings.GEMINI_API_KEY
    if not api_key:
        raise LLMUnavailableError("Google Gemini API key is not configured.")
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = call_with_cloud_resilience(
            requests.post,
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            json=_gemini_payload(prompt, messages=messages, images=images),
            timeout=(8, timeout),
        )
        if not resp.ok:
            api_msg = _extract_api_error(resp) or f"HTTP {resp.status_code} from Gemini API"
            raise LLMUnavailableError(f"Gemini service error: {api_msg}")
        data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            raise LLMUnavailableError("Gemini returned no candidates.")
        parts = candidates[0].get("content", {}).get("parts", [])
        text_parts = [p.get("text", "") for p in parts if not p.get("thought") and p.get("text")]
        if not text_parts:
            text_parts = [p.get("text", "") for p in parts if p.get("text")]
        return "\n".join(text_parts).strip()
    except LLMUnavailableError:
        raise
    except Exception as e:
        safe_err = _sanitize_error_text(str(e))
        logger.warning(f"Gemini call failed: {safe_err}")
        raise LLMUnavailableError(f"Gemini service error: {safe_err}")


def _anthropic_payload(
    prompt: str,
    model: str,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
    stream: bool = False,
) -> Dict[str, Any]:
    raw_msgs = _build_chat_messages(prompt, messages=messages, images=images)
    system_texts: List[str] = []
    anth_msgs: List[Dict[str, Any]] = []
    for m in raw_msgs:
        if m["role"] == "system":
            system_texts.append(m["content"])
            continue
        if m.get("images"):
            blocks: List[Dict[str, Any]] = []
            for img in m["images"]:
                if img.get("base64"):
                    blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": img.get("mime_type") or "image/png",
                                "data": img["base64"],
                            },
                        }
                    )
            blocks.append({"type": "text", "text": str(m.get("content") or "")})
            anth_msgs.append({"role": m["role"], "content": blocks})
        else:
            anth_msgs.append({"role": m["role"], "content": str(m.get("content") or "")})
    payload: Dict[str, Any] = {
        "model": model,
        "max_tokens": 4096,
        "messages": anth_msgs,
        "stream": stream,
    }
    if system_texts:
        payload["system"] = "\n".join(system_texts)
    return payload


def _generate_anthropic(
    prompt: str,
    model: str,
    timeout: int,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    api_key = settings.ANTHROPIC_API_KEY
    if not api_key:
        raise LLMUnavailableError("Anthropic API key is not configured.")
    try:
        resp = call_with_cloud_resilience(
            requests.post,
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            json=_anthropic_payload(prompt, model=model, messages=messages, images=images, stream=False),
            timeout=(8, timeout),
        )
        if not resp.ok:
            api_msg = _extract_api_error(resp) or f"HTTP {resp.status_code} from Anthropic API"
            raise LLMUnavailableError(f"Anthropic service error: {api_msg}")
        data = resp.json()
        content = data.get("content", [])
        if not content:
            raise LLMUnavailableError("Anthropic returned no content blocks.")
        texts = [block.get("text", "") for block in content if block.get("type") == "text"]
        return "\n".join(texts).strip()
    except LLMUnavailableError:
        raise
    except Exception as e:
        safe = _sanitize_error_text(str(e))
        logger.warning(f"Anthropic call failed: {safe}")
        raise LLMUnavailableError(f"Anthropic service error: {safe}")


def _run_coroutine_sync(coro):
    """Executes an async coroutine synchronously, safely handling running event loops."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    else:
        return asyncio.run(coro)


def model_supports_vision(provider: str, model: Optional[str]) -> bool:
    prov = (provider or settings.AI_PROVIDER).lower()
    if prov in ("gemini", "openai", "anthropic"):
        return True
    if prov == "ollama":
        from core.hardware.models import ModelRegistry

        chosen = model or settings.OLLAMA_MODEL or ""
        return bool(ModelRegistry.inspect_ollama_model(chosen).get("supports_vision", False))
    from core.hardware.models import _infer_vision_hint

    return _infer_vision_hint(model or "")


def _enforce_local_policy(target_provider: str) -> None:
    if settings.AI_INFERENCE_MODE == "local" and target_provider not in (
        "ollama",
        "lm_studio",
        "local_connector",
        "connector",
    ):
        raise LLMUnavailableError(
            f"External cloud provider '{target_provider}' is blocked by institutional local-only policy."
        )


def generate(
    prompt: str,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    timeout: Optional[int] = None,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> str:
    """
    Unified LLM generation entrypoint supporting text, multi-turn history, and vision attachments.
    Adheres strictly to AI_INFERENCE_MODE ('local', 'cloud', 'auto').
    """
    req_timeout = timeout or settings.AI_REQUEST_TIMEOUT
    inference_mode = settings.AI_INFERENCE_MODE
    target_provider = (provider or settings.AI_PROVIDER).lower()
    _enforce_local_policy(target_provider)

    try:
        if target_provider in ("local_connector", "connector"):
            from core.services.connector_service import connector_manager

            uid = current_user_id.get() or "guest_user"
            if not connector_manager.is_connected(uid):
                raise LLMUnavailableError(
                    "Local connector companion is offline. Please launch the Agentix Local Connector on your device."
                )
            chosen_model = model or "default"
            coro = connector_manager.execute_local_inference(
                user_id=uid, prompt=prompt, model=chosen_model, timeout=req_timeout
            )
            return _run_coroutine_sync(coro)
        elif target_provider == "ollama":
            chosen_model = model or settings.OLLAMA_MODEL or "qwen2.5:3b"
            return _generate_ollama(prompt, chosen_model, req_timeout, messages=messages, images=images)
        elif target_provider == "lm_studio":
            chosen_model = model or settings.LM_STUDIO_MODEL or "default"
            return _generate_lm_studio(prompt, chosen_model, req_timeout, messages=messages, images=images)
        elif target_provider == "gemini":
            chosen_model = model or settings.GEMINI_MODEL
            return _generate_gemini(prompt, chosen_model, req_timeout, messages=messages, images=images)
        elif target_provider == "openai":
            chosen_model = model or settings.OPENAI_MODEL
            return _generate_openai(prompt, chosen_model, req_timeout, messages=messages, images=images)
        elif target_provider == "anthropic":
            chosen_model = model or settings.ANTHROPIC_MODEL
            return _generate_anthropic(prompt, chosen_model, req_timeout, messages=messages, images=images)
        elif target_provider == "openai_compatible":
            chosen_model = model or getattr(settings, "OPENAI_COMPATIBLE_MODEL", None) or "default"
            return _generate_openai_compatible(prompt, chosen_model, req_timeout, messages=messages, images=images)
        else:
            raise LLMUnavailableError(f"Unsupported AI provider '{target_provider}'.")
    except LLMUnavailableError as err:
        if (
            inference_mode == "auto"
            and settings.AI_ALLOW_CLOUD_FALLBACK
            and target_provider in ("ollama", "lm_studio", "local_connector", "connector")
        ):
            logger.info(f"Local inference failed ({err}), attempting permitted cloud fallback...")
            if settings.GEMINI_API_KEY:
                return _generate_gemini(prompt, settings.GEMINI_MODEL, req_timeout, messages=messages, images=images)
            elif settings.OPENAI_API_KEY:
                return _generate_openai(prompt, settings.OPENAI_MODEL, req_timeout, messages=messages, images=images)
            elif settings.ANTHROPIC_API_KEY:
                return _generate_anthropic(prompt, settings.ANTHROPIC_MODEL, req_timeout, messages=messages, images=images)
        raise err


def stream_generate(
    prompt: str,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    timeout: Optional[int] = None,
    messages: Optional[List[Dict[str, str]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
) -> Generator[Dict[str, Any], None, None]:
    """
    Yield streaming token deltas cleanly as dicts:
      {"type": "token", "delta": "..."}
      {"type": "done", "text": "...", "provider": "...", "model": "...", "latency_ms": ..., "approx_tokens": ...}
    Respects AI_INFERENCE_MODE == 'local' strictly.
    """
    req_timeout = timeout or settings.AI_REQUEST_TIMEOUT
    target_provider = (provider or settings.AI_PROVIDER).lower()
    _enforce_local_policy(target_provider)
    started = time.time()
    chosen_model = model or get_active_model_for_provider(target_provider) or "default"
    full_parts: List[str] = []

    if target_provider == "ollama":
        chosen_model = model or settings.OLLAMA_MODEL or "qwen2.5:3b"
        base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        _validate_local_endpoint(base_url)
        raw_msgs = _build_chat_messages(prompt, messages=messages, images=images)
        ollama_msgs = []
        for m in raw_msgs:
            entry: Dict[str, Any] = {"role": m["role"], "content": m["content"]}
            if m.get("images"):
                entry["images"] = [img["base64"] for img in m["images"] if img.get("base64")]
            ollama_msgs.append(entry)
        try:
            with _ollama_http().post(
                f"{base_url}/api/chat",
                json={"model": chosen_model, "messages": ollama_msgs, "stream": True, **_ollama_options(ollama_msgs, chosen_model)},
                stream=True,
                timeout=(5, req_timeout),
            ) as resp:
                resp.raise_for_status()
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if not raw_line:
                        continue
                    try:
                        chunk = json.loads(raw_line)
                    except json.JSONDecodeError as exc:
                        raise LLMUnavailableError(f"Ollama returned malformed stream data: {exc}")
                    if chunk.get("error"):
                        # In-band errors (model not found, out of memory, ...) used to be ignored
                        raise LLMUnavailableError(f"Ollama error: {chunk.get('error')}")
                    delta = chunk.get("message", {}).get("content") or ""
                    if delta:
                        full_parts.append(delta)
                        yield {"type": "token", "delta": delta, "provider": target_provider, "model": chosen_model}
                    if chunk.get("done"):
                        ollama_metrics = {
                            k: chunk.get(k)
                            for k in ("load_duration", "prompt_eval_count", "prompt_eval_duration", "eval_count", "eval_duration", "total_duration")
                            if chunk.get(k) is not None
                        }
                        if ollama_metrics:
                            logger.info("ollama_stream_metrics model=%s %s", chosen_model, ollama_metrics)
                        break
        except requests.RequestException as e:
            raise LLMUnavailableError(f"Ollama streaming error: {e}")

    elif target_provider in ("openai", "lm_studio", "openai_compatible"):
        if target_provider == "lm_studio":
            base_url = settings.LM_STUDIO_BASE_URL.rstrip("/")
            _validate_local_endpoint(base_url)
            api_key = None
        elif target_provider == "openai_compatible":
            base_url = (getattr(settings, "OPENAI_COMPATIBLE_BASE_URL", None) or "").rstrip("/")
            if not base_url:
                raise LLMUnavailableError("Custom OpenAI-Compatible base URL is not configured.")
            _validate_external_endpoint(base_url)
            api_key = getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None)
        else:
            base_url = settings.OPENAI_BASE_URL.rstrip("/")
            api_key = settings.OPENAI_API_KEY
            if not api_key:
                raise LLMUnavailableError("OpenAI API key is not configured.")

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload_stream: Dict[str, Any] = {
            "model": chosen_model,
            "messages": _openai_style_messages(prompt, messages=messages, images=images),
            "stream": True,
        }
        if _supports_temperature(chosen_model):
            payload_stream["temperature"] = 0.3
        try:
            req_kw_stream: Dict[str, Any] = {
                "headers": headers,
                "json": payload_stream,
                "stream": True,
                "timeout": (8, req_timeout),
            }
            ctx_mgr = (
                requests.post(f"{base_url}/chat/completions", proxies=NO_PROXY_OVERRIDES, **req_kw_stream)
                if target_provider == "lm_studio"
                else call_with_cloud_resilience(requests.post, f"{base_url}/chat/completions", **req_kw_stream)
            )
            with ctx_mgr as resp:
                if not resp.ok:
                    raise LLMUnavailableError(_extract_api_error(resp) or f"HTTP {resp.status_code}")
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    chunk = json.loads(data_str)
                    choices = chunk.get("choices") or []
                    if choices:
                        delta = choices[0].get("delta", {}).get("content") or ""
                        if delta:
                            full_parts.append(delta)
                            yield {"type": "token", "delta": delta, "provider": target_provider, "model": chosen_model}
        except LLMUnavailableError:
            raise
        except Exception as e:
            raise LLMUnavailableError(f"{target_provider} streaming error: {_sanitize_error_text(str(e))}")

    elif target_provider == "anthropic":
        api_key = settings.ANTHROPIC_API_KEY
        if not api_key:
            raise LLMUnavailableError("Anthropic API key is not configured.")
        try:
            with call_with_cloud_resilience(
                requests.post,
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json=_anthropic_payload(prompt, model=chosen_model, messages=messages, images=images, stream=True),
                stream=True,
                timeout=(8, req_timeout),
            ) as resp:
                if not resp.ok:
                    raise LLMUnavailableError(_extract_api_error(resp) or f"HTTP {resp.status_code}")
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    chunk = json.loads(data_str)
                    if chunk.get("type") == "content_block_delta":
                        delta = chunk.get("delta", {}).get("text") or ""
                        if delta:
                            full_parts.append(delta)
                            yield {"type": "token", "delta": delta, "provider": target_provider, "model": chosen_model}
        except LLMUnavailableError:
            raise
        except Exception as e:
            raise LLMUnavailableError(f"Anthropic streaming error: {_sanitize_error_text(str(e))}")

    elif target_provider == "gemini":
        api_key = settings.GEMINI_API_KEY
        if not api_key:
            raise LLMUnavailableError("Google Gemini API key is not configured.")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{chosen_model}:streamGenerateContent?alt=sse"
        try:
            with call_with_cloud_resilience(
                requests.post,
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=_gemini_payload(prompt, messages=messages, images=images),
                stream=True,
                timeout=(8, req_timeout),
            ) as resp:
                if not resp.ok:
                    raise LLMUnavailableError(_extract_api_error(resp) or f"HTTP {resp.status_code}")
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    chunk = json.loads(line[5:].strip())
                    for cand in chunk.get("candidates") or []:
                        for part in cand.get("content", {}).get("parts") or []:
                            delta = part.get("text") or ""
                            if delta and not part.get("thought"):
                                full_parts.append(delta)
                                yield {"type": "token", "delta": delta, "provider": target_provider, "model": chosen_model}
        except LLMUnavailableError:
            raise
        except Exception as e:
            raise LLMUnavailableError(f"Gemini streaming error: {_sanitize_error_text(str(e))}")
    else:
        # Connector or synchronous fallback wrapped into clean chunk emission
        text = generate(
            prompt=prompt,
            model=chosen_model,
            provider=target_provider,
            timeout=req_timeout,
            messages=messages,
            images=images,
        )
        full_parts.append(text)
        yield {"type": "token", "delta": text, "provider": target_provider, "model": chosen_model}

    full_text = "".join(full_parts).strip()
    elapsed_ms = round((time.time() - started) * 1000, 1)
    yield {
        "type": "done",
        "text": full_text,
        "provider": target_provider,
        "model": chosen_model,
        "latency_ms": elapsed_ms,
        "approx_tokens": max(1, len(full_text.split())) if full_text else 0,
    }


def pull_ollama_model_stream(
    model_name: str,
    cancel_event: Optional[threading.Event] = None,
) -> Generator[Dict[str, Any], None, None]:
    """Stream Ollama model pull progress via POST /api/pull with disk check & cancellation."""
    clean_name = (model_name or "").strip()
    if not clean_name or any(ch in clean_name for ch in (" ", ";", "&", "|", "..")):
        raise LLMUnavailableError("Invalid Ollama model name.")

    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    _validate_local_endpoint(base_url)

    from core.hardware.detector import HardwareDetector

    disk = HardwareDetector.get_disk_info()
    if disk.get("free_gb", 0) < 1.5:
        raise LLMUnavailableError(f"Insufficient disk space ({disk.get('free_gb')} GB free). At least 1.5 GB required to pull a model.")

    try:
        with requests.post(
            f"{base_url}/api/pull",
            json={"name": clean_name, "stream": True},
            stream=True,
            proxies=NO_PROXY_OVERRIDES,
            timeout=(8, 600),
        ) as resp:
            if not resp.ok:
                raise LLMUnavailableError(_extract_api_error(resp) or f"Ollama pull failed (HTTP {resp.status_code})")
            for raw_line in resp.iter_lines(decode_unicode=True):
                if cancel_event and cancel_event.is_set():
                    yield {"status": "cancelled", "model": clean_name, "done": True}
                    return
                if not raw_line:
                    continue
                payload = json.loads(raw_line)
                if payload.get("error"):
                    raise LLMUnavailableError(str(payload["error"]))
                total = payload.get("total") or 0
                completed = payload.get("completed") or 0
                pct = round((completed / total) * 100, 1) if total > 0 else None
                yield {
                    "model": clean_name,
                    "status": payload.get("status", "pulling"),
                    "digest": payload.get("digest"),
                    "total": total,
                    "completed": completed,
                    "percent": pct,
                    "done": payload.get("status") == "success",
                }
    except LLMUnavailableError:
        raise
    except Exception as e:
        raise LLMUnavailableError(f"Ollama pull error: {e}")


def delete_ollama_model(model_name: str) -> Dict[str, Any]:
    clean_name = (model_name or "").strip()
    if not clean_name:
        raise ValueError("Model name is required.")
    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    _validate_local_endpoint(base_url)
    resp = requests.delete(f"{base_url}/api/delete", json={"name": clean_name}, proxies=NO_PROXY_OVERRIDES, timeout=15)
    if not resp.ok:
        raise LLMUnavailableError(_extract_api_error(resp) or f"Failed to delete Ollama model (HTTP {resp.status_code})")
    return {"deleted": True, "model": clean_name}


def test_provider_connection(
    provider: str,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Test connectivity and model availability for a local or cloud inference provider."""
    start = time.time()
    prov = provider.lower()
    try:
        if prov in ("local_connector", "connector"):
            from core.services.connector_service import connector_manager

            uid = current_user_id.get() or "guest_user"
            status = connector_manager.get_status(uid)
            latency_ms = round((time.time() - start) * 1000)
            if status.get("connected"):
                return {
                    "status": "connected",
                    "latency_ms": latency_ms,
                    "models": status.get("models", []),
                    "provider": "local_connector",
                    "message": "Local connector online via secure WebSocket bridge.",
                }
            return {
                "status": "disconnected",
                "error": "Local connector companion is not paired or offline.",
                "provider": "local_connector",
            }
        elif prov == "ollama":
            url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
            _validate_local_endpoint(url)
            resp = requests.get(f"{url}/api/tags", proxies=NO_PROXY_OVERRIDES, timeout=1.5)
            latency_ms = round((time.time() - start) * 1000)
            if resp.status_code == 200:
                models = [m.get("name") for m in resp.json().get("models", [])]
                return {"status": "connected", "latency_ms": latency_ms, "models": models, "provider": "ollama"}
            return {"status": "disconnected", "error": f"Ollama HTTP {resp.status_code}", "provider": "ollama"}
        elif prov == "lm_studio":
            url = (base_url or settings.LM_STUDIO_BASE_URL).rstrip("/")
            _validate_local_endpoint(url)
            endpoints = [f"{url}/models"] if url.endswith("/v1") else [f"{url}/v1/models", f"{url}/models"]
            resp = None
            for ep in endpoints:
                try:
                    r = requests.get(ep, proxies=NO_PROXY_OVERRIDES, timeout=1.5)
                    if r.status_code == 200:
                        resp = r
                        break
                except Exception:
                    continue
            latency_ms = round((time.time() - start) * 1000)
            if resp and resp.status_code == 200:
                models = [m.get("id") for m in resp.json().get("data", [])]
                return {"status": "connected", "latency_ms": latency_ms, "models": models, "provider": "lm_studio"}
            return {"status": "disconnected", "error": "LM Studio not reachable on local port 1234", "provider": "lm_studio"}
        elif prov in ("gemini", "openai", "anthropic", "openai_compatible"):
            attr_lookup = {
                "gemini": settings.GEMINI_API_KEY,
                "openai": settings.OPENAI_API_KEY,
                "anthropic": settings.ANTHROPIC_API_KEY,
                "openai_compatible": getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None),
            }
            key = api_key if (api_key and "..." not in api_key) else attr_lookup.get(prov)
            if not key:
                return {"status": "unconfigured", "error": f"Missing {prov.upper()} API key", "provider": prov}
            if prov == "openai_compatible" and base_url:
                _validate_external_endpoint(base_url)

            from core.hardware.models import ModelRegistry

            discovered = ModelRegistry.discover_cloud_models(
                prov, api_key=key, force_refresh=True, base_url=base_url
            )
            latency_ms = round((time.time() - start) * 1000)
            if discovered.get("auth_error"):
                return {
                    "status": "invalid_key",
                    "error": discovered.get("error") or "Invalid API key (401/403).",
                    "latency_ms": latency_ms,
                    "models": [],
                    "provider": prov,
                }
            if discovered.get("live"):
                return {
                    "status": "connected",
                    "latency_ms": latency_ms,
                    "models": discovered.get("models", []),
                    "provider": prov,
                }
            return {
                "status": "configured",
                "error": discovered.get("error"),
                "latency_ms": latency_ms,
                "models": discovered.get("models", []),
                "provider": prov,
            }
    except Exception as e:
        return {"status": "disconnected", "error": _sanitize_error_text(str(e)), "provider": prov}

    return {"status": "unreachable", "provider": prov}
