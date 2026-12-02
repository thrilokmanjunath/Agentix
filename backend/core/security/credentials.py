"""OS-native secure credential management for Agentix API keys and secrets.

Primary storage uses `keyring`:
- macOS: Security.framework Keychain (`keyring.backends.macOS.Keyring`)
- Windows: Windows Credential Locker (`keyring.backends.Windows.WinVaultKeyring`)
- Linux: SecretService / KWallet when available

If a headless environment (such as a container or CI VM) has no active system
keyring daemon (`NoKeyringError` / fail backend), secrets are stored encrypted
at rest with AES-256-GCM inside `<AGENTIX_DATA_DIR>/config/.vault.enc` (`0600`),
never in plaintext JSON, SQLite, logs, or API responses.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from core.auth.crypto import decrypt_secret, encrypt_secret
from core.paths import get_config_dir

logger = logging.getLogger("agentix_v2")

SUPPORTED_SECRET_PROVIDERS = ("openai", "anthropic", "gemini", "openai_compatible")
_PROVIDER_ALIASES = {
    "custom_openai": "openai_compatible",
    "custom-openai": "openai_compatible",
    "openai-compatible": "openai_compatible",
}


def normalize_secret_provider(provider: str) -> str:
    clean = (provider or "").strip().lower()
    return _PROVIDER_ALIASES.get(clean, clean)


def mask_secret(secret: Optional[str]) -> str:
    if not secret:
        return ""
    s = secret.strip()
    if len(s) < 10:
        return "***"
    return f"{s[:6]}...{s[-4:]}"


class SecureCredentialStore:
    """Manages provider secrets in OS Keychain / Credential Manager."""

    def __init__(self, service_name: Optional[str] = None):
        self.service_name = service_name or os.getenv("AGENTIX_KEYRING_SERVICE", "com.agentix.desktop")
        self._keyring_available: Optional[bool] = None
        self._backend_label: Optional[str] = None
        self._secret_cache: Dict[Tuple[str, str, str], Tuple[float, Optional[str]]] = {}
        self._cache_lock = threading.Lock()
        self._cache_ttl_sec = 30.0

    def _account_name(self, provider: str, tenant_id: str = "default") -> str:
        clean_prov = normalize_secret_provider(provider)
        clean_tenant = (tenant_id or "default").strip().lower()
        return f"agentix:{clean_tenant}:{clean_prov}:api_key"

    def _vault_path(self) -> Path:
        return get_config_dir() / ".vault.enc"

    def _detect_keyring(self):
        # Ad-hoc/rebuilt macOS desktop sidecars change CDHash on every build, causing legacy
        # Security.framework SecKeychainItemCopyContent ACL prompts that deadlock headless processes.
        if (
            sys.platform == "darwin"
            and (getattr(sys, "frozen", False) or os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true")
            and os.getenv("AGENTIX_USE_KEYCHAIN", "").lower() != "true"
        ):
            self._keyring_available = False
            self._backend_label = "Encrypted Local Vault (AES-256-GCM)"
            return None

        try:
            import keyring
            from keyring.backends import fail

            backend = keyring.get_keyring()
            if isinstance(backend, fail.Keyring):
                self._keyring_available = False
                self._backend_label = "Encrypted Local Vault (AES-256-GCM)"
                return None
            mod_name = type(backend).__module__ + "." + type(backend).__name__
            if "macOS" in mod_name or sys.platform == "darwin":
                self._backend_label = "macOS Keychain"
            elif "Windows" in mod_name or sys.platform.startswith("win"):
                self._backend_label = "Windows Credential Manager"
            else:
                self._backend_label = f"OS Keyring ({type(backend).__name__})"
            self._keyring_available = True
            return keyring
        except Exception as exc:
            logger.debug(f"[credentials] Native keyring unavailable, using encrypted vault: {exc}")
            self._keyring_available = False
            self._backend_label = "Encrypted Local Vault (AES-256-GCM)"
            return None

    def storage_backend_name(self) -> str:
        if self._backend_label is None:
            self._detect_keyring()
        return self._backend_label or "Encrypted Local Vault (AES-256-GCM)"

    def _read_vault(self) -> Dict[str, str]:
        vp = self._vault_path()
        if not vp.exists():
            return {}
        try:
            raw = vp.read_text(encoding="utf-8").strip()
            if not raw:
                return {}
            decrypted = decrypt_secret(raw)
            data = json.loads(decrypted)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.warning(f"[credentials] Failed reading encrypted vault: {exc}")
            return {}

    def _write_vault(self, entries: Dict[str, str]) -> None:
        vp = self._vault_path()
        vp.parent.mkdir(parents=True, exist_ok=True)
        encrypted = encrypt_secret(json.dumps(entries))
        vp.write_text(encrypted, encoding="utf-8")
        if os.name == "posix":
            try:
                os.chmod(vp, 0o600)
            except OSError:
                pass

    def set_secret(self, provider: str, secret: str, tenant_id: str = "default") -> str:
        clean_secret = (secret or "").strip()
        if not clean_secret:
            raise ValueError("Secret value must not be empty.")
        account = self._account_name(provider, tenant_id)
        cache_key = (self.service_name, account, str(self._vault_path()))
        with self._cache_lock:
            self._secret_cache.pop(cache_key, None)
        kr = self._detect_keyring()
        if kr is not None:
            try:
                kr.set_password(self.service_name, account, clean_secret)
                with self._cache_lock:
                    self._secret_cache[cache_key] = (time.monotonic(), clean_secret)
                return self.storage_backend_name()
            except Exception as exc:
                logger.warning(f"[credentials] Native keyring write failed ({exc}); falling back to encrypted vault.")
                self._backend_label = "Encrypted Local Vault (AES-256-GCM)"

        vault = self._read_vault()
        vault[account] = clean_secret
        self._write_vault(vault)
        with self._cache_lock:
            self._secret_cache[cache_key] = (time.monotonic(), clean_secret)
        return self.storage_backend_name()

    def get_secret(self, provider: str, tenant_id: str = "default") -> Optional[str]:
        account = self._account_name(provider, tenant_id)
        cache_key = (self.service_name, account, str(self._vault_path()))
        now = time.monotonic()
        with self._cache_lock:
            cached = self._secret_cache.get(cache_key)
            if cached and (now - cached[0]) < self._cache_ttl_sec:
                return cached[1]

        kr = self._detect_keyring()
        if kr is not None:
            try:
                val = kr.get_password(self.service_name, account)
                if val:
                    cleaned = val.strip()
                    with self._cache_lock:
                        self._secret_cache[cache_key] = (now, cleaned)
                    return cleaned
            except Exception as exc:
                logger.debug(f"[credentials] Native keyring read fallback: {exc}")

        vault = self._read_vault()
        val = vault.get(account)
        cleaned = val.strip() if isinstance(val, str) and val.strip() else None
        with self._cache_lock:
            self._secret_cache[cache_key] = (now, cleaned)
        return cleaned

    def delete_secret(self, provider: str, tenant_id: str = "default") -> bool:
        deleted = False
        account = self._account_name(provider, tenant_id)
        cache_key = (self.service_name, account, str(self._vault_path()))
        with self._cache_lock:
            self._secret_cache.pop(cache_key, None)
        kr = self._detect_keyring()
        if kr is not None:
            try:
                existing = kr.get_password(self.service_name, account)
                if existing is not None:
                    kr.delete_password(self.service_name, account)
                    deleted = True
            except Exception:
                pass

        vault = self._read_vault()
        if account in vault:
            del vault[account]
            self._write_vault(vault)
            deleted = True
        return deleted

    def get_masked_status(self, tenant_id: str = "default") -> Dict[str, Dict[str, object]]:
        backend_name = self.storage_backend_name()
        status: Dict[str, Dict[str, object]] = {}
        for prov in SUPPORTED_SECRET_PROVIDERS:
            val = self.get_secret(prov, tenant_id=tenant_id)
            status[prov] = {
                "configured": bool(val),
                "masked": mask_secret(val) if val else "",
                "storage": backend_name,
            }
        return status

    def migrate_plaintext_file(self, config_path: Path, tenant_id: str = "default") -> int:
        """Move any legacy plaintext API keys from JSON config into Keychain/Vault and strip file."""
        if not config_path.exists():
            return 0
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return 0
        except Exception:
            return 0

        key_map = {
            "openai_api_key": "openai",
            "anthropic_api_key": "anthropic",
            "gemini_api_key": "gemini",
            "custom_openai_api_key": "openai_compatible",
            "openai_compatible_api_key": "openai_compatible",
        }
        migrated = 0
        changed = False
        for json_field, provider in key_map.items():
            raw = data.pop(json_field, None)
            if raw is not None:
                changed = True
                if isinstance(raw, str) and raw.strip() and "..." not in raw:
                    if not self.get_secret(provider, tenant_id=tenant_id):
                        self.set_secret(provider, raw.strip(), tenant_id=tenant_id)
                        migrated += 1

        if changed:
            try:
                config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                if os.name == "posix":
                    os.chmod(config_path, 0o600)
                logger.info(f"[credentials] Stripped plaintext API keys from {config_path} (migrated={migrated})")
            except OSError as exc:
                logger.warning(f"[credentials] Unable to scrub legacy JSON file: {exc}")
        return migrated


credential_store = SecureCredentialStore()
