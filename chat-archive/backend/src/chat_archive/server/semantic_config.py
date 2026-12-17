"""Encrypted self-hosted semantic configuration store (`semantic-config.sqlite`)."""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.adapters.sqlite.schema_version import (
    SEMANTIC_CONFIG_SCHEMA_VERSION,
    ensure_sqlite_schema_version,
    verify_sqlite_schema_versions,
)
from chat_archive.semantic.openai_provider import SemanticHostAllowEntry
from chat_archive.server.secret_box import MasterKey, open_secret_pair, seal_secret_pair
from chat_archive.server.semantic.models import (
    DEFAULT_MIN_SCORE_THRESHOLD,
    ProviderMode,
    SemanticConfigInvalidError,
    SemanticDisabledError,
    SemanticError,
)
from chat_archive.server.semantic.providers import validate_openai_endpoint_url

SEMANTIC_CONFIG_DATABASE = "semantic-config.sqlite"
SEMANTIC_CONFIG_COMPONENT = "semantic_config"

_MASTER_KEY_NAME = "semantic-master.key"
_MASTER_KEY_VERSION = b"v1\0"
_KEY_VERSION = 1
_AEAD_CONTEXT = b"chat-archive-semantic-v1"

DEFAULT_API_TIMEOUT_SECONDS = 30
DEFAULT_API_MAX_CONCURRENCY = 2
_MAX_API_MODEL_LENGTH = 256
_MAX_API_KEY_LENGTH = 512
_SECRET_ID = "openai_api_key"  # noqa: S105
_VALID_PROVIDERS: frozenset[str] = frozenset(
    {"disabled", "builtin_onnx", "openai_compatible_api"}
)


class SemanticConfigUnreadableError(SemanticError):
    """Raised when stored external API credentials cannot be decrypted."""


@dataclass(frozen=True)
class SemanticConfigSummary:
    """Public semantic configuration summary. Never stores plaintext API keys."""

    enabled: bool
    provider: ProviderMode
    credentials_readable: bool
    has_api_key: bool
    api_base_url: str | None = None
    api_model: str | None = None
    api_key_hint: str | None = None
    api_timeout_seconds: int = DEFAULT_API_TIMEOUT_SECONDS
    api_max_concurrency: int = DEFAULT_API_MAX_CONCURRENCY
    model_mirror_url: str | None = None
    min_score_threshold: float = DEFAULT_MIN_SCORE_THRESHOLD
    paused: bool = False
    updated_at: int | None = None

    @property
    def configured(self) -> bool:
        return (
            self.enabled
            and self.provider != "disabled"
            and self.credentials_readable
        )

    @property
    def mode(self) -> ProviderMode:
        if not self.enabled or not self.credentials_readable:
            return "disabled"
        return self.provider


@dataclass(frozen=True)
class SemanticRuntimeConfig:
    """Resolved runtime configuration including decrypted API key when present."""

    enabled: bool
    provider: ProviderMode
    api_base_url: str | None = None
    api_model: str | None = None
    api_key: str | None = None
    api_timeout_seconds: int = DEFAULT_API_TIMEOUT_SECONDS
    api_max_concurrency: int = DEFAULT_API_MAX_CONCURRENCY
    model_mirror_url: str | None = None
    min_score_threshold: float = DEFAULT_MIN_SCORE_THRESHOLD
    paused: bool = False
    updated_at: int | None = None

    def __repr__(self) -> str:
        return (
            f"SemanticRuntimeConfig(enabled={self.enabled!r}, provider={self.provider!r}, "
            f"api_base_url={self.api_base_url!r}, api_model={self.api_model!r}, "
            f"has_api_key={bool(self.api_key)!r}, paused={self.paused!r})"
        )


@dataclass(frozen=True)
class ValidatedSemanticConfig:
    enabled: bool
    provider: ProviderMode
    api_base_url: str | None
    api_model: str | None
    api_key: str | None
    api_timeout_seconds: int
    api_max_concurrency: int
    model_mirror_url: str | None
    min_score_threshold: float


def api_key_hint_for(api_key: str) -> str:
    """Return a masked display hint for a non-empty API key."""
    if len(api_key) >= 16:
        return f"{api_key[:4]}****{api_key[-4:]}"
    return "****"


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_model_mirror_url(raw_url: str) -> str:
    """Validate an optional ONNX model mirror URL (strict HTTPS-only, public hosts only)."""
    normalized = validate_openai_endpoint_url(
        raw_url,
        allow_private_http=False,
        allowed_private_hosts=(),
    )
    parsed = urlsplit(normalized)
    try:
        _ = parsed.port
    except ValueError:
        raise SemanticConfigInvalidError("model mirror URL port is invalid") from None
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise SemanticConfigInvalidError("model mirror URL must use https")
    return normalized


