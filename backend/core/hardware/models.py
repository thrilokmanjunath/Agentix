from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import time
import logging
import requests
from typing import Dict, List, Any, Optional, Tuple
from core.config import settings
from core.services.http_utils import NO_PROXY_OVERRIDES, call_with_cloud_resilience, sanitize_tls_and_proxy_env

logger = logging.getLogger("agentix_v2")

CLOUD_DEFAULT_CATALOG: Dict[str, List[str]] = {
    "gemini": [
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-flash-latest",
        "gemini-3-flash-preview",
        "gemini-3.1-pro-preview",
    ],
    "openai": [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "o3-mini",
        "o4-mini",
    ],
    "anthropic": [
        "claude-sonnet-4-20250514",
        "claude-3-7-sonnet-20250219",
        "claude-3-5-sonnet-20241022",
        "claude-3-5-haiku-20241022",
    ],
    "openai_compatible": [],
}

_GEMINI_PREFERRED_ORDER = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemini-3.1-pro-preview",
    "gemini-pro-latest",
]

CLOUD_PROVIDER_META: Dict[str, Dict[str, str]] = {
    "gemini": {"name": "Google Gemini", "default_model_attr": "GEMINI_MODEL", "key_attr": "GEMINI_API_KEY"},
    "openai": {"name": "OpenAI Platform", "default_model_attr": "OPENAI_MODEL", "key_attr": "OPENAI_API_KEY"},
    "anthropic": {"name": "Anthropic Claude", "default_model_attr": "ANTHROPIC_MODEL", "key_attr": "ANTHROPIC_API_KEY"},
    "openai_compatible": {
        "name": "Custom OpenAI-Compatible",
        "default_model_attr": "OPENAI_COMPATIBLE_MODEL",
        "key_attr": "OPENAI_COMPATIBLE_API_KEY",
    },
}

_VISION_NAME_HINTS = (
    "vision",
    "-vl",
    "vl-",
    "llava",
    "bakllava",
    "moondream",
    "minicpm-v",
    "qwen2.5vl",
    "qwen2-vl",
    "qwen3-vl",
    "pixtral",
    "internvl",
    "gemma3",
    "llama3.2-vision",
    "llama-3.2-vision",
)

# Short-lived in-memory caches so polling does not spam local or cloud endpoints
_CLOUD_MODEL_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_OLLAMA_SHOW_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CACHE_TTL_SEC = 60.0
_FAIL_CACHE_TTL_SEC = 15.0
_SHOW_CACHE_TTL_SEC = 30.0
# Installed-model list cache: chat routing used to hit /api/tags + /api/ps +
# one /api/show per model on EVERY chat request.
_OLLAMA_LIST_CACHE: Dict[Tuple[str, bool], Tuple[float, List[Dict[str, Any]]]] = {}
_OLLAMA_LIST_TTL_SEC = 10.0
_OLLAMA_EMPTY_TTL_SEC = 2.0  # re-probe quickly so a just-started daemon is noticed


def _mask_key(secret: Optional[str]) -> str:
    if not secret:
        return ""
    s = secret.strip()
    if len(s) < 10:
        return "***"
    return f"{s[:6]}...{s[-4:]}"


def _infer_vision_hint(model_name: str) -> bool:
    low = (model_name or "").lower()
    return any(tok in low for tok in _VISION_NAME_HINTS)


