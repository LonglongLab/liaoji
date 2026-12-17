"""Read-only metadata backfill worker and coordinator for remote semantic retrieval."""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal, cast

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.domain.reply_preview import ReplyPreviewRecord
from chat_archive.ports.metadata import RecordTranscript, StoredRecord
from chat_archive.semantic.openai_provider import SemanticHostAllowEntry
from chat_archive.server.semantic.canary import (
    probe_provider,
    require_compatible,
    verify_compatibility,
)
from chat_archive.server.semantic.chunking import (
    CHUNK_MAX_GAP_SECONDS,
    chunk_records,
    extract_message_text,
    normalize_account_id,
    rechunk_dirty_windows,
)
from chat_archive.server.semantic.dedup import SemanticHitDeduplicator, semantic_fetch_limit
from chat_archive.server.semantic.models import (
    BGE_BASE_ZH_DIM,
    BGE_BASE_ZH_MODEL_FAMILY,
    BGE_BASE_ZH_VECTOR_SPACE_ID,
    ChunkMessage,
    EmbeddingPurpose,
    InferencePriority,
    ModelDownloadProgress,
    SemanticBusyError,
    SemanticChunk,
    SemanticConfigInvalidError,
    SemanticDisabledError,
    SemanticError,
    SemanticModelDownloadError,
    SemanticQueryInvalidError,
    SemanticSpaceMismatchError,
    SemanticStatusKind,
    SemanticUnavailableError,
    StoredChunkHit,
    VectorSpaceSignature,
)
from chat_archive.server.semantic.providers import (
    BGE_BASE_ZH_QUERY_PREFIX,
    DEFAULT_MODEL_MIRROR_URL,
    EmbeddingProvider,
    OnnxBgeBaseProvider,
    OnnxModelSpec,
    OpenAICompatibleApiProvider,
)
from chat_archive.server.semantic.scheduler import InferenceScheduler
from chat_archive.server.semantic.snippet import clip_messages_for_query, select_snippet
from chat_archive.server.semantic.store import SemanticStore, quantize_int8
from chat_archive.server.semantic_config import (
    DEFAULT_API_MAX_CONCURRENCY,
    DEFAULT_API_TIMEOUT_SECONDS,
    SemanticConfigSummary,
    SemanticConfigUnreadableError,
    SemanticRuntimeConfig,
    SqliteSemanticConfigStore,
    validate_semantic_config,
)

SEMANTIC_DATABASE = "semantic.sqlite"
_DEFAULT_BACKFILL_PAGE_SIZE = 200
_API_BACKFILL_PAGE_SIZE = 1000
_EMBED_BATCH_SIZE = 16
_API_EMBED_BATCH_SIZE = 64
_MAX_API_TURN_BATCH_SIZE = 256
_MAX_INTERACTIVE_EMBED_TEXTS = 4
_MAX_BACKFILL_EMBED_TEXTS = 32
_MAX_EMBED_TEXT_LENGTH = 1000
_MAX_CONVERSATION_FILTERS = 5
_BOUND_WALK_BATCH = 64
_REAL_ONNX_PROVIDER = OnnxBgeBaseProvider

_LOGGER = logging.getLogger(__name__)


def _is_bge_base_zh_model(model_name: str | None) -> bool:
    if not model_name:
        return False
    normalized = model_name.strip().lower()
    return normalized == BGE_BASE_ZH_MODEL_FAMILY or normalized.endswith(
        f"/{BGE_BASE_ZH_MODEL_FAMILY}"
    )


def _decode_attachment_refs(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, str) or not raw:
        return ()
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(str(item) for item in cast(list[object], parsed))


def _row_to_stored_record(row: sqlite3.Row) -> StoredRecord:
    raw_is_self = row["is_self"]
    transcript_text = row["transcript_text"]
    transcript: RecordTranscript | None = None
    if transcript_text is not None:
        transcript = RecordTranscript(
            text=str(transcript_text),
            engine=str(row["transcript_engine"] or ""),
            low_confidence=bool(row["transcript_low_confidence"]),
        )
    reply_to_key = None if row["reply_to_key"] is None else str(row["reply_to_key"])
    reply_preview_text = row["reply_preview_text"]
    reply_preview: ReplyPreviewRecord | None = None
    if reply_to_key is not None and isinstance(reply_preview_text, str) and reply_preview_text:
        raw_reply_type = row["reply_preview_type"]
        reply_preview = ReplyPreviewRecord(
            record_key=reply_to_key,
            sender_display_name=None,
            content_text=reply_preview_text,
            message_type=None if raw_reply_type is None else str(raw_reply_type),
            attachment_refs=(),
        )
    return StoredRecord(
        record_key=str(row["record_key"]),
        conversation_id=str(row["conversation_id"]),
        created_at=int(row["created_at"]),
        content_text=str(row["content_text"]),
        content_sha256=str(row["content_sha256"]),
        server_sequence=int(row["server_sequence"]),
        sender_uid=None if row["sender_uid"] is None else str(row["sender_uid"]),
        sender_display_name=(
            None if row["sender_display_name"] is None else str(row["sender_display_name"])
        ),
        is_self=None if raw_is_self is None else bool(raw_is_self),
        message_type=None if row["message_type"] is None else str(row["message_type"]),
        app_card_json=None if row["app_card_json"] is None else str(row["app_card_json"]),
        reply_to_key=reply_to_key,
        source_sequence=int(row["source_sequence"] or 0),
        source_local_id=int(row["source_local_id"] or 0),
        attachment_refs=_decode_attachment_refs(row["attachment_refs"]),
        source_account_id=(
            None if row["source_account_id"] is None else str(row["source_account_id"])
        ),
        transcript=transcript,
        reply_preview=reply_preview,
    )


def _error_code_for_exception(exc: SemanticError, *, device_facing: bool = False) -> str:
    if isinstance(exc, SemanticDisabledError):
        return "SEMANTIC_DISABLED"
    if isinstance(exc, SemanticBusyError):
        return "SEMANTIC_BUSY"
    if isinstance(exc, SemanticSpaceMismatchError):
        return "SEMANTIC_SPACE_MISMATCH"
    if isinstance(exc, SemanticQueryInvalidError):
        return "QUERY_INVALID"
    if isinstance(exc, SemanticConfigInvalidError):
        return "SEMANTIC_CONFIG_INVALID"
    if isinstance(exc, SemanticModelDownloadError):
        return "SEMANTIC_UNAVAILABLE" if device_facing else "SEMANTIC_MODEL_DOWNLOAD_FAILED"
    if isinstance(exc, SemanticConfigUnreadableError):
        return "SEMANTIC_UNAVAILABLE" if device_facing else "SEMANTIC_CONFIG_UNREADABLE"
    return "SEMANTIC_UNAVAILABLE"