def validate_semantic_config(
    *,
    enabled: bool,
    provider: str,
    api_base_url: str | None = None,
    api_model: str | None = None,
    api_key: str | None = None,
    api_timeout_seconds: int = DEFAULT_API_TIMEOUT_SECONDS,
    api_max_concurrency: int = DEFAULT_API_MAX_CONCURRENCY,
    model_mirror_url: str | None = None,
    min_score_threshold: float = DEFAULT_MIN_SCORE_THRESHOLD,
    require_active_provider_when_enabled: bool = True,
    allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None = None,
) -> ValidatedSemanticConfig:
    """Validate semantic configuration inputs without logging secrets."""
    if type(enabled) is not bool:
        raise SemanticConfigInvalidError("enabled must be a boolean")
    if provider not in _VALID_PROVIDERS:
        raise SemanticConfigInvalidError("semantic provider mode is invalid")
    typed_provider = cast(Literal["disabled", "builtin_onnx", "openai_compatible_api"], provider)

    if require_active_provider_when_enabled and enabled and typed_provider == "disabled":
        raise SemanticConfigInvalidError(
            "enabled semantic configuration requires an active provider"
        )

    raw_timeout = cast(object, api_timeout_seconds)
    if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, int):
        raise SemanticConfigInvalidError("api_timeout_seconds must be an integer")
    if not 1 <= raw_timeout <= 120:
        raise SemanticConfigInvalidError("api_timeout_seconds must be in 1..120")

    raw_concurrency = cast(object, api_max_concurrency)
    if isinstance(raw_concurrency, bool) or not isinstance(raw_concurrency, int):
        raise SemanticConfigInvalidError("api_max_concurrency must be an integer")
    if not 1 <= raw_concurrency <= 16:
        raise SemanticConfigInvalidError("api_max_concurrency must be in 1..16")

    raw_threshold = cast(object, min_score_threshold)
    if isinstance(raw_threshold, bool) or not isinstance(raw_threshold, (int, float)):
        raise SemanticConfigInvalidError("min_score_threshold must be a number")
    threshold = float(raw_threshold)
    if not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0:
        raise SemanticConfigInvalidError("min_score_threshold must be in 0..1")

    clean_mirror: str | None = None
    if model_mirror_url is not None and model_mirror_url.strip():
        clean_mirror = validate_model_mirror_url(model_mirror_url)

    clean_base_url: str | None = None
    if api_base_url is not None and api_base_url.strip():
        clean_base_url = validate_openai_endpoint_url(
            api_base_url,
            allow_private_http=True,
            allowed_private_hosts=allowed_private_hosts,
        )
        try:
            _ = urlsplit(clean_base_url).port
        except ValueError:
            raise SemanticConfigInvalidError("api_base_url port is invalid") from None

    clean_model: str | None = None
    if api_model is not None:
        if _has_control_chars(api_model):
            raise SemanticConfigInvalidError("api_model contains control characters")
        stripped_model = api_model.strip()
        if stripped_model:
            if len(stripped_model) > _MAX_API_MODEL_LENGTH:
                raise SemanticConfigInvalidError("api_model exceeds maximum length")
            clean_model = stripped_model

    if typed_provider == "openai_compatible_api":
        if clean_base_url is None:
            raise SemanticConfigInvalidError(
                "api_base_url is required for openai_compatible_api"
            )
        if clean_model is None:
            raise SemanticConfigInvalidError(
                "api_model is required for openai_compatible_api"
            )

    clean_key: str | None = None
    if api_key is not None:
        if _has_control_chars(api_key):
            raise SemanticConfigInvalidError("api_key contains control characters")
        if len(api_key) > _MAX_API_KEY_LENGTH:
            raise SemanticConfigInvalidError("api_key exceeds maximum length")
        clean_key = api_key

    return ValidatedSemanticConfig(
        enabled=enabled,
        provider=typed_provider,
        api_base_url=clean_base_url,
        api_model=clean_model,
        api_key=clean_key,
        api_timeout_seconds=api_timeout_seconds,
        api_max_concurrency=api_max_concurrency,
        model_mirror_url=clean_mirror,
        min_score_threshold=threshold,
    )