class ModelRegistry:
    @classmethod
    def clear_cloud_cache(cls, provider: Optional[str] = None) -> None:
        """Clear cached cloud model discovery results (optionally scoped to one provider)."""
        if provider is None:
            _CLOUD_MODEL_CACHE.clear()
            return
        prov = "openai_compatible" if provider.strip().lower() in ("custom_openai", "custom-openai") else provider.strip().lower()
        for k in [key for key in list(_CLOUD_MODEL_CACHE.keys()) if key[0] == prov]:
            _CLOUD_MODEL_CACHE.pop(k, None)

    @classmethod
    def inspect_ollama_model(cls, model_name: str, base_url: Optional[str] = None) -> Dict[str, Any]:
        """Inspect Ollama model capabilities (vision vs text-only, context window) via POST /api/show."""
        url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
        cache_key = f"{url}::{model_name}"
        now = time.time()
        if cache_key in _OLLAMA_SHOW_CACHE:
            ts, cached = _OLLAMA_SHOW_CACHE[cache_key]
            if (now - ts) < _SHOW_CACHE_TTL_SEC:
                return cached

        info: Dict[str, Any] = {
            "name": model_name,
            "supports_vision": _infer_vision_hint(model_name),
            "capabilities": [],
            "family": "unknown",
            "parameter_size": "Unknown",
            "quantization": "Unknown",
            "context_length": None,
            "live_inspected": False,
        }
        try:
            resp = requests.post(
                f"{url}/api/show",
                json={"model": model_name},
                proxies=NO_PROXY_OVERRIDES,
                timeout=0.5,
            )
            if resp.status_code == 200:
                payload = resp.json() if resp.content else {}
                details = payload.get("details") or {}
                caps = payload.get("capabilities") or []
                model_info = payload.get("model_info") or {}

                # Check explicit Ollama >= 0.6 capabilities list first, then projector/mmproj metadata
                has_vision_cap = any(str(c).lower() == "vision" for c in caps)
                has_projector = any(
                    "vision" in str(k).lower() or "mmproj" in str(k).lower() or "projector" in str(k).lower()
                    for k in model_info.keys()
                )
                supports_vision = bool(has_vision_cap or has_projector or ("vision" in " ".join(details.get("families") or []).lower()))

                context_length = None
                for k, v in model_info.items():
                    if str(k).endswith("context_length") and isinstance(v, (int, float)):
                        context_length = int(v)
                        break

                info.update({
                    "supports_vision": supports_vision,
                    "capabilities": list(caps),
                    "family": details.get("family") or info["family"],
                    "parameter_size": details.get("parameter_size") or info["parameter_size"],
                    "quantization": details.get("quantization_level") or info["quantization"],
                    "context_length": context_length,
                    "live_inspected": True,
                })
        except Exception as e:
            logger.debug(f"Ollama /api/show skipped for {model_name}: {e}")

        _OLLAMA_SHOW_CACHE[cache_key] = (now, info)
        return info

    @staticmethod
    def get_running_ollama_models(base_url: Optional[str] = None) -> List[Dict[str, Any]]:
        """Query currently loaded Ollama models in VRAM/RAM via GET /api/ps."""
        url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
        running: List[Dict[str, Any]] = []
        try:
            resp = requests.get(f"{url}/api/ps", proxies=NO_PROXY_OVERRIDES, timeout=0.4)
            if resp.status_code == 200:
                for item in resp.json().get("models", []):
                    vram_bytes = int(item.get("size_vram") or 0)
                    running.append({
                        "name": item.get("name"),
                        "model": item.get("model"),
                        "size_vram_mb": round(vram_bytes / (1024 * 1024), 1),
                        "expires_at": item.get("expires_at"),
                    })
        except Exception:
            pass
        return running

    @staticmethod
    def clear_ollama_list_cache() -> None:
        _OLLAMA_LIST_CACHE.clear()

    @staticmethod
    def get_ollama_models(include_details: bool = True) -> List[Dict[str, Any]]:
        """Installed Ollama models (short TTL cache; see _OLLAMA_LIST_TTL_SEC)."""
        key = (settings.OLLAMA_BASE_URL.rstrip('/'), bool(include_details))
        hit = _OLLAMA_LIST_CACHE.get(key)
        now = time.monotonic()
        if hit is not None:
            ttl = _OLLAMA_LIST_TTL_SEC if hit[1] else _OLLAMA_EMPTY_TTL_SEC
            if now - hit[0] < ttl:
                return [dict(m) for m in hit[1]]
        models = ModelRegistry._fetch_ollama_models(include_details)
        _OLLAMA_LIST_CACHE[key] = (time.monotonic(), [dict(m) for m in models])
        return models

    @staticmethod
    def _fetch_ollama_models(include_details: bool = True) -> List[Dict[str, Any]]:
        """Query live local Ollama daemon for installed models using fast proxy-free loopback REST."""
        models: List[Dict[str, Any]] = []
        base_url = settings.OLLAMA_BASE_URL.rstrip('/')

        try:
            resp = requests.get(f"{base_url}/api/tags", proxies=NO_PROXY_OVERRIDES, timeout=0.4)
            if resp.status_code == 200:
                raw_items = resp.json().get("models", [])
                running_names: set = set()
                inspected_map: Dict[str, Dict[str, Any]] = {}
                if include_details and raw_items:
                    item_names = [it.get("name") for it in raw_items if it.get("name")]
                    with ThreadPoolExecutor(max_workers=min(5, len(item_names) + 1)) as pool:
                        ps_fut = pool.submit(ModelRegistry.get_running_ollama_models, base_url)
                        show_futs = {
                            name: pool.submit(ModelRegistry.inspect_ollama_model, name, base_url)
                            for name in item_names
                        }
                        try:
                            running_names = {m.get("name") for m in ps_fut.result(timeout=0.8) if m.get("name")}
                        except Exception:
                            running_names = set()
                        for name, fut in show_futs.items():
                            try:
                                inspected_map[name] = fut.result(timeout=0.8)
                            except Exception:
                                inspected_map[name] = {}

                for item in raw_items:
                    name = item.get("name")
                    size_bytes = item.get("size", 0)
                    size_mb = round(size_bytes / (1024 * 1024), 1)
                    size_str = f"{round(size_mb / 1024, 2)} GB" if size_mb >= 1024 else f"{size_mb} MB"
                    details = item.get("details", {})
                    inspected = inspected_map.get(name, {}) if name else {}
                    models.append({
                        "name": name,
                        "id": item.get("digest", "")[:12],
                        "size": size_str,
                        "size_bytes": size_bytes,
                        "parameter_size": details.get("parameter_size") or inspected.get("parameter_size", "Unknown"),
                        "quantization": details.get("quantization_level") or inspected.get("quantization", "Unknown"),
                        "family": details.get("family") or inspected.get("family", "Unknown"),
                        "modified": item.get("modified_at", "Unknown"),
                        "provider": "ollama",
                        "is_local": True,
                        "daemon_running": True,
                        "supports_vision": bool(inspected.get("supports_vision", _infer_vision_hint(name or ""))),
                        "loaded_in_vram": name in running_names,
                        "capabilities": inspected.get("capabilities", []),
                    })
                return models
        except (requests.ConnectionError, requests.Timeout):
            return []
        except Exception as e:
            logger.debug(f"Ollama REST API query failed: {e}")

        try:
            result = subprocess.run(["ollama", "list"], capture_output=True, text=True, check=True, timeout=0.6)
            lines = result.stdout.strip().split('\n')[1:]
            for line in lines:
                if line.strip():
                    parts = line.split()
                    if len(parts) >= 3:
                        models.append({
                            "name": parts[0],
                            "id": parts[1],
                            "size": parts[2],
                            "modified": " ".join(parts[3:]) if len(parts) > 3 else "Unknown",
                            "provider": "ollama",
                            "is_local": True,
                            "daemon_running": True,
                            "supports_vision": _infer_vision_hint(parts[0]),
                            "loaded_in_vram": False,
                        })
        except Exception:
            pass

        return models

    @staticmethod
    def get_installed_ollama_manifests() -> List[Dict[str, Any]]:
        """Scan ~/.ollama/models manifests (v1 and v2 symlinks) so local models appear even when daemon is stopped."""
        ollama_home = os.environ.get("OLLAMA_MODELS") or os.path.expanduser("~/.ollama/models")
        manifest_roots = [
            os.path.join(ollama_home, "manifests-v2", "ollama.com", "library"),
            os.path.join(ollama_home, "manifests", "registry.ollama.ai", "library"),
        ]
        found: Dict[str, Dict[str, Any]] = {}

        for root in manifest_roots:
            if not os.path.isdir(root):
                continue
            try:
                for model_dir in sorted(os.listdir(root)):
                    model_path = os.path.join(root, model_dir)
                    if not os.path.isdir(model_path):
                        continue
                    for tag in sorted(os.listdir(model_path)):
                        tag_path = os.path.join(model_path, tag)
                        if not (os.path.isfile(tag_path) or os.path.islink(tag_path)):
                            continue
                        full_name = f"{model_dir}:{tag}"
                        if full_name in found:
                            continue
                        size_bytes = 0
                        try:
                            real_path = os.path.realpath(tag_path)
                            if os.path.isfile(real_path):
                                with open(real_path, "r", encoding="utf-8", errors="ignore") as f:
                                    manifest_json = json.loads(f.read(65536))
                                layers = manifest_json.get("layers", [])
                                size_bytes = sum(int(l.get("size", 0)) for l in layers if isinstance(l, dict))
                                if size_bytes == 0 and manifest_json.get("config"):
                                    size_bytes = int(manifest_json["config"].get("size", 0))
                        except Exception:
                            try:
                                size_bytes = os.path.getsize(os.path.realpath(tag_path))
                            except Exception:
                                size_bytes = 0

                        size_mb = round(size_bytes / (1024 * 1024), 1) if size_bytes else 0
                        size_str = (
                            f"{round(size_mb / 1024, 2)} GB"
                            if size_mb >= 1024
                            else (f"{size_mb} MB" if size_mb > 0 else "Installed")
                        )
                        found[full_name] = {
                            "name": full_name,
                            "id": tag,
                            "size": size_str,
                            "size_bytes": size_bytes,
                            "provider": "ollama",
                            "is_local": True,
                            "daemon_running": False,
                            "supports_vision": _infer_vision_hint(full_name),
                        }
            except Exception as e:
                logger.debug(f"Manifest scan failed for {root}: {e}")

        return list(found.values())

    @staticmethod
    def get_lm_studio_models() -> List[Dict[str, Any]]:
        """Query local LM Studio instance for loaded/available models via OpenAI-compatible endpoint."""
        models: List[Dict[str, Any]] = []
        base_url = settings.LM_STUDIO_BASE_URL.rstrip('/')
        try:
            resp = requests.get(f"{base_url}/models", proxies=NO_PROXY_OVERRIDES, timeout=0.35)
            if resp.status_code == 200:
                data = resp.json()
                for item in data.get("data", []):
                    name = item.get("id")
                    models.append({
                        "name": name,
                        "id": name,
                        "size": "Local Loaded",
                        "provider": "lm_studio",
                        "is_local": True,
                        "daemon_running": True,
                        "supports_vision": _infer_vision_hint(name or ""),
                    })
        except Exception:
            pass
        return models

    @classmethod
    def discover_cloud_models(
        cls,
        provider: str,
        api_key: Optional[str] = None,
        force_refresh: bool = False,
        base_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Discover available chat/reasoning models for a cloud API provider.
        Propagates explicit authentication errors (HTTP 401/403) honestly.
        """
        prov = provider.lower()
        if prov in ("custom_openai", "custom-openai"):
            prov = "openai_compatible"
        if prov not in CLOUD_PROVIDER_META:
            return {"provider": prov, "models": [], "live": False, "configured": False, "valid": False}

        meta = CLOUD_PROVIDER_META[prov]
        configured_key = getattr(settings, meta["key_attr"], None)
        key_to_use = api_key if (api_key and "..." not in api_key) else configured_key
        fallback_models = list(CLOUD_DEFAULT_CATALOG[prov])

        if not key_to_use:
            return {
                "provider": prov,
                "models": fallback_models,
                "live": False,
                "configured": False,
                "valid": False,
                "auth_error": False,
            }

        key_hash = hashlib.sha256(key_to_use.encode("utf-8")).hexdigest()[:12]
        cache_key = (prov, key_hash)
        now = time.time()
        if not force_refresh and cache_key in _CLOUD_MODEL_CACHE:
            cached_at, cached_val = _CLOUD_MODEL_CACHE[cache_key]
            ttl = _CACHE_TTL_SEC if cached_val.get("live") else _FAIL_CACHE_TTL_SEC
            if (now - cached_at) < ttl:
                return cached_val

        live_models: List[str] = []
        live_ok = False
        auth_error = False
        error_msg: Optional[str] = None

        sanitize_tls_and_proxy_env()
        try:
            if prov == "gemini":
                resp = call_with_cloud_resilience(
                    requests.get,
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": key_to_use},
                    timeout=3.0,
                )
                if resp.status_code == 200:
                    raw = resp.json().get("models", [])
                    discovered_set: List[str] = []
                    for item in raw:
                        methods = item.get("supportedGenerationMethods", [])
                        if "generateContent" not in methods:
                            continue
                        name = str(item.get("name", "")).replace("models/", "")
                        lower = name.lower()
                        if any(
                            skip in lower
                            for skip in (
                                "-tts",
                                "embedding",
                                "imagen",
                                "veo",
                                "aqa",
                                "robotics",
                                "computer-use",
                                "-image",
                                "lyria",
                                "transcribe",
                                "nano-banana",
                                "deep-research",
                            )
                        ):
                            continue
                        if name and name not in discovered_set:
                            discovered_set.append(name)

                    prioritized = [m for m in _GEMINI_PREFERRED_ORDER if m in discovered_set]
                    remaining = [m for m in discovered_set if m not in prioritized]
                    live_models = prioritized + remaining
                    live_ok = len(live_models) > 0
                elif resp.status_code in (400, 401, 403):
                    auth_error = True
                    error_msg = f"Authentication rejected by Google Gemini (HTTP {resp.status_code})."
                else:
                    error_msg = f"Gemini HTTP {resp.status_code}"
            elif prov in ("openai", "openai_compatible"):
                resolved_base = (
                    (base_url or getattr(settings, "OPENAI_COMPATIBLE_BASE_URL", None) or settings.OPENAI_BASE_URL)
                    if prov == "openai_compatible"
                    else settings.OPENAI_BASE_URL
                )
                if not resolved_base:
                    return {
                        "provider": prov,
                        "models": [],
                        "live": False,
                        "configured": False,
                        "valid": False,
                        "auth_error": False,
                        "error": "Base URL is required for custom OpenAI-compatible provider.",
                    }
                resolved_base = resolved_base.rstrip("/")
                resp = call_with_cloud_resilience(
                    requests.get,
                    f"{resolved_base}/models",
                    headers={"Authorization": f"Bearer {key_to_use}"},
                    timeout=3.0,
                )
                if resp.status_code == 200:
                    raw = resp.json().get("data", [])
                    if prov == "openai":
                        prefixes = ("gpt-4", "gpt-5", "o1", "o3", "o4", "chatgpt-")
                        filtered = [
                            str(item.get("id", ""))
                            for item in raw
                            if str(item.get("id", "")).startswith(prefixes)
                            and not any(skip in str(item.get("id", "")).lower() for skip in ("realtime", "audio", "transcribe", "tts", "image", "search"))
                        ]
                        live_models = sorted(set(filtered), reverse=True)
                    else:
                        live_models = [str(item.get("id", "")) for item in raw if item.get("id")]
                    live_ok = len(live_models) > 0
                elif resp.status_code in (401, 403):
                    auth_error = True
                    error_msg = f"Authentication rejected by {prov} (HTTP {resp.status_code})."
                else:
                    error_msg = f"{prov} HTTP {resp.status_code}"
            elif prov == "anthropic":
                resp = call_with_cloud_resilience(
                    requests.get,
                    "https://api.anthropic.com/v1/models",
                    headers={"x-api-key": key_to_use, "anthropic-version": "2023-06-01"},
                    timeout=3.0,
                )
                if resp.status_code == 200:
                    raw = resp.json().get("data", [])
                    live_models = [str(item.get("id", "")) for item in raw if item.get("id")]
                    live_ok = len(live_models) > 0
                elif resp.status_code in (401, 403):
                    auth_error = True
                    error_msg = f"Authentication rejected by Anthropic (HTTP {resp.status_code})."
                else:
                    error_msg = f"Anthropic HTTP {resp.status_code}"
        except Exception as e:
            error_msg = f"Connection check skipped/failed for {prov}: {e}"
            logger.debug(error_msg)

        models = live_models if live_ok else fallback_models
        if prov == "openai_compatible" and not models and getattr(settings, "OPENAI_COMPATIBLE_MODEL", None):
            models = [settings.OPENAI_COMPATIBLE_MODEL]  # type: ignore[list-item]

        result = {
            "provider": prov,
            "models": models,
            "live": live_ok,
            "configured": True,
            "valid": live_ok and not auth_error,
            "auth_error": auth_error,
            "error": error_msg,
        }
        if not auth_error:
            _CLOUD_MODEL_CACHE[cache_key] = (now, result)
        return result

    @classmethod
    def get_memory_recommendation(cls) -> Dict[str, Any]:
        """Provides memory-aware local model size recommendations based on host hardware."""
        import psutil
        try:
            vm = psutil.virtual_memory()
            available_gb = round(vm.available / (1024**3), 2)
            total_gb = round(vm.total / (1024**3), 2)
        except Exception:
            available_gb = 4.0
            total_gb = 8.0

        if available_gb < 6.0:
            recommended_param = "<= 3B parameters (e.g. Qwen2.5-3B, Phi-3 Mini)"
            max_recommended_size_gb = 3.0
            warning = "Memory is constrained. Run quantized 3B models to avoid swapping."
        elif available_gb < 14.0:
            recommended_param = "3B - 8B parameters (e.g. Qwen2.5-7B, Llama 3.1 8B Q4_K_M)"
            max_recommended_size_gb = 7.0
            warning = None
        else:
            recommended_param = "Up to 14B - 32B parameters (e.g. Qwen2.5-14B, Command-R)"
            max_recommended_size_gb = 18.0
            warning = None

        return {
            "total_ram_gb": total_gb,
            "available_ram_gb": available_gb,
            "recommended_parameters": recommended_param,
            "max_model_size_gb": max_recommended_size_gb,
            "advisory": warning,
        }

    @classmethod
    def get_registry(cls) -> Dict[str, Any]:
        """Returns full model registry including local runtimes, disk manifests, and API-key-backed cloud models."""
        configured_cloud = [
            prov_id
            for prov_id, meta in CLOUD_PROVIDER_META.items()
            if getattr(settings, meta["key_attr"], None)
        ]
        discovered_by_prov: Dict[str, Dict[str, Any]] = {}
        # Local-only privacy mode: never contact cloud providers (not even
        # key-authenticated model listing). Show the static catalog instead.
        local_only = (getattr(settings, "AI_INFERENCE_MODE", "local") or "local").lower() == "local"
        live_cloud = [] if local_only else configured_cloud
        for prov_id in configured_cloud:
            if prov_id not in live_cloud:
                discovered_by_prov[prov_id] = {
                    "provider": prov_id,
                    "models": list(CLOUD_DEFAULT_CATALOG[prov_id]),
                    "live": False,
                    "configured": True,
                    "valid": None,
                    "auth_error": False,
                    "error": None,
                    "skipped_reason": "local-only inference mode",
                }

        with ThreadPoolExecutor(max_workers=max(3, 3 + len(live_cloud))) as pool:
            ollama_fut = pool.submit(cls.get_ollama_models)
            lm_fut = pool.submit(cls.get_lm_studio_models)
            manifest_fut = pool.submit(cls.get_installed_ollama_manifests)
            cloud_futs = {prov_id: pool.submit(cls.discover_cloud_models, prov_id) for prov_id in live_cloud}

            ollama_models = ollama_fut.result()
            lm_studio_models = lm_fut.result()
            installed_manifests = manifest_fut.result()
            for prov_id, fut in cloud_futs.items():
                try:
                    discovered_by_prov[prov_id] = fut.result()
                except Exception as exc:
                    discovered_by_prov[prov_id] = {
                        "provider": prov_id,
                        "models": list(CLOUD_DEFAULT_CATALOG[prov_id]),
                        "live": False,
                        "configured": True,
                        "valid": False,
                        "auth_error": False,
                        "error": str(exc),
                    }

        local_models = ollama_models + lm_studio_models

        cloud_providers: List[Dict[str, Any]] = []
        unified_models: List[Dict[str, Any]] = []

        live_names = {m.get("name") for m in local_models if m.get("name")}
        for lm in local_models:
            unified_models.append({
                "name": lm["name"],
                "provider": lm.get("provider", "ollama"),
                "provider_name": "Ollama (Local)" if lm.get("provider") == "ollama" else "LM Studio (Local)",
                "is_local": True,
                "available": True,
                "daemon_running": True,
                "supports_vision": bool(lm.get("supports_vision", False)),
                "loaded_in_vram": bool(lm.get("loaded_in_vram", False)),
                "size": lm.get("size"),
            })

        for dm in installed_manifests:
            if dm["name"] not in live_names:
                unified_models.append({
                    "name": dm["name"],
                    "provider": "ollama",
                    "provider_name": "Ollama (Offline — Start Ollama)",
                    "is_local": True,
                    "available": False,
                    "daemon_running": False,
                    "supports_vision": bool(dm.get("supports_vision", False)),
                    "size": dm.get("size"),
                })

        for prov_id, meta in CLOUD_PROVIDER_META.items():
            raw_key = getattr(settings, meta["key_attr"], None)
            default_fallback = CLOUD_DEFAULT_CATALOG[prov_id][0] if CLOUD_DEFAULT_CATALOG[prov_id] else None
            default_model = getattr(settings, meta["default_model_attr"], None) or default_fallback
            if not raw_key:
                continue
            discovered = discovered_by_prov.get(prov_id) or cls.discover_cloud_models(prov_id)
            models_list = discovered.get("models", list(CLOUD_DEFAULT_CATALOG[prov_id]))
            if default_model and default_model not in models_list and raw_key:
                models_list = [default_model] + models_list

            cloud_providers.append({
                "provider": prov_id,
                "name": meta["name"],
                "default_model": default_model,
                "selected_model": default_model,
                "is_configured": True,
                "key_masked": _mask_key(raw_key),
                "live_discovered": discovered.get("live", False),
                "auth_error": discovered.get("auth_error", False),
                "error": discovered.get("error"),
                "available_models": models_list,
            })
            for model_id in models_list:
                unified_models.append({
                    "name": model_id,
                    "provider": prov_id,
                    "provider_name": meta["name"],
                    "is_local": False,
                    "available": True,
                    "supports_vision": prov_id in ("gemini", "openai", "anthropic"),
                })

        active_provider = settings.AI_PROVIDER.lower()
        active_model: Optional[str] = None
        if active_provider == "ollama":
            active_model = settings.OLLAMA_MODEL or (ollama_models[0]["name"] if ollama_models else None)
        elif active_provider == "lm_studio":
            active_model = settings.LM_STUDIO_MODEL or (lm_studio_models[0]["name"] if lm_studio_models else None)
        elif active_provider == "gemini":
            active_model = settings.GEMINI_MODEL
        elif active_provider == "openai":
            active_model = settings.OPENAI_MODEL
        elif active_provider == "anthropic":
            active_model = settings.ANTHROPIC_MODEL
        elif active_provider == "openai_compatible":
            active_model = getattr(settings, "OPENAI_COMPATIBLE_MODEL", None)

        return {
            "active_provider": active_provider,
            "active_model": active_model,
            "inference_mode": settings.AI_INFERENCE_MODE,
            "allow_cloud_fallback": settings.AI_ALLOW_CLOUD_FALLBACK,
            "has_local_llm": len(local_models) > 0,
            "ollama_daemon_online": len(ollama_models) > 0,
            "local_models": local_models,
            "local_ollama_models": ollama_models,
            "installed_local_models": installed_manifests,
            "local_lm_studio_models": lm_studio_models,
            "cloud_providers": cloud_providers,
            "available_models": unified_models,
            "gemini_available": bool(settings.GEMINI_API_KEY),
            "openai_available": bool(settings.OPENAI_API_KEY),
            "anthropic_available": bool(settings.ANTHROPIC_API_KEY),
            "openai_compatible_available": bool(getattr(settings, "OPENAI_COMPATIBLE_API_KEY", None)),
            "memory_guidance": cls.get_memory_recommendation(),
        }