class SemanticBackfillWorker:
    """Newest-first background semantic indexer reading `metadata.sqlite` strictly read-only."""

    def __init__(
        self,
        service: SemanticService,
        *,
        page_size: int = _DEFAULT_BACKFILL_PAGE_SIZE,
        idle_seconds: float = 30.0,
    ) -> None:
        if page_size <= 0 or idle_seconds <= 0:
            raise ValueError("backfill worker pacing must be positive")
        self._service = service
        self._page_size = page_size
        self._idle_seconds = idle_seconds
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._thread is not None and self._thread.is_alive()

    def poke(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if not self._service.is_active():
            return
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="chat-archive-semantic-backfill",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            self._wake.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._service.is_active():
                break
            try:
                self._service.run_backfill_pass(
                    stop_event=self._stop,
                    page_size=self._page_size,
                )
            except Exception:
                _LOGGER.exception("semantic backfill round failed")
            self._wake.wait(self._idle_seconds)
            self._wake.clear()

    def run_once(self) -> int:
        """Execute one incremental + newest-first backfill pass; returns chunks indexed."""
        return self._service.run_backfill_pass(
            stop_event=None,
            page_size=self._page_size,
        )


class SemanticService:
    """Coordinator for semantic config, providers, vector store, search, embeddings & backfill."""

    def __init__(
        self,
        *,
        data_dir: Path,
        metadata_db_path: Path,
        config_store: SqliteSemanticConfigStore,
        archives: Callable[[], Sequence[str]] = lambda: (),
        semantic_db_path: Path | None = None,
        models_dir: Path | None = None,
        provider_factory: Callable[
            [SemanticRuntimeConfig, Callable[[ModelDownloadProgress], None]],
            EmbeddingProvider,
        ]
        | None = None,
        scheduler: InferenceScheduler | None = None,
        backfill_page_size: int = _DEFAULT_BACKFILL_PAGE_SIZE,
        backfill_idle_seconds: float = 30.0,
        idle_check_interval_seconds: float = 30.0,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], int] | None = None,
        allowed_semantic_hosts: Sequence[SemanticHostAllowEntry] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._metadata_db_path = metadata_db_path
        self._semantic_db_path = (
            data_dir / SEMANTIC_DATABASE if semantic_db_path is None else semantic_db_path
        )
        self._models_dir = data_dir / "models" if models_dir is None else models_dir
        self._config_store = config_store
        self._archives = archives
        self._custom_provider_factory = provider_factory
        self._scheduler = scheduler if scheduler is not None else InferenceScheduler()
        self._idle_check_interval_seconds = idle_check_interval_seconds
        self._monotonic = monotonic
        self._now = (lambda: int(time.time())) if now is None else now
        self._allowed_semantic_hosts: tuple[SemanticHostAllowEntry, ...] | None = (
            None if allowed_semantic_hosts is None else tuple(allowed_semantic_hosts)
        )

        self._state_lock = threading.RLock()
        self._backfill_lock = threading.RLock()
        self._management_lock = threading.Lock()
        self._generation = threading.Condition()
        self._changing = threading.Event()
        self._active_requests = 0
        self._store: SemanticStore | None = None
        self._watermarks_ready = False

        self._provider: EmbeddingProvider | None = None
        self._provider_key: tuple[object, ...] | None = None
        self._verified_space_id: str | None = None
        self._space_mismatch_error: SemanticSpaceMismatchError | None = None
        self._last_error_code: str | None = None
        self._download_progress: ModelDownloadProgress | None = None
        self._reaper_started = False

        self._worker = SemanticBackfillWorker(
            self,
            page_size=backfill_page_size,
            idle_seconds=backfill_idle_seconds,
        )

    @property
    def config_store(self) -> SqliteSemanticConfigStore:
        return self._config_store

    @property
    def worker(self) -> SemanticBackfillWorker:
        return self._worker

    def is_enabled(self) -> bool:
        return self._config_store.summary().configured

    @property
    def semantic_db_path(self) -> Path:
        return self._semantic_db_path

    def embed_for_favorites(
        self,
        archive_id: str,
        texts: Sequence[str],
        purpose: EmbeddingPurpose,
    ) -> tuple[str, list[list[float]]]:
        """Embed texts using the active server semantic provider for favorite search."""
        result = self.embed_texts(
            archive_id,
            texts=texts,
            purpose=purpose,
            priority="interactive" if purpose == "query" else "backfill",
            encoding="float32",
        )
        space_id = str(result["vector_space_id"])
        raw_vecs = cast(list[list[float]], result["embeddings"])
        return space_id, raw_vecs

    @contextmanager
    def _serving_generation(self) -> Generator[None]:
        with self._generation:
            if self._changing.is_set():
                raise SemanticBusyError("semantic configuration is changing")
            self._active_requests += 1
        try:
            yield
        finally:
            with self._generation:
                self._active_requests -= 1
                self._generation.notify_all()

    @contextmanager
    def _exclusive_generation(self, *, restart: bool = True) -> Generator[None]:
        # Prevent new work from retaining the old destination. Existing requests
        # drain and the backfill yields at the next batch boundary.
        with self._management_lock:
            with self._generation:
                self._changing.set()
            try:
                self._worker.stop()
                with self._generation:
                    self._generation.wait_for(lambda: self._active_requests == 0)
                with self._backfill_lock:
                    yield
            finally:
                self._changing.clear()
                if restart and self.is_active():
                    self.start()
                    self._worker.poke()

    def is_active(self) -> bool:
        if self._changing.is_set():
            return False
        summary = self._config_store.summary()
        return summary.configured and not summary.paused

    def start(self) -> None:
        """Start background worker and idle reaper ONLY when semantic retrieval is active."""
        if not self.is_active():
            return
        self._ensure_reaper_started()
        self._worker.start()

    def close(self) -> None:
        with self._exclusive_generation(restart=False):
            self._scheduler.close()
            self._reaper_started = False
            self._dispose_provider()

    def _ensure_reaper_started(self) -> None:
        with self._state_lock:
            if self._reaper_started:
                return
            self._scheduler.start_idle_reaper(
                self._current_provider_if_any,
                check_interval_seconds=self._idle_check_interval_seconds,
            )
            self._reaper_started = True

    def _reset_scheduler_if_needed(self) -> None:
        with self._state_lock:
            self._scheduler.stop_idle_reaper()
            self._reaper_started = False

    def _current_provider_if_any(self) -> EmbeddingProvider | None:
        with self._state_lock:
            return self._provider

    def _get_store_if_exists(self) -> SemanticStore | None:
        with self._state_lock:
            if self._store is not None:
                return self._store
            if not self._semantic_db_path.is_file():
                return None
            self._store = SemanticStore(self._semantic_db_path)
            self._ensure_watermark_table()
            return self._store

    def _get_or_create_store(self) -> SemanticStore:
        with self._state_lock:
            if self._store is None:
                self._store = SemanticStore(self._semantic_db_path)
            self._ensure_watermark_table()
            return self._store

    def _ensure_watermark_table(self) -> None:
        if self._watermarks_ready:
            return
        with closing(
            open_sqlite(
                self._semantic_db_path,
                wal=True,
                guard_name="semantic-sync",
            )
        ) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS semantic_sync_watermarks (
                    archive_id TEXT PRIMARY KEY,
                    last_server_sequence INTEGER NOT NULL DEFAULT 0,
                    last_transcript_sequence INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()
        self._watermarks_ready = True

    def _open_metadata_ro(self) -> sqlite3.Connection | None:
        if not self._metadata_db_path.is_file():
            return None
        conn = open_sqlite(
            self._metadata_db_path,
            read_only=True,
            busy_timeout_ms=5_000,
            guard_name="semantic-backfill",
        )
        conn.execute("PRAGMA query_only = ON")
        return conn

    def _clear_active_download_progress_locked(self) -> None:
        if (
            self._download_progress is not None
            and self._download_progress.state in ("downloading", "verifying")
        ):
            self._download_progress = None

    def _on_download_progress(self, progress: ModelDownloadProgress) -> None:
        if self._changing.is_set() and progress.state in ("downloading", "verifying"):
            raise SemanticDisabledError("semantic provider is stopping")
        with self._state_lock:
            if progress.state == "failed":
                self._download_progress = None
                return
            self._download_progress = progress
            if (
                progress.state in ("downloading", "verifying")
                and self._last_error_code
                in ("SEMANTIC_MODEL_DOWNLOAD_FAILED", "SEMANTIC_UNAVAILABLE")
                and self._space_mismatch_error is None
            ):
                self._last_error_code = None

    def _build_provider(
        self,
        config: SemanticRuntimeConfig,
        *,
        track_download_progress: bool = True,
    ) -> EmbeddingProvider:
        if self._custom_provider_factory is not None:
            callback: Callable[[ModelDownloadProgress], None] = (
                self._on_download_progress if track_download_progress else (lambda _p: None)
            )
            return self._custom_provider_factory(config, callback)
        if config.provider == "builtin_onnx":
            mirror = config.model_mirror_url or DEFAULT_MODEL_MIRROR_URL
            spec = OnnxModelSpec(mirror_base_url=mirror)
            return OnnxBgeBaseProvider(
                self._models_dir,
                spec=spec,
                monotonic=self._monotonic,
                progress_callback=self._on_download_progress if track_download_progress else None,
            )
        if config.provider == "openai_compatible_api":
            if not config.api_base_url or not config.api_model:
                raise SemanticConfigInvalidError(
                    "api_base_url and api_model are required for openai_compatible_api"
                )
            bge_relay = _is_bge_base_zh_model(config.api_model)
            return OpenAICompatibleApiProvider(
                base_url=config.api_base_url,
                model=config.api_model,
                api_key=config.api_key,
                model_family=BGE_BASE_ZH_MODEL_FAMILY if bge_relay else None,
                query_prefix=BGE_BASE_ZH_QUERY_PREFIX if bge_relay else "",
                timeout_seconds=float(config.api_timeout_seconds),
                max_batch_size=_API_EMBED_BATCH_SIZE,
                max_concurrency=config.api_max_concurrency,
                allow_private_http=True,
                allowed_private_hosts=self._allowed_semantic_hosts,
            )
        raise SemanticDisabledError("semantic retrieval is disabled")

    @staticmethod
    def _provider_cache_key(config: SemanticRuntimeConfig) -> tuple[object, ...]:
        return (
            config.provider,
            config.api_base_url,
            config.api_model,
            config.api_key,
            config.api_timeout_seconds,
            config.api_max_concurrency,
            config.model_mirror_url,
        )

    def _get_or_build_provider(self, config: SemanticRuntimeConfig) -> EmbeddingProvider:
        key = self._provider_cache_key(config)
        with self._state_lock:
            if self._provider is not None and self._provider_key == key:
                return self._provider
            old = self._provider
            self._provider = None
            self._provider_key = None
            self._verified_space_id = None
            if old is not None:
                old.close()
            provider = self._build_provider(config)
            self._provider = provider
            self._provider_key = key
            return provider

    def _dispose_provider(self) -> None:
        with self._state_lock:
            if self._store is not None:
                self._store.release_query_cache()
            old = self._provider
            self._provider = None
            self._provider_key = None
            self._verified_space_id = None
            self._download_progress = None
        if old is not None:
            old.close()

    def _ensure_provider_compatible(
        self,
        provider: EmbeddingProvider,
        *,
        config: SemanticRuntimeConfig,
        store: SemanticStore,
        initialize_if_unset: bool,
    ) -> VectorSpaceSignature:
        space_meta = store.get_space_meta()
        with self._state_lock:
            if (
                space_meta is not None
                and self._verified_space_id == space_meta[0].vector_space_id
            ):
                return space_meta[0]

        observed = probe_provider(provider)
        if space_meta is None:
            if initialize_if_unset:
                store.ensure_vector_space(
                    observed,
                    min_score_threshold=config.min_score_threshold,
                    now=self._now(),
                )
            with self._state_lock:
                self._verified_space_id = observed.vector_space_id
                self._space_mismatch_error = None
                self._last_error_code = None
                self._clear_active_download_progress_locked()
            return observed

        expected_sig, existing_threshold = space_meta
        require_compatible(expected_sig, observed)
        if abs(existing_threshold - config.min_score_threshold) > 1e-6:
            store.ensure_vector_space(
                expected_sig,
                min_score_threshold=config.min_score_threshold,
                now=self._now(),
            )
        with self._state_lock:
            self._verified_space_id = expected_sig.vector_space_id
            self._space_mismatch_error = None
            self._last_error_code = None
            self._clear_active_download_progress_locked()
        return expected_sig

    def _active_vector_space_id(self) -> str | None:
        store = self._get_store_if_exists()
        if store is None:
            return None
        meta = store.get_space_meta()
        return None if meta is None else meta[0].vector_space_id

    def _has_builtin_model_files(self) -> bool:
        model_dir = self._models_dir / BGE_BASE_ZH_MODEL_FAMILY
        model_path = model_dir / "model.onnx"
        tokenizer_path = model_dir / "tokenizer.json"
        return (
            model_path.is_file()
            and tokenizer_path.is_file()
            and model_path.stat().st_size > 0
            and tokenizer_path.stat().st_size > 0
        )

    def _model_downloaded_flag(self, summary: SemanticConfigSummary) -> bool:
        if summary.provider != "builtin_onnx":
            return False
        return self._has_builtin_model_files()

    def get_config(self) -> dict[str, object]:
        summary = self._config_store.summary()
        return {
            "enabled": summary.enabled,
            "provider": summary.provider,
            "credentials_readable": summary.credentials_readable,
            "has_api_key": summary.has_api_key,
            "api_base_url": summary.api_base_url,
            "api_model": summary.api_model,
            "api_key_hint": summary.api_key_hint,
            "api_timeout_seconds": summary.api_timeout_seconds,
            "api_max_concurrency": summary.api_max_concurrency,
            "model_mirror_url": summary.model_mirror_url,
            "min_score_threshold": summary.min_score_threshold,
            "active_vector_space_id": self._active_vector_space_id(),
            "updated_at": summary.updated_at,
        }

    def test_config(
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
        min_score_threshold: float = 0.45,
    ) -> dict[str, object]:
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
            require_active_provider_when_enabled=False,
            allowed_private_hosts=self._allowed_semantic_hosts,
        )
        if validated.provider == "disabled":
            raise SemanticConfigInvalidError("cannot test a disabled semantic provider")

        resolved_key = self._config_store.resolve_candidate_api_key(
            provider=validated.provider,
            api_base_url=validated.api_base_url,
            api_key=validated.api_key,
        )
        candidate_cfg = SemanticRuntimeConfig(
            enabled=True,
            provider=validated.provider,
            api_base_url=validated.api_base_url,
            api_model=validated.api_model,
            api_key=resolved_key,
            api_timeout_seconds=validated.api_timeout_seconds,
            api_max_concurrency=validated.api_max_concurrency,
            model_mirror_url=validated.model_mirror_url,
            min_score_threshold=validated.min_score_threshold,
        )

        store = self._get_store_if_exists()
        space_meta = None if store is None else store.get_space_meta()
        current_space_id = None if space_meta is None else space_meta[0].vector_space_id
        current_dim = None if space_meta is None else space_meta[0].dim

        candidate = self._build_provider(candidate_cfg, track_download_progress=False)
        try:
            observed = probe_provider(candidate)
        except SemanticError as exc:
            return {
                "reachable": False,
                "space_compatible": False,
                "target_vector_space_id": None,
                "target_dim": None,
                "current_vector_space_id": current_space_id,
                "current_dim": current_dim,
                "canary_cosine": None,
                "requires_rebuild": False,
                "failure_code": _error_code_for_exception(exc),
            }
        finally:
            candidate.close()

        if space_meta is None:
            return {
                "reachable": True,
                "space_compatible": True,
                "target_vector_space_id": observed.vector_space_id,
                "target_dim": observed.dim,
                "current_vector_space_id": None,
                "current_dim": None,
                "canary_cosine": 1.0,
                "requires_rebuild": False,
                "failure_code": None,
            }

        compat = verify_compatibility(space_meta[0], observed)
        return {
            "reachable": True,
            "space_compatible": compat.compatible,
            "target_vector_space_id": observed.vector_space_id,
            "target_dim": observed.dim,
            "current_vector_space_id": current_space_id,
            "current_dim": current_dim,
            "canary_cosine": compat.cosine,
            "requires_rebuild": not compat.compatible,
            "failure_code": None if compat.compatible else "SEMANTIC_SPACE_MISMATCH",
        }

    def update_config(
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
        min_score_threshold: float = 0.45,
        confirm_rebuild_on_mismatch: bool = False,
    ) -> dict[str, object]:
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
            allowed_private_hosts=self._allowed_semantic_hosts,
        )

        with self._exclusive_generation():
            # Resolve key before mutating store/index so unreadable old keys fail closed.
            resolved_key = self._config_store.resolve_candidate_api_key(
                provider=validated.provider,
                api_base_url=validated.api_base_url,
                api_key=validated.api_key,
            )

            store = self._get_store_if_exists()
            space_meta = None if store is None else store.get_space_meta()
            reset_needed = False

            if (
                validated.enabled
                and validated.provider != "disabled"
                and space_meta is not None
            ):
                expected_sig, _ = space_meta
                if confirm_rebuild_on_mismatch:
                    reset_needed = True
                else:
                    if validated.provider == "builtin_onnx":
                        if expected_sig.dim != BGE_BASE_ZH_DIM:
                            raise SemanticSpaceMismatchError(
                                "target builtin ONNX dim mismatches existing index",
                                expected_space_id=expected_sig.vector_space_id,
                                observed_space_id=BGE_BASE_ZH_VECTOR_SPACE_ID,
                                expected_dim=expected_sig.dim,
                                observed_dim=BGE_BASE_ZH_DIM,
                                cosine=None,
                            )
                        if self._has_builtin_model_files():
                            candidate = self._build_provider(
                                SemanticRuntimeConfig(
                                    enabled=True,
                                    provider="builtin_onnx",
                                    model_mirror_url=validated.model_mirror_url,
                                    min_score_threshold=validated.min_score_threshold,
                                ),
                                track_download_progress=False,
                            )
                            try:
                                observed = probe_provider(candidate)
                                require_compatible(expected_sig, observed)
                            finally:
                                candidate.close()
                        elif expected_sig.model_family != BGE_BASE_ZH_MODEL_FAMILY:
                            raise SemanticSpaceMismatchError(
                                "target builtin ONNX family mismatches existing index",
                                expected_space_id=expected_sig.vector_space_id,
                                observed_space_id=BGE_BASE_ZH_VECTOR_SPACE_ID,
                                expected_dim=expected_sig.dim,
                                observed_dim=BGE_BASE_ZH_DIM,
                                cosine=None,
                            )
                    else:
                        candidate = self._build_provider(
                            SemanticRuntimeConfig(
                                enabled=True,
                                provider="openai_compatible_api",
                                api_base_url=validated.api_base_url,
                                api_model=validated.api_model,
                                api_key=resolved_key,
                                api_timeout_seconds=validated.api_timeout_seconds,
                                api_max_concurrency=validated.api_max_concurrency,
                                min_score_threshold=validated.min_score_threshold,
                            ),
                            track_download_progress=False,
                        )
                        try:
                            observed = probe_provider(candidate)
                            require_compatible(expected_sig, observed)
                        finally:
                            candidate.close()

            saved = self._config_store.save(
                enabled=validated.enabled,
                provider=validated.provider,
                api_base_url=validated.api_base_url,
                api_model=validated.api_model,
                api_key=validated.api_key,
                api_timeout_seconds=validated.api_timeout_seconds,
                api_max_concurrency=validated.api_max_concurrency,
                model_mirror_url=validated.model_mirror_url,
                min_score_threshold=validated.min_score_threshold,
                paused=False if reset_needed or not validated.enabled else None,
                allowed_private_hosts=self._allowed_semantic_hosts,
            )

            if reset_needed and store is not None:
                self._reset_store_and_watermarks(store)

            with self._state_lock:
                self._space_mismatch_error = None
                self._last_error_code = None
                self._verified_space_id = None

            self._dispose_provider()
            if not saved.configured:
                self._reset_scheduler_if_needed()

        return self.get_config()

    def _reset_store_and_watermarks(self, store: SemanticStore) -> None:
        with self._backfill_lock:
            store.reset_index(None, now=self._now())
            self._ensure_watermark_table()
            with closing(
                open_sqlite(
                    self._semantic_db_path,
                    wal=True,
                    guard_name="semantic-sync",
                )
            ) as conn:
                conn.execute("DELETE FROM semantic_sync_watermarks")
                conn.commit()
            fav_cache = self._semantic_db_path.with_name("semantic-favorites.sqlite")
            for suffix in ("", "-wal", "-shm"):
                candidate = Path(f"{fav_cache}{suffix}")
                try:
                    if candidate.exists() and not candidate.is_symlink():
                        candidate.unlink()
                except OSError:
                    continue

    def rebuild(
        self,
        archive_id: str | None,
        *,
        confirm: bool,
        action: Literal["rebuild", "pause", "resume"] = "rebuild",
    ) -> dict[str, object]:
        if confirm is not True:
            raise SemanticConfigInvalidError("confirm must be true")
        if action not in ("rebuild", "pause", "resume"):
            raise SemanticConfigInvalidError("invalid semantic rebuild action")

        with self._exclusive_generation():
            summary = self._config_store.summary()
            if not summary.credentials_readable:
                raise SemanticConfigUnreadableError(
                    "stored semantic credentials cannot be decrypted"
                )
            if not summary.enabled or summary.provider == "disabled":
                raise SemanticDisabledError("semantic retrieval is disabled")

            if action in ("pause", "resume"):
                self._config_store.set_paused(action == "pause")
            else:
                store = self._get_or_create_store()
                self._reset_store_and_watermarks(store)
                self._config_store.set_paused(False)
                with self._state_lock:
                    self._space_mismatch_error = None
                    self._last_error_code = None
                self._dispose_provider()
        return self.get_status(archive_id)

    def _archive_message_stats(
        self,
        archive_id: str,
        cursor_created_at: int | None,
    ) -> tuple[int, int]:
        """Return `(total_messages, covered_messages)` via read-only `metadata.sqlite`."""
        conn = self._open_metadata_ro()
        if conn is None:
            return 0, 0
        with closing(conn):
            row = conn.execute(
                "SELECT message_count FROM archive_stats WHERE archive_id = ?",
                (archive_id,),
            ).fetchone()
            total_messages = 0 if row is None else int(row["message_count"])
            if total_messages <= 0:
                return 0, 0
            if cursor_created_at is None:
                return total_messages, 0
            covered_row = conn.execute(
                "SELECT COUNT(*) FROM archive_records "
                "WHERE archive_id = ? AND created_at >= ?",
                (archive_id, cursor_created_at),
            ).fetchone()
            covered = 0 if covered_row is None else int(covered_row[0])
            return total_messages, min(total_messages, covered)

    def get_status(self, archive_id: str | None) -> dict[str, object]:
        summary = self._config_store.summary()
        store = self._get_store_if_exists()
        space_meta = None if store is None else store.get_space_meta()
        backfill = (
            None
            if store is None or archive_id is None
            else store.get_backfill_state(archive_id)
        )
        indexed_chunks = (
            0
            if store is None
            else (
                store.count_chunks(archive_id)
                if archive_id is not None
                else store.count_chunks()
            )
        )
        covered_until = None if backfill is None else backfill.covered_until_created_at
        caught_up = (backfill is not None and backfill.status == "ready" and archive_id is not None
                     and store is not None and self._is_caught_up(archive_id, store))

        with self._state_lock:
            mismatch = self._space_mismatch_error
            last_error = self._last_error_code
            dl_progress = self._download_progress
            provider = self._provider

        model_loaded = (
            bool(provider.is_loaded)
            if isinstance(provider, OnnxBgeBaseProvider)
            else False
        )
        model_downloaded = self._model_downloaded_flag(summary)

        estimated_total: int | None = None
        indexed_ratio = 0.0
        if caught_up:
            estimated_total = indexed_chunks
            indexed_ratio = 1.0
        elif archive_id is not None:
            total_messages, covered_messages = self._archive_message_stats(archive_id, covered_until)
            if not total_messages:
                estimated_total = 0
            elif indexed_chunks and 0 < covered_messages < total_messages:
                estimated_total = max(indexed_chunks, round(indexed_chunks * total_messages / covered_messages))
                indexed_ratio = min(0.99, indexed_chunks / estimated_total)
            else:
                estimated_total = max(indexed_chunks, max(1, total_messages // 4))
                indexed_ratio = min(0.99, indexed_chunks / estimated_total)

        state: SemanticStatusKind
        reported_error: str | None = last_error
        if not summary.credentials_readable:
            state = "degraded"
            reported_error = "SEMANTIC_CONFIG_UNREADABLE"
        elif not summary.enabled or summary.provider == "disabled":
            state = "disabled"
            reported_error = None
        elif mismatch is not None:
            state = "space_mismatch"
            reported_error = "SEMANTIC_SPACE_MISMATCH"
        elif last_error is not None:
            state = "degraded"
        elif dl_progress is not None and dl_progress.state in ("downloading", "verifying"):
            state = "model_downloading"
        elif caught_up:
            state = "ready"
        else:
            state = "building"

        dl_bytes: int | None = None
        dl_total: int | None = None
        if (
            state == "model_downloading"
            and dl_progress is not None
            and dl_progress.state in ("downloading", "verifying")
        ):
            dl_bytes = max(0, dl_progress.downloaded_bytes)
            dl_total = (
                None if dl_progress.total_bytes is None else max(0, dl_progress.total_bytes)
            )

        return {
            "enabled": summary.enabled,
            "provider": summary.provider,
            "state": state,
            "model_downloaded": model_downloaded,
            "download_progress_bytes": dl_bytes,
            "download_total_bytes": dl_total,
            "indexed_chunks": indexed_chunks,
            "estimated_total_chunks": estimated_total,
            "indexed_ratio": round(max(0.0, min(1.0, indexed_ratio)), 4),
            "covered_until": covered_until,
            "vector_space_id": None if space_meta is None else space_meta[0].vector_space_id,
            "model_loaded": model_loaded,
            "paused": summary.paused,
            "last_error_code": reported_error,
        }

    def embed_texts(
        self,
        archive_id: str,
        *,
        texts: Sequence[str],
        purpose: EmbeddingPurpose = "passage",
        priority: InferencePriority = "interactive",
        encoding: Literal["float32", "int8_base64"] = "float32",
    ) -> dict[str, object]:
        with self._serving_generation():
            del archive_id
            if purpose not in ("query", "passage"):
                raise SemanticQueryInvalidError("invalid embedding purpose")
            if priority not in ("interactive", "backfill"):
                raise SemanticQueryInvalidError("invalid embedding priority")
            if encoding not in ("float32", "int8_base64"):
                raise SemanticQueryInvalidError("invalid embedding encoding")
            if not texts:
                raise SemanticQueryInvalidError("texts must not be empty")
            if len(texts) > _MAX_BACKFILL_EMBED_TEXTS:
                raise SemanticQueryInvalidError("texts exceeds maximum batch size")
            if priority == "interactive" and len(texts) > _MAX_INTERACTIVE_EMBED_TEXTS:
                raise SemanticQueryInvalidError("interactive embeddings support at most 4 texts")
            for text in texts:
                if not text or len(text) > _MAX_EMBED_TEXT_LENGTH:
                    raise SemanticQueryInvalidError("each text must be 1..1000 characters")

            summary = self._config_store.summary()
            if not summary.credentials_readable:
                raise SemanticConfigUnreadableError("stored semantic credentials cannot be decrypted")
            if not summary.enabled or summary.provider == "disabled":
                raise SemanticDisabledError("semantic retrieval is disabled")

            runtime_cfg = self._config_store.load_runtime_config()
            try:
                provider = self._get_or_build_provider(runtime_cfg)
                self._ensure_reaper_started()

                vectors = self._scheduler.embed(
                    provider,
                    texts,
                    purpose=purpose,
                    priority=priority,
                )
            except SemanticBusyError:
                raise
            except SemanticModelDownloadError:
                with self._state_lock:
                    self._download_progress = None
                    if self._space_mismatch_error is None:
                        self._last_error_code = "SEMANTIC_MODEL_DOWNLOAD_FAILED"
                raise
            except Exception:
                with self._state_lock:
                    self._clear_active_download_progress_locked()
                raise
            with self._state_lock:
                self._clear_active_download_progress_locked()
            if not vectors or len(vectors) != len(texts):
                raise SemanticUnavailableError("embedding provider returned unexpected vector count")
            with self._state_lock:
                if self._space_mismatch_error is None:
                    self._last_error_code = None
            dim = len(vectors[0])
            space_id = provider.vector_space_id

            if encoding == "int8_base64":
                encoded_vectors: list[str] = []
                scales: list[float] = []
                for vec in vectors:
                    q_bytes, scale = quantize_int8(vec)
                    encoded_vectors.append(base64.b64encode(q_bytes).decode("ascii"))
                    scales.append(scale)
                return {
                    "vector_space_id": space_id,
                    "dim": dim,
                    "encoding": "int8_base64",
                    "embeddings": encoded_vectors,
                    "scales": scales,
                }

            return {
                "vector_space_id": space_id,
                "dim": dim,
                "encoding": "float32",
                "embeddings": vectors,
            }

    def _translate_read_filters(
        self,
        archive_id: str,
        *,
        source_account_id: str | None,
        conversation_ids: Sequence[str] | None,
    ) -> tuple[str | None, tuple[str, ...]]:
        if source_account_id == "":
            raise SemanticQueryInvalidError("source_account_id must not be empty")
        conv_tuple = tuple(dict.fromkeys(conversation_ids or ()))
        if len(conv_tuple) > _MAX_CONVERSATION_FILTERS:
            raise SemanticQueryInvalidError("too many conversation_id filters")

        conn = self._open_metadata_ro()
        if conn is None:
            return source_account_id, conv_tuple

        with closing(conn):
            resolved_account = source_account_id
            if source_account_id is not None:
                row = conn.execute(
                    "SELECT primary_account_id FROM archive_account_links "
                    "WHERE archive_id = ? AND source_account_id = ?",
                    (archive_id, source_account_id),
                ).fetchone()
                if row is not None:
                    resolved_account = str(row["primary_account_id"])

            resolved_convs: list[str] = []
            if conv_tuple:
                conv_json = json.dumps(list(conv_tuple), ensure_ascii=False)
                mapping: dict[str, str] = {}
                for row in conn.execute(
                    """
                    SELECT conversation_id, primary_conversation_id
                    FROM archive_conversation_links
                    WHERE archive_id = ?
                      AND conversation_id IN (SELECT value FROM json_each(?))
                    """,
                    (archive_id, conv_json),
                ).fetchall():
                    mapping[str(row["conversation_id"])] = str(
                        row["primary_conversation_id"]
                    )
                for cid in conv_tuple:
                    resolved_convs.append(mapping.get(cid, cid))
                resolved_convs = list(dict.fromkeys(resolved_convs))
            return resolved_account, tuple(resolved_convs)

    def _hydrate_hit(
        self,
        conn: sqlite3.Connection | None,
        archive_id: str,
        hit: StoredChunkHit,
        query: str,
        *,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> dict[str, object] | None:
        chunk_messages: list[ChunkMessage] = []
        if conn is not None and hit.message_keys:
            keys_json = json.dumps(list(hit.message_keys), ensure_ascii=False)
            rows = conn.execute(
                """
                SELECT r.record_key, r.conversation_id, r.created_at, r.content_text,
                       r.content_sha256, r.server_sequence, r.sender_uid,
                       r.sender_display_name, r.is_self, r.message_type,
                       r.app_card_json, r.reply_to_key, r.source_sequence,
                       r.source_local_id, r.attachment_refs, r.source_account_id,
                       t.text AS transcript_text, t.engine AS transcript_engine,
                       t.low_confidence AS transcript_low_confidence,
                       CASE WHEN r.reply_to_key IS NOT NULL THEN (
                           SELECT p.content_text
                           FROM archive_records AS p
                           WHERE p.archive_id = r.archive_id
                             AND p.record_key = r.reply_to_key
                             AND p.conversation_id = r.conversation_id
                             AND COALESCE(p.source_account_id, '') = COALESCE(r.source_account_id, '')
                           LIMIT 1
                       ) END AS reply_preview_text,
                       CASE WHEN r.reply_to_key IS NOT NULL THEN (
                           SELECT p.message_type
                           FROM archive_records AS p
                           WHERE p.archive_id = r.archive_id
                             AND p.record_key = r.reply_to_key
                             AND p.conversation_id = r.conversation_id
                             AND COALESCE(p.source_account_id, '') = COALESCE(r.source_account_id, '')
                           LIMIT 1
                       ) END AS reply_preview_type
                FROM archive_records AS r
                LEFT JOIN archive_transcripts AS t
                  ON t.archive_id = r.archive_id
                 AND t.record_key = r.record_key
                 AND (r.message_type IS NULL OR r.message_type = 'audio')
                WHERE r.archive_id = ?
                  AND r.record_key IN (SELECT value FROM json_each(?))
                ORDER BY r.created_at ASC, r.source_sequence ASC,
                         r.source_local_id ASC, r.record_key ASC
                """,
                (archive_id, keys_json),
            ).fetchall()
            for row in rows:
                record = _row_to_stored_record(row)
                msg_text = extract_message_text(record)
                if msg_text is None:
                    continue
                if hit.message_count == 1:
                    msg_text = hit.text
                chunk_messages.append(
                    ChunkMessage(
                        record_key=record.record_key,
                        created_at=record.created_at,
                        source_sequence=record.source_sequence,
                        source_local_id=record.source_local_id,
                        text=msg_text,
                        sender_uid=record.sender_uid,
                        sender_display_name=record.sender_display_name,
                        is_self=bool(record.is_self),
                        message_type=record.message_type,
                    )
                )

        if date_from is not None or date_to is not None:
            chunk_messages = clip_messages_for_query(
                chunk_messages, query, date_from=date_from, date_to=date_to,
            )
            if not chunk_messages:
                return None

        if not chunk_messages:
            chunk_messages = [
                ChunkMessage(
                    record_key=hit.anchor_record_key,
                    created_at=hit.start_created_at,
                    source_sequence=0,
                    source_local_id=0,
                    text=hit.text,
                )
            ]

        effective_start_ts = chunk_messages[0].created_at if (date_from is not None or date_to is not None) else hit.start_created_at
        effective_end_ts = chunk_messages[-1].created_at if (date_from is not None or date_to is not None) else hit.end_created_at
        effective_start_key = chunk_messages[0].record_key if (date_from is not None or date_to is not None) else hit.start_record_key
        effective_end_key = chunk_messages[-1].record_key if (date_from is not None or date_to is not None) else hit.end_record_key
        effective_msg_count = len(chunk_messages) if (date_from is not None or date_to is not None) else max(1, hit.message_count)

        created_at_by_key = {m.record_key: m.created_at for m in chunk_messages}
        snippet = select_snippet(chunk_messages, query)
        core_lines = [line.text for line in snippet.lines if line.is_core]
        core_text = "\n".join(core_lines) if core_lines else snippet.preview_text

        preview_messages = [
            {
                "record_key": line.record_key,
                "sender_display_name": line.sender_display_name,
                "created_at": created_at_by_key.get(line.record_key, effective_start_ts),
                "text": line.text,
                "is_core": line.is_core,
                "matched_substrings": [
                    {"start": span.start, "end": span.end}
                    for span in line.overlap_spans
                ],
            }
            for line in snippet.lines
        ]

        return {
            "chunk_id": hit.chunk_id,
            "conversation_id": hit.conversation_id,
            "source_account_id": hit.source_account_id or None,
            "start_created_at": effective_start_ts,
            "end_created_at": effective_end_ts,
            "anchor_record_key": snippet.anchor_record_key or effective_start_key,
            "anchor_message_range": {
                "start_record_key": effective_start_key,
                "end_record_key": effective_end_key,
                "message_count": max(1, effective_msg_count),
            },
            "snippet": snippet.preview_text,
            "core_text": core_text,
            "preview_messages": preview_messages,
            "score": max(-1.0, min(1.0, float(hit.score))),
            "relevance_tier": hit.relevance_tier,
            "matched_substrings": [
                {"start": span.start, "end": span.end}
                for span in snippet.overlap_spans
            ],
        }

    def semantic_search(
        self,
        archive_id: str,
        *,
        q: str,
        source_account_id: str | None = None,
        conversation_ids: Sequence[str] | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
        limit: int = 10,
        device_facing: bool = False,
    ) -> dict[str, object]:
        with self._serving_generation():
            started = self._monotonic()

            def _elapsed_ms() -> int:
                return max(0, int((self._monotonic() - started) * 1000))

            cleaned_q = q.strip()
            if not cleaned_q or len(q) > 512:
                raise SemanticQueryInvalidError("query must be 1..512 characters")
            if limit < 1 or limit > 50:
                raise SemanticQueryInvalidError("limit must be between 1 and 50")

            resolved_account, resolved_convs = self._translate_read_filters(
                archive_id,
                source_account_id=source_account_id,
                conversation_ids=conversation_ids,
            )

            status = self.get_status(archive_id)
            status_state = cast(str, status["state"])
            indexed_ratio = float(cast(float, status["indexed_ratio"]))
            covered_until = cast(int | None, status["covered_until"])
            vector_space_id = cast(str | None, status["vector_space_id"])

            def _page_status(raw_state: str) -> str:
                if raw_state == "space_mismatch":
                    return "degraded"
                return raw_state

            err_code = cast(str | None, status["last_error_code"])
            if status_state in ("disabled", "model_downloading", "space_mismatch") or (
                status_state == "degraded" and err_code == "SEMANTIC_CONFIG_UNREADABLE"
            ):
                if device_facing and err_code in (
                    "SEMANTIC_MODEL_DOWNLOAD_FAILED",
                    "SEMANTIC_CONFIG_UNREADABLE",
                ):
                    err_code = "SEMANTIC_UNAVAILABLE"
                return {
                    "items": [],
                    "semantic_status": _page_status(status_state),
                    "indexed_ratio": indexed_ratio,
                    "covered_until": covered_until,
                    "elapsed_ms": _elapsed_ms(),
                    "vector_space_id": vector_space_id,
                    "error_code": err_code,
                }

            summary = self._config_store.summary()
            if (
                summary.provider == "builtin_onnx"
                and self._custom_provider_factory is None
                and OnnxBgeBaseProvider is _REAL_ONNX_PROVIDER
                and not self._model_downloaded_flag(summary)
            ):
                if status_state == "degraded":
                    reported_err = (
                        "SEMANTIC_UNAVAILABLE"
                        if device_facing
                        else (err_code or "SEMANTIC_UNAVAILABLE")
                    )
                    return {
                        "items": [],
                        "semantic_status": "degraded",
                        "indexed_ratio": indexed_ratio,
                        "covered_until": covered_until,
                        "elapsed_ms": _elapsed_ms(),
                        "vector_space_id": vector_space_id,
                        "error_code": reported_err,
                    }
                return {
                    "items": [],
                    "semantic_status": "model_downloading",
                    "indexed_ratio": indexed_ratio,
                    "covered_until": covered_until,
                    "elapsed_ms": _elapsed_ms(),
                    "vector_space_id": vector_space_id,
                    "error_code": None,
                }

            try:
                runtime_cfg = self._config_store.load_runtime_config()
                provider = self._get_or_build_provider(runtime_cfg)
                self._ensure_reaper_started()
                store = self._get_store_if_exists()
                if store is not None:
                    self._ensure_provider_compatible(
                        provider,
                        config=runtime_cfg,
                        store=store,
                        initialize_if_unset=False,
                    )
                query_vecs = self._scheduler.embed(
                    provider,
                    [cleaned_q],
                    purpose="query",
                    priority="interactive",
                )
            except SemanticBusyError:
                raise
            except SemanticError as exc:
                with self._state_lock:
                    if isinstance(exc, SemanticSpaceMismatchError):
                        self._space_mismatch_error = exc
                        self._last_error_code = "SEMANTIC_SPACE_MISMATCH"
                        self._verified_space_id = None
                        self._clear_active_download_progress_locked()
                    elif isinstance(exc, SemanticModelDownloadError):
                        self._download_progress = None
                        if self._space_mismatch_error is None:
                            self._last_error_code = "SEMANTIC_MODEL_DOWNLOAD_FAILED"
                    else:
                        self._clear_active_download_progress_locked()
                return {
                    "items": [],
                    "semantic_status": "degraded",
                    "indexed_ratio": indexed_ratio,
                    "covered_until": covered_until,
                    "elapsed_ms": _elapsed_ms(),
                    "vector_space_id": vector_space_id,
                    "error_code": _error_code_for_exception(exc, device_facing=device_facing),
                }
            except Exception:
                with self._state_lock:
                    self._clear_active_download_progress_locked()
                raise

            with self._state_lock:
                self._clear_active_download_progress_locked()
                if self._space_mismatch_error is None:
                    self._last_error_code = None

            if store is None or store.get_space_meta() is None:
                refreshed_empty = self.get_status(archive_id)
                return {
                    "items": [],
                    "semantic_status": _page_status(cast(str, refreshed_empty["state"])),
                    "indexed_ratio": float(cast(float, refreshed_empty["indexed_ratio"])),
                    "covered_until": cast(int | None, refreshed_empty["covered_until"]),
                    "elapsed_ms": _elapsed_ms(),
                    "vector_space_id": cast(str | None, refreshed_empty["vector_space_id"]),
                    "error_code": None,
                }

            q_vec = query_vecs[0]
            min_score = runtime_cfg.min_score_threshold
            fetch_limit = semantic_fetch_limit(limit)
            try:
                if not resolved_convs:
                    hits = store.search(
                        archive_id=archive_id,
                        query_vector=q_vec,
                        source_account_id=resolved_account,
                        conversation_id=None,
                        date_from=date_from,
                        date_to=date_to,
                        limit=fetch_limit,
                        min_score=min_score,
                    )
                else:
                    merged_by_id: dict[str, StoredChunkHit] = {}
                    for cid in resolved_convs:
                        for hit in store.search(
                            archive_id=archive_id,
                            query_vector=q_vec,
                            source_account_id=resolved_account,
                            conversation_id=cid,
                            date_from=date_from,
                            date_to=date_to,
                            limit=fetch_limit,
                            min_score=min_score,
                        ):
                            prev = merged_by_id.get(hit.chunk_id)
                            if prev is None or hit.score > prev.score:
                                merged_by_id[hit.chunk_id] = hit
                    hits = sorted(
                        merged_by_id.values(),
                        key=lambda item: (-item.score, -item.end_created_at, item.chunk_id),
                    )
            except SemanticSpaceMismatchError as exc:
                with self._state_lock:
                    self._space_mismatch_error = exc
                    self._last_error_code = "SEMANTIC_SPACE_MISMATCH"
                    self._verified_space_id = None
                return {
                    "items": [],
                    "semantic_status": "degraded",
                    "indexed_ratio": indexed_ratio,
                    "covered_until": covered_until,
                    "elapsed_ms": _elapsed_ms(),
                    "vector_space_id": vector_space_id,
                    "error_code": "SEMANTIC_SPACE_MISMATCH",
                }

            meta_conn = self._open_metadata_ro()
            try:
                deduper = SemanticHitDeduplicator()
                hydrated: list[dict[str, object]] = []
                for hit in hits:
                    if deduper.is_duplicate(hit):
                        continue
                    item = self._hydrate_hit(
                        meta_conn,
                        archive_id,
                        hit,
                        cleaned_q,
                        date_from=date_from,
                        date_to=date_to,
                    )
                    if item is None:
                        continue
                    raw_anchor = item.get("anchor_record_key")
                    resolved_anchor = str(raw_anchor) if isinstance(raw_anchor, str) and raw_anchor else None
                    if deduper.is_duplicate(hit, resolved_anchor=resolved_anchor):
                        continue
                    deduper.accept(hit, resolved_anchor=resolved_anchor)
                    hydrated.append(item)
                    if len(hydrated) >= limit:
                        break
            finally:
                if meta_conn is not None:
                    meta_conn.close()

            refreshed_status = self.get_status(archive_id)
            return {
                "items": hydrated,
                "semantic_status": _page_status(cast(str, refreshed_status["state"])),
                "indexed_ratio": float(cast(float, refreshed_status["indexed_ratio"])),
                "covered_until": cast(int | None, refreshed_status["covered_until"]),
                "elapsed_ms": _elapsed_ms(),
                "vector_space_id": cast(str | None, refreshed_status["vector_space_id"]),
                "error_code": None,
            }

    def notify_dirty(
        self,
        archive_id: str,
        scopes: Sequence[tuple[str | None, str, int]],
    ) -> None:
        """Enqueue dirty windows from post-commit hooks when semantic indexing is active."""
        if not scopes or not self.is_enabled():
            return
        store = self._get_store_if_exists()
        if store is None:
            return
        grouped: dict[tuple[str, str], tuple[int, int]] = {}
        for acct, conv_id, created_at in scopes:
            key = (normalize_account_id(acct), conv_id)
            prev = grouped.get(key)
            if prev is None:
                grouped[key] = (created_at, created_at)
            else:
                grouped[key] = (min(prev[0], created_at), max(prev[1], created_at))
        now_ts = self._now()
        for (norm_acct, conv_id), (min_ts, max_ts) in grouped.items():
            store.enqueue_dirty_window(
                archive_id=archive_id,
                source_account_id=norm_acct,
                conversation_id=conv_id,
                min_created_at=min_ts,
                max_created_at=max_ts,
                reason="dirty_update",
                now=now_ts,
            )
        self._worker.poke()

    def notify_merge_pending(self, archive_id: str) -> None:
        del archive_id
        if self.is_active():
            self._worker.poke()

    def _read_watermarks(self, archive_id: str) -> tuple[int, int]:
        self._ensure_watermark_table()
        with closing(
            open_sqlite(
                self._semantic_db_path,
                read_only=True,
                guard_name="semantic-sync",
            )
        ) as conn:
            row = conn.execute(
                "SELECT last_server_sequence, last_transcript_sequence "
                "FROM semantic_sync_watermarks WHERE archive_id = ?",
                (archive_id,),
            ).fetchone()
        if row is None:
            return 0, 0
        return int(row["last_server_sequence"]), int(row["last_transcript_sequence"])

    def _write_watermarks(
        self,
        archive_id: str,
        *,
        last_server_sequence: int,
        last_transcript_sequence: int,
    ) -> None:
        self._ensure_watermark_table()
        with closing(
            open_sqlite(
                self._semantic_db_path,
                wal=True,
                guard_name="semantic-sync",
            )
        ) as conn:
            conn.execute(
                """
                INSERT INTO semantic_sync_watermarks (
                    archive_id, last_server_sequence, last_transcript_sequence
                ) VALUES (?, ?, ?)
                ON CONFLICT(archive_id) DO UPDATE SET
                    last_server_sequence = MAX(
                        semantic_sync_watermarks.last_server_sequence,
                        excluded.last_server_sequence
                    ),
                    last_transcript_sequence = MAX(
                        semantic_sync_watermarks.last_transcript_sequence,
                        excluded.last_transcript_sequence
                    )
                """,
                (archive_id, last_server_sequence, last_transcript_sequence),
            )
            conn.commit()

    def _expand_session_bounds(
        self,
        meta_conn: sqlite3.Connection,
        *,
        archive_id: str,
        norm_account: str,
        conversation_id: str,
        min_ts: int,
        max_ts: int,
    ) -> tuple[int, int]:
        """Expand `[min_ts, max_ts]` outward along `<= 900s` gaps."""
        left_bound = min_ts
        while True:
            rows = meta_conn.execute(
                """
                SELECT created_at
                FROM archive_records
                WHERE archive_id = ?
                  AND conversation_id = ?
                  AND created_at < ?
                  AND COALESCE(source_account_id, '') = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (archive_id, conversation_id, left_bound, norm_account, _BOUND_WALK_BATCH),
            ).fetchall()
            if not rows:
                break
            gapped = False
            for row in rows:
                ts = int(row["created_at"])
                if left_bound - ts > CHUNK_MAX_GAP_SECONDS:
                    gapped = True
                    break
                left_bound = ts
            if gapped or len(rows) < _BOUND_WALK_BATCH:
                break

        right_bound = max_ts
        while True:
            rows = meta_conn.execute(
                """
                SELECT created_at
                FROM archive_records
                WHERE archive_id = ?
                  AND conversation_id = ?
                  AND created_at > ?
                  AND COALESCE(source_account_id, '') = ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (archive_id, conversation_id, right_bound, norm_account, _BOUND_WALK_BATCH),
            ).fetchall()
            if not rows:
                break
            gapped = False
            for row in rows:
                ts = int(row["created_at"])
                if ts - right_bound > CHUNK_MAX_GAP_SECONDS:
                    gapped = True
                    break
                right_bound = ts
            if gapped or len(rows) < _BOUND_WALK_BATCH:
                break

        return left_bound, right_bound

    def _fetch_scope_records(
        self,
        meta_conn: sqlite3.Connection,
        *,
        archive_id: str,
        norm_account: str,
        conversation_id: str,
        start_ts: int,
        end_ts: int,
    ) -> list[StoredRecord]:
        rows = meta_conn.execute(
            """
            SELECT r.record_key, r.conversation_id, r.created_at, r.content_text,
                   r.content_sha256, r.server_sequence, r.sender_uid,
                   r.sender_display_name, r.is_self, r.message_type,
                   r.app_card_json, r.reply_to_key, r.source_sequence,
                   r.source_local_id, r.attachment_refs, r.source_account_id,
                   t.text AS transcript_text, t.engine AS transcript_engine,
                   t.low_confidence AS transcript_low_confidence,
                   CASE WHEN r.reply_to_key IS NOT NULL THEN (
                       SELECT p.content_text
                       FROM archive_records AS p
                       WHERE p.archive_id = r.archive_id
                         AND p.record_key = r.reply_to_key
                         AND p.conversation_id = r.conversation_id
                         AND COALESCE(p.source_account_id, '') = COALESCE(r.source_account_id, '')
                       LIMIT 1
                   ) END AS reply_preview_text,
                   CASE WHEN r.reply_to_key IS NOT NULL THEN (
                       SELECT p.message_type
                       FROM archive_records AS p
                       WHERE p.archive_id = r.archive_id
                         AND p.record_key = r.reply_to_key
                         AND p.conversation_id = r.conversation_id
                         AND COALESCE(p.source_account_id, '') = COALESCE(r.source_account_id, '')
                       LIMIT 1
                   ) END AS reply_preview_type
            FROM archive_records AS r
            LEFT JOIN archive_transcripts AS t
              ON t.archive_id = r.archive_id
             AND t.record_key = r.record_key
             AND (r.message_type IS NULL OR r.message_type = 'audio')
            WHERE r.archive_id = ?
              AND r.conversation_id = ?
              AND r.created_at >= ?
              AND r.created_at <= ?
              AND COALESCE(r.source_account_id, '') = ?
            ORDER BY r.created_at ASC, r.source_sequence ASC,
                     r.source_local_id ASC, r.record_key ASC
            """,
            (archive_id, conversation_id, start_ts, end_ts, norm_account),
        ).fetchall()
        return [_row_to_stored_record(row) for row in rows]

    def _embed_chunks_backfill(
        self,
        provider: EmbeddingProvider,
        chunks: Sequence[SemanticChunk],
        *,
        stop_event: threading.Event,
    ) -> list[list[float]]:
        if isinstance(provider, OpenAICompatibleApiProvider):
            step_size = min(
                _MAX_API_TURN_BATCH_SIZE,
                max(_EMBED_BATCH_SIZE, provider.max_batch_size * max(1, provider.max_concurrency)),
            )
        else:
            step_size = _EMBED_BATCH_SIZE
        vectors: list[list[float]] = []
        for offset in range(0, len(chunks), step_size):
            if stop_event.is_set() or not self.is_active():
                raise SemanticDisabledError("semantic backfill stopped")
            if self._scheduler.has_interactive_pending():
                stop_event.wait(0.01)
            batch = chunks[offset : offset + step_size]
            texts = [chunk.text for chunk in batch]
            vectors.extend(
                self._scheduler.embed(
                    provider,
                    texts,
                    purpose="passage",
                    priority="backfill",
                )
            )
        return vectors

    def _reconcile_merges(
        self,
        meta_conn: sqlite3.Connection,
        store: SemanticStore,
        archive_id: str,
    ) -> None:
        account_links: dict[str, str] = {
            str(row["source_account_id"]): str(row["primary_account_id"])
            for row in meta_conn.execute(
                "SELECT source_account_id, primary_account_id "
                "FROM archive_account_links "
                "WHERE archive_id = ? AND source_account_id <> primary_account_id",
                (archive_id,),
            ).fetchall()
        }
        conv_links: dict[str, str] = {
            str(row["conversation_id"]): str(row["primary_conversation_id"])
            for row in meta_conn.execute(
                "SELECT conversation_id, primary_conversation_id "
                "FROM archive_conversation_links "
                "WHERE archive_id = ? AND conversation_id <> primary_conversation_id",
                (archive_id,),
            ).fetchall()
        }
        if not account_links and not conv_links:
            return

        loser_scopes: list[tuple[str, str, int, int]] = []
        with closing(
            open_sqlite(
                self._semantic_db_path,
                read_only=True,
                guard_name="semantic-sync",
            )
        ) as sem_conn:
            for row in sem_conn.execute(
                """
                SELECT source_account_id, conversation_id,
                       MIN(start_created_at) AS min_ts,
                       MAX(end_created_at) AS max_ts
                FROM semantic_chunks
                WHERE archive_id = ?
                GROUP BY source_account_id, conversation_id
                """,
                (archive_id,),
            ).fetchall():
                acct = str(row["source_account_id"])
                conv = str(row["conversation_id"])
                if acct in account_links or conv in conv_links:
                    loser_scopes.append(
                        (acct, conv, int(row["min_ts"]), int(row["max_ts"]))
                    )

        now_ts = self._now()
        for loser_acct, loser_conv, min_ts, max_ts in loser_scopes:
            primary_acct = account_links.get(loser_acct, loser_acct)
            primary_conv = conv_links.get(loser_conv, loser_conv)
            store.enqueue_dirty_window(
                archive_id=archive_id,
                source_account_id=primary_acct,
                conversation_id=primary_conv,
                min_created_at=min_ts,
                max_created_at=max_ts,
                reason="merge",
                now=now_ts,
            )
            store.replace_window_chunks(
                archive_id=archive_id,
                source_account_id=loser_acct,
                conversation_id=loser_conv,
                windows=[(-2**62, 2**62)],
                chunks=[],
                vectors=[],
            )

    def _enqueue_incremental_changes(
        self,
        meta_conn: sqlite3.Connection,
        store: SemanticStore,
        archive_id: str,
    ) -> bool:
        last_seq, last_tx_seq = self._read_watermarks(archive_id)
        now_ts = self._now()

        rec_rows = meta_conn.execute(
            """
            SELECT server_sequence, source_account_id, conversation_id, created_at
            FROM archive_records
            WHERE archive_id = ? AND server_sequence > ?
            ORDER BY server_sequence ASC
            LIMIT 500
            """,
            (archive_id, last_seq),
        ).fetchall()

        tx_rows = meta_conn.execute(
            """
            SELECT t.semantic_change_sequence, r.source_account_id, r.conversation_id, r.created_at
            FROM archive_transcripts AS t
            JOIN archive_records AS r
              ON r.archive_id = t.archive_id AND r.record_key = t.record_key
            WHERE t.archive_id = ? AND t.semantic_change_sequence > ?
            ORDER BY t.semantic_change_sequence ASC
            LIMIT 500
            """,
            (archive_id, last_tx_seq),
        ).fetchall()
        grouped: dict[tuple[str, str], tuple[int, int]] = {}
        for row in (*rec_rows, *tx_rows):
            scope = (str(row["source_account_id"] or ""), str(row["conversation_id"]))
            ts = int(row["created_at"])
            low, high = grouped.get(scope, (ts, ts))
            grouped[scope] = min(low, ts), max(high, ts)
        for (account, conversation), (low, high) in grouped.items():
            store.enqueue_dirty_window(
                archive_id=archive_id, source_account_id=account, conversation_id=conversation,
                min_created_at=low, max_created_at=high, reason="incremental", now=now_ts,
            )
        if grouped:
            self._write_watermarks(
                archive_id,
                last_server_sequence=int(rec_rows[-1]["server_sequence"]) if rec_rows else last_seq,
                last_transcript_sequence=int(tx_rows[-1]["semantic_change_sequence"]) if tx_rows else last_tx_seq,
            )
        return len(rec_rows) == 500 or len(tx_rows) == 500

    def _is_caught_up(self, archive_id: str, store: SemanticStore) -> bool:
        if store.pending_dirty_windows(archive_id=archive_id, limit=1):
            return False
        conn = self._open_metadata_ro()
        if conn is None:
            return True
        with closing(conn):
            seq, transcript_seq = self._read_watermarks(archive_id)
            row = conn.execute(
                """
                SELECT EXISTS(SELECT 1 FROM archive_records WHERE archive_id=? AND server_sequence>?)
                    OR EXISTS(SELECT 1 FROM archive_transcripts t JOIN archive_records r
                              ON r.archive_id=t.archive_id AND r.record_key=t.record_key
                              WHERE t.archive_id=? AND t.semantic_change_sequence>?)
                """, (archive_id, seq, archive_id, transcript_seq),
            ).fetchone()
            return not bool(row[0])

    def _embed_scope_chunks_with_reuse(
        self,
        store: SemanticStore,
        provider: EmbeddingProvider,
        *,
        expected_space: VectorSpaceSignature,
        archive_id: str,
        source_account_id: str,
        conversation_id: str,
        windows: Sequence[tuple[int, int]],
        chunks: Sequence[SemanticChunk],
        stop_event: threading.Event,
    ) -> list[tuple[bytes, float]]:
        if not chunks:
            return []
        reusable = store.load_reusable_passage_vectors(
            expected_space_id=expected_space.vector_space_id,
            expected_dim=expected_space.dim,
            archive_id=archive_id,
            source_account_id=source_account_id,
            conversation_id=conversation_id,
            windows=windows,
            texts=[chunk.text for chunk in chunks],
            purpose="passage",
        )
        missing_chunks: list[SemanticChunk] = []
        seen_missing: set[str] = set()
        for chunk in chunks:
            if chunk.text not in reusable and chunk.text not in seen_missing:
                seen_missing.add(chunk.text)
                missing_chunks.append(chunk)
        computed: dict[str, tuple[bytes, float]] = {}
        if missing_chunks:
            new_vectors = self._embed_chunks_backfill(
                provider,
                missing_chunks,
                stop_event=stop_event,
            )
            for chunk, vec in zip(missing_chunks, new_vectors, strict=True):
                if len(vec) != expected_space.dim:
                    raise SemanticSpaceMismatchError(
                        "vector dimension mismatch during backfill",
                        expected_space_id=expected_space.vector_space_id,
                        observed_space_id=f"unknown@{len(vec)}",
                        expected_dim=expected_space.dim,
                        observed_dim=len(vec),
                        cosine=None,
                    )
                computed[chunk.text] = quantize_int8(vec)
        return [
            reusable[chunk.text] if chunk.text in reusable else computed[chunk.text]
            for chunk in chunks
        ]

    def _process_dirty_windows(
        self,
        meta_conn: sqlite3.Connection,
        store: SemanticStore,
        provider: EmbeddingProvider,
        archive_id: str,
        *,
        expected_space: VectorSpaceSignature,
        stop_event: threading.Event,
    ) -> int:
        indexed = 0
        while not stop_event.is_set() and self.is_active():
            dirty = store.pending_dirty_windows(archive_id=archive_id, limit=32)
            if not dirty:
                break
            for win in dirty:
                if stop_event.is_set() or not self.is_active():
                    return indexed
                win_start, win_end = self._expand_session_bounds(
                    meta_conn,
                    archive_id=archive_id,
                    norm_account=win.source_account_id,
                    conversation_id=win.conversation_id,
                    min_ts=win.min_created_at,
                    max_ts=win.max_created_at,
                )
                records = self._fetch_scope_records(
                    meta_conn,
                    archive_id=archive_id,
                    norm_account=win.source_account_id,
                    conversation_id=win.conversation_id,
                    start_ts=win_start,
                    end_ts=win_end,
                )
                bounds, chunks = rechunk_dirty_windows(
                    archive_id=archive_id,
                    source_account_id=win.source_account_id,
                    conversation_id=win.conversation_id,
                    records=records,
                    dirty_ranges=[(win_start, win_end)],
                )
                if not bounds:
                    bounds = [(win_start, win_end)]
                quantized_pairs = self._embed_scope_chunks_with_reuse(
                    store,
                    provider,
                    expected_space=expected_space,
                    archive_id=archive_id,
                    source_account_id=win.source_account_id,
                    conversation_id=win.conversation_id,
                    windows=bounds,
                    chunks=chunks,
                    stop_event=stop_event,
                )
                if stop_event.is_set() or not self.is_active():
                    return indexed
                store.replace_window_quantized_chunks(
                    archive_id=archive_id,
                    source_account_id=win.source_account_id,
                    conversation_id=win.conversation_id,
                    windows=bounds,
                    chunks=chunks,
                    quantized_pairs=quantized_pairs,
                    completed_window=win,
                )
                indexed += len(chunks)
        return indexed

    def run_backfill_pass(
        self,
        *,
        stop_event: threading.Event | None = None,
        page_size: int,
    ) -> int:
        effective_stop = threading.Event() if stop_event is None else stop_event
        if not self.is_active():
            return 0
        with self._backfill_lock:
            if not self.is_active():
                return 0
            try:
                runtime_cfg = self._config_store.load_runtime_config()
            except SemanticConfigUnreadableError:
                with self._state_lock:
                    self._last_error_code = "SEMANTIC_CONFIG_UNREADABLE"
                    self._download_progress = None
                return 0
            if not runtime_cfg.enabled or runtime_cfg.provider == "disabled" or runtime_cfg.paused:
                return 0

            store = self._get_or_create_store()
            try:
                provider = self._get_or_build_provider(runtime_cfg)
                expected_space = self._ensure_provider_compatible(
                    provider,
                    config=runtime_cfg,
                    store=store,
                    initialize_if_unset=True,
                )
            except SemanticSpaceMismatchError as exc:
                with self._state_lock:
                    self._space_mismatch_error = exc
                    self._last_error_code = "SEMANTIC_SPACE_MISMATCH"
                    self._verified_space_id = None
                    self._download_progress = None
                return 0
            except (SemanticBusyError, SemanticDisabledError):
                with self._state_lock:
                    self._download_progress = None
                return 0
            except SemanticError as exc:
                with self._state_lock:
                    self._last_error_code = _error_code_for_exception(exc)
                    self._download_progress = None
                return 0
            except Exception:
                with self._state_lock:
                    if self._space_mismatch_error is None:
                        self._last_error_code = "SEMANTIC_UNAVAILABLE"
                    self._download_progress = None
                raise

            meta_conn = self._open_metadata_ro()
            if meta_conn is None:
                if not effective_stop.is_set() and self.is_active():
                    with self._state_lock:
                        if self._space_mismatch_error is None:
                            self._last_error_code = None
                return 0

            total_indexed = 0
            try:
                for archive_id in self._archives():
                    if effective_stop.is_set() or not self.is_active():
                        break
                    self._reconcile_merges(meta_conn, store, archive_id)
                    state = store.get_backfill_state(archive_id)
                    if state is None:
                        # Record current max sequence/transcript watermark before newest-first scan.
                        seq_row = meta_conn.execute(
                            "SELECT COALESCE(MAX(server_sequence), 0) "
                            "FROM archive_records WHERE archive_id = ?",
                            (archive_id,),
                        ).fetchone()
                        tx_row = meta_conn.execute(
                            "SELECT COALESCE(MAX(semantic_change_sequence), 0) "
                            "FROM archive_transcripts WHERE archive_id = ?",
                            (archive_id,),
                        ).fetchone()
                        self._write_watermarks(
                            archive_id,
                            last_server_sequence=0 if seq_row is None else int(seq_row[0]),
                            last_transcript_sequence=0 if tx_row is None else int(tx_row[0]),
                        )
                    else:
                        while not effective_stop.is_set() and self.is_active():
                            if not self._enqueue_incremental_changes(meta_conn, store, archive_id):
                                break

                    total_indexed += self._process_dirty_windows(
                        meta_conn,
                        store,
                        provider,
                        archive_id,
                        expected_space=expected_space,
                        stop_event=effective_stop,
                    )

                    if state is not None and state.status == "ready":
                        continue

                    cursor_ts = None if state is None else state.cursor_created_at
                    cursor_key = None if state is None else state.cursor_record_key
                    covered_until = None if state is None else state.covered_until_created_at
                    processed_windows: set[tuple[str, str, int, int]] = set()

                    effective_page_size = (
                        _API_BACKFILL_PAGE_SIZE
                        if (
                            page_size == _DEFAULT_BACKFILL_PAGE_SIZE
                            and isinstance(provider, OpenAICompatibleApiProvider)
                        )
                        else page_size
                    )

                    while not effective_stop.is_set() and self.is_active():
                        rows = meta_conn.execute(
                            """
                            SELECT record_key, source_account_id, conversation_id, created_at
                            FROM archive_records
                            WHERE archive_id = ?
                              AND (? IS NULL OR created_at < ? OR (created_at = ? AND record_key < ?))
                            ORDER BY created_at DESC, record_key DESC
                            LIMIT ?
                            """,
                            (
                                archive_id,
                                cursor_ts,
                                cursor_ts,
                                cursor_ts,
                                cursor_key,
                                effective_page_size,
                            ),
                        ).fetchall()
                        if not rows:
                            store.upsert_backfill_state(
                                archive_id=archive_id,
                                status="ready",
                                cursor_created_at=cursor_ts,
                                cursor_record_key=cursor_key,
                                covered_until_created_at=covered_until,
                                indexed_chunks=store.count_chunks(archive_id),
                                now=self._now(),
                            )
                            break

                        scopes: dict[tuple[str, str], tuple[int, int]] = {}
                        for row in rows:
                            norm_acct = normalize_account_id(
                                None
                                if row["source_account_id"] is None
                                else str(row["source_account_id"])
                            )
                            conv_id = str(row["conversation_id"])
                            ts = int(row["created_at"])
                            prev = scopes.get((norm_acct, conv_id))
                            if prev is None:
                                scopes[(norm_acct, conv_id)] = (ts, ts)
                            else:
                                scopes[(norm_acct, conv_id)] = (
                                    min(prev[0], ts),
                                    max(prev[1], ts),
                                )

                        # Collect all conversation windows in this page before embedding so
                        # chunks across conversations are batched together instead of emitting
                        # tiny per-conversation HTTP/inference requests, while reusing exact
                        # existing passage vectors within each conversation scope.
                        pending_scopes: list[
                            tuple[
                                str,
                                str,
                                int,
                                int,
                                list[SemanticChunk],
                                dict[str, tuple[bytes, float]],
                                list[int | None],
                            ]
                        ] = []
                        page_missing_chunks: list[SemanticChunk] = []
                        for (norm_acct, conv_id), (min_ts, max_ts) in sorted(scopes.items()):
                            if effective_stop.is_set() or not self.is_active():
                                break
                            win_start, win_end = self._expand_session_bounds(
                                meta_conn,
                                archive_id=archive_id,
                                norm_account=norm_acct,
                                conversation_id=conv_id,
                                min_ts=min_ts,
                                max_ts=max_ts,
                            )
                            win_key = (norm_acct, conv_id, win_start, win_end)
                            if win_key in processed_windows:
                                continue
                            processed_windows.add(win_key)
                            records = self._fetch_scope_records(
                                meta_conn,
                                archive_id=archive_id,
                                norm_account=norm_acct,
                                conversation_id=conv_id,
                                start_ts=win_start,
                                end_ts=win_end,
                            )
                            chunks = chunk_records(archive_id=archive_id, records=records)
                            reusable = store.load_reusable_passage_vectors(
                                expected_space_id=expected_space.vector_space_id,
                                expected_dim=expected_space.dim,
                                archive_id=archive_id,
                                source_account_id=norm_acct,
                                conversation_id=conv_id,
                                windows=[(win_start, win_end)],
                                texts=[c.text for c in chunks],
                                purpose="passage",
                            )
                            slot_indices: list[int | None] = []
                            scope_missing_index: dict[str, int] = {}
                            for chunk in chunks:
                                if chunk.text in reusable:
                                    slot_indices.append(None)
                                else:
                                    idx = scope_missing_index.get(chunk.text)
                                    if idx is None:
                                        idx = len(page_missing_chunks)
                                        page_missing_chunks.append(chunk)
                                        scope_missing_index[chunk.text] = idx
                                    slot_indices.append(idx)
                            pending_scopes.append(
                                (
                                    norm_acct,
                                    conv_id,
                                    win_start,
                                    win_end,
                                    chunks,
                                    reusable,
                                    slot_indices,
                                )
                            )

                        if effective_stop.is_set() or not self.is_active():
                            return total_indexed

                        page_new_vectors = (
                            self._embed_chunks_backfill(
                                provider, page_missing_chunks, stop_event=effective_stop
                            )
                            if page_missing_chunks
                            else []
                        )
                        page_new_quantized: list[tuple[bytes, float]] = []
                        for vec in page_new_vectors:
                            if len(vec) != expected_space.dim:
                                raise SemanticSpaceMismatchError(
                                    "vector dimension mismatch during backfill",
                                    expected_space_id=expected_space.vector_space_id,
                                    observed_space_id=f"unknown@{len(vec)}",
                                    expected_dim=expected_space.dim,
                                    observed_dim=len(vec),
                                    cosine=None,
                                )
                            page_new_quantized.append(quantize_int8(vec))

                        for (
                            norm_acct,
                            conv_id,
                            win_start,
                            win_end,
                            chunks,
                            reusable,
                            slot_indices,
                        ) in pending_scopes:
                            scope_quantized = [
                                reusable[chunk.text]
                                if slot is None
                                else page_new_quantized[slot]
                                for chunk, slot in zip(chunks, slot_indices, strict=True)
                            ]
                            if effective_stop.is_set() or not self.is_active():
                                return total_indexed
                            store.replace_window_quantized_chunks(
                                archive_id=archive_id,
                                source_account_id=norm_acct,
                                conversation_id=conv_id,
                                windows=[(win_start, win_end)],
                                chunks=chunks,
                                quantized_pairs=scope_quantized,
                            )
                            total_indexed += len(chunks)

                        if effective_stop.is_set() or not self.is_active():
                            return total_indexed
                        last_row = rows[-1]
                        cursor_ts = int(last_row["created_at"])
                        cursor_key = str(last_row["record_key"])
                        covered_until = (
                            cursor_ts
                            if covered_until is None
                            else min(covered_until, cursor_ts)
                        )
                        is_done = len(rows) < effective_page_size
                        store.upsert_backfill_state(
                            archive_id=archive_id,
                            status="ready" if is_done else "building",
                            cursor_created_at=cursor_ts,
                            cursor_record_key=cursor_key,
                            covered_until_created_at=covered_until,
                            indexed_chunks=store.count_chunks(archive_id),
                            now=self._now(),
                        )
                        if is_done:
                            break
            except SemanticSpaceMismatchError as exc:
                with self._state_lock:
                    self._space_mismatch_error = exc
                    self._last_error_code = "SEMANTIC_SPACE_MISMATCH"
                    self._verified_space_id = None
                    self._download_progress = None
                return total_indexed
            except (SemanticBusyError, SemanticDisabledError):
                with self._state_lock:
                    self._download_progress = None
                return total_indexed
            except SemanticError as exc:
                with self._state_lock:
                    self._last_error_code = _error_code_for_exception(exc)
                    self._download_progress = None
                return total_indexed
            except Exception:
                with self._state_lock:
                    if self._space_mismatch_error is None:
                        self._last_error_code = "SEMANTIC_UNAVAILABLE"
                    self._download_progress = None
                raise
            finally:
                meta_conn.close()
            if not effective_stop.is_set() and self.is_active():
                with self._state_lock:
                    self._clear_active_download_progress_locked()
                    if self._space_mismatch_error is None:
                        self._last_error_code = None
            return total_indexed


__all__ = [
    "SEMANTIC_DATABASE",
    "SemanticBackfillWorker",
    "SemanticService",
]