class SqliteSemanticConfigStore:
    """Singleton encrypted configuration store in `semantic-config.sqlite`."""

    def __init__(
        self,
        database_path: Path,
        data_dir: Path | None = None,
        *,
        now: Callable[[], int] | None = None,
    ) -> None:
        self._database_path = database_path
        self._data_dir = database_path.parent if data_dir is None else data_dir
        self._master_key = MasterKey(
            self._data_dir / _MASTER_KEY_NAME,
            version=_MASTER_KEY_VERSION,
            error=SemanticConfigUnreadableError,
        )
        self._now: Callable[[], int] = (
            (lambda: max(1, int(time.time()))) if now is None else now
        )
        self._lock = threading.RLock()
        self._initialize()

    @property
    def database_path(self) -> Path:
        return self._database_path

    @property
    def master_key_path(self) -> Path:
        return self._data_dir / _MASTER_KEY_NAME

    def _connect(self, *, wal: bool = False, read_only: bool = False) -> sqlite3.Connection:
        return open_sqlite(
            self._database_path,
            read_only=read_only,
            wal=wal,
            guard_name="semantic-config",
        )

    def _initialize(self) -> None:
        with self._lock:
            # Fail-closed version check BEFORE creating directories or sidecars.
            versions = verify_sqlite_schema_versions(
                self._database_path,
                {SEMANTIC_CONFIG_COMPONENT: SEMANTIC_CONFIG_SCHEMA_VERSION},
            )
            if versions.get(SEMANTIC_CONFIG_COMPONENT) == SEMANTIC_CONFIG_SCHEMA_VERSION:
                return
            self._data_dir.mkdir(parents=True, exist_ok=True)
            self._database_path.parent.mkdir(parents=True, exist_ok=True)
            ensure_sqlite_schema_version(
                self._database_path,
                component=SEMANTIC_CONFIG_COMPONENT,
                target_version=SEMANTIC_CONFIG_SCHEMA_VERSION,
                connect=lambda: self._connect(wal=True),
                baseline_fn=self._apply_baseline_schema,
                required_tables=("semantic_config",),
                migrations=((2, self._redact_legacy_hints),),
                now=self._now,
            )

    @staticmethod
    def _redact_legacy_hints(connection: sqlite3.Connection) -> None:
        connection.execute("UPDATE semantic_config SET api_key_hint = '****' WHERE api_key_hint IS NOT NULL")

    @staticmethod
    def _apply_baseline_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL,
                provider TEXT NOT NULL,
                api_base_url TEXT,
                api_model TEXT,
                api_key_hint TEXT,
                key_version INTEGER,
                nonce BLOB,
                ciphertext BLOB,
                api_timeout_seconds INTEGER NOT NULL DEFAULT 30,
                api_max_concurrency INTEGER NOT NULL DEFAULT 2,
                model_mirror_url TEXT,
                min_score_threshold REAL NOT NULL DEFAULT 0.45,
                paused INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL
            )
            """
        )

    def _encrypt_api_key(self, api_key: str) -> tuple[bytes, bytes]:
        return seal_secret_pair(
            self._master_key,
            secret_id=_SECRET_ID,
            secret_key=api_key,
            context=_AEAD_CONTEXT,
        )

    def _decrypt_api_key(self, row: sqlite3.Row) -> str:
        raw_version = row["key_version"]
        raw_nonce = row["nonce"]
        raw_ciphertext = row["ciphertext"]
        if raw_version is None or raw_nonce is None or raw_ciphertext is None:
            raise SemanticConfigUnreadableError("stored semantic API key metadata is incomplete")
        _secret_id, api_key = open_secret_pair(
            self._master_key,
            key_version=int(raw_version),
            expected_version=_KEY_VERSION,
            nonce=bytes(raw_nonce),
            ciphertext=bytes(raw_ciphertext),
            context=_AEAD_CONTEXT,
            error=SemanticConfigUnreadableError,
            version_error_message="semantic master key version is unsupported",
            decrypt_error_message="semantic master key cannot decrypt stored API key",
            payload_error_message="stored semantic API key payload is unreadable",
        )
        return api_key

    def _current_row(self, connection: sqlite3.Connection) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM semantic_config WHERE id = 1"
        ).fetchone()

    @staticmethod
    def _parse_provider(raw: object) -> ProviderMode:
        value = str(raw)
        if value not in _VALID_PROVIDERS:
            return "disabled"
        return cast(ProviderMode, value)

    def summary(self) -> SemanticConfigSummary:
        with self._lock, closing(self._connect(read_only=True)) as connection:
            row = self._current_row(connection)
        if row is None:
            return SemanticConfigSummary(
                enabled=False,
                provider="disabled",
                credentials_readable=True,
                has_api_key=False,
                updated_at=None,
            )

        provider = self._parse_provider(row["provider"])
        has_api_key = row["ciphertext"] is not None
        readable = True
        if has_api_key:
            try:
                self._decrypt_api_key(row)
            except SemanticConfigUnreadableError:
                readable = False

        raw_enabled = bool(row["enabled"])
        return SemanticConfigSummary(
            enabled=raw_enabled if readable else False,
            provider=provider,
            credentials_readable=readable,
            has_api_key=has_api_key,
            api_base_url=None if row["api_base_url"] is None else str(row["api_base_url"]),
            api_model=None if row["api_model"] is None else str(row["api_model"]),
            api_key_hint=None if row["api_key_hint"] is None else str(row["api_key_hint"]),
            api_timeout_seconds=int(row["api_timeout_seconds"]),
            api_max_concurrency=int(row["api_max_concurrency"]),
            model_mirror_url=(
                None if row["model_mirror_url"] is None else str(row["model_mirror_url"])
            ),
            min_score_threshold=float(row["min_score_threshold"]),
            paused=bool(row["paused"]),
            updated_at=int(row["updated_at"]),
        )

    def load_runtime_config(self) -> SemanticRuntimeConfig:
        """Load decrypted runtime config; raises `SemanticConfigUnreadableError` if key missing."""
        with self._lock, closing(self._connect(read_only=True)) as connection:
            row = self._current_row(connection)
        if row is None:
            return SemanticRuntimeConfig(
                enabled=False,
                provider="disabled",
                updated_at=None,
            )
        api_key: str | None = None
        if row["ciphertext"] is not None:
            api_key = self._decrypt_api_key(row)
        return SemanticRuntimeConfig(
            enabled=bool(row["enabled"]),
            provider=self._parse_provider(row["provider"]),
            api_base_url=None if row["api_base_url"] is None else str(row["api_base_url"]),
            api_model=None if row["api_model"] is None else str(row["api_model"]),
            api_key=api_key,
            api_timeout_seconds=int(row["api_timeout_seconds"]),
            api_max_concurrency=int(row["api_max_concurrency"]),
            model_mirror_url=(
                None if row["model_mirror_url"] is None else str(row["model_mirror_url"])
            ),
            min_score_threshold=float(row["min_score_threshold"]),
            paused=bool(row["paused"]),
            updated_at=int(row["updated_at"]),
        )

    def resolve_candidate_api_key(
        self,
        *,
        provider: ProviderMode,
        api_base_url: str | None,
        api_key: str | None,
    ) -> str | None:
        """Resolve an explicit or preserved API key for a candidate config test."""
        if provider != "openai_compatible_api":
            return None
        if api_key is not None:
            return api_key or None
        with self._lock, closing(self._connect(read_only=True)) as connection:
            row = self._current_row(connection)
        if row is None:
            return None
        existing_provider = self._parse_provider(row["provider"])
        existing_url = None if row["api_base_url"] is None else str(row["api_base_url"])
        if (
            existing_provider == "openai_compatible_api"
            and existing_url == api_base_url
            and row["ciphertext"] is not None
        ):
            return self._decrypt_api_key(row)
        return None

    def save(
        self,
        *,
        enabled: bool,
        provider: str,
        api_base_url: str | None = None,
        api_model: str | None = None,
        api_key: str | None = None,
        api_timeout_seconds: int = DEFAULT_API_TIMEOUT_SECONDS,
        api_max_concurrency: int = DEFAULT_API_MAX_CONCURRENCY,
        model_mirror_url: str | None = None,
        min_score_threshold: float = DEFAULT_MIN_SCORE_THRESHOLD,
        paused: bool | None = None,
        allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None = None,
    ) -> SemanticConfigSummary:
        validated = validate_semantic_config(
            enabled=enabled,
            provider=provider,
            api_base_url=api_base_url,
            api_model=api_model,
            api_key=api_key,
            api_timeout_seconds=api_timeout_seconds,
            api_max_concurrency=api_max_concurrency,
            model_mirror_url=model_mirror_url,
            min_score_threshold=min_score_threshold,
            require_active_provider_when_enabled=True,
            allowed_private_hosts=allowed_private_hosts,
        )

        with self._lock, closing(self._connect()) as connection:
            existing = self._current_row(connection)
            if existing is not None and not validated.enabled and validated.provider == "disabled":
                # Previous clients sent a disabled provider when switching off.
                connection.execute("UPDATE semantic_config SET enabled = 0, paused = 0, updated_at = ? WHERE id = 1",
                                   (self._now(),))
                connection.commit()
                return self.summary()
            key_version: int | None = None
            nonce: bytes | None = None
            ciphertext: bytes | None = None
            key_hint: str | None = None

            if validated.provider == "openai_compatible_api":
                if validated.api_key is not None:
                    if validated.api_key != "":
                        nonce, ciphertext = self._encrypt_api_key(validated.api_key)
                        key_version = _KEY_VERSION
                        key_hint = api_key_hint_for(validated.api_key)
                elif existing is not None:
                    existing_provider = self._parse_provider(existing["provider"])
                    existing_url = (
                        None
                        if existing["api_base_url"] is None
                        else str(existing["api_base_url"])
                    )
                    if (
                        existing_provider == "openai_compatible_api"
                        and existing_url == validated.api_base_url
                        and existing["ciphertext"] is not None
                    ):
                        # Verify key is readable before reusing it across saves.
                        self._decrypt_api_key(existing)
                        key_version = (
                            None
                            if existing["key_version"] is None
                            else int(existing["key_version"])
                        )
                        nonce = bytes(existing["nonce"])
                        ciphertext = bytes(existing["ciphertext"])
                        key_hint = (
                            None
                            if existing["api_key_hint"] is None
                            else str(existing["api_key_hint"])
                        )

            effective_paused = (
                bool(existing["paused"]) if (paused is None and existing is not None) else bool(paused)
            )
            if not validated.enabled or validated.provider == "disabled":
                effective_paused = False

            updated_at = self._now()
            connection.execute(
                """
                INSERT INTO semantic_config (
                    id, enabled, provider, api_base_url, api_model, api_key_hint,
                    key_version, nonce, ciphertext, api_timeout_seconds,
                    api_max_concurrency, model_mirror_url, min_score_threshold,
                    paused, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    enabled = excluded.enabled,
                    provider = excluded.provider,
                    api_base_url = excluded.api_base_url,
                    api_model = excluded.api_model,
                    api_key_hint = excluded.api_key_hint,
                    key_version = excluded.key_version,
                    nonce = excluded.nonce,
                    ciphertext = excluded.ciphertext,
                    api_timeout_seconds = excluded.api_timeout_seconds,
                    api_max_concurrency = excluded.api_max_concurrency,
                    model_mirror_url = excluded.model_mirror_url,
                    min_score_threshold = excluded.min_score_threshold,
                    paused = excluded.paused,
                    updated_at = excluded.updated_at
                """,
                (
                    int(validated.enabled),
                    validated.provider,
                    validated.api_base_url,
                    validated.api_model,
                    key_hint,
                    key_version,
                    nonce,
                    ciphertext,
                    validated.api_timeout_seconds,
                    validated.api_max_concurrency,
                    validated.model_mirror_url,
                    validated.min_score_threshold,
                    int(effective_paused),
                    updated_at,
                ),
            )
            connection.commit()
        return self.summary()

    def set_paused(self, paused: bool) -> SemanticConfigSummary:
        with self._lock, closing(self._connect()) as connection:
            existing = self._current_row(connection)
            if existing is None or not bool(existing["enabled"]) or str(existing["provider"]) == "disabled":
                raise SemanticDisabledError("semantic retrieval is disabled")
            if existing["ciphertext"] is not None:
                self._decrypt_api_key(existing)
            connection.execute(
                "UPDATE semantic_config SET paused = ?, updated_at = ? WHERE id = 1",
                (int(bool(paused)), self._now()),
            )
            connection.commit()
        return self.summary()


__all__ = [
    "DEFAULT_API_MAX_CONCURRENCY",
    "DEFAULT_API_TIMEOUT_SECONDS",
    "SEMANTIC_CONFIG_COMPONENT",
    "SEMANTIC_CONFIG_DATABASE",
    "SemanticConfigSummary",
    "SemanticConfigUnreadableError",
    "SemanticRuntimeConfig",
    "SqliteSemanticConfigStore",
    "ValidatedSemanticConfig",
    "api_key_hint_for",
    "validate_model_mirror_url",
    "validate_semantic_config",
]
