"""Domain models, constants, and kernel exceptions for shared semantic retrieval."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

BGE_BASE_ZH_MODEL_FAMILY = "bge-base-zh-v1.5"
BGE_BASE_ZH_DIM = 768
BGE_BASE_ZH_POOLING = "cls"
BGE_BASE_ZH_NORM = "l2"
BGE_BASE_ZH_VECTOR_SPACE_ID = (
    f"{BGE_BASE_ZH_MODEL_FAMILY}@{BGE_BASE_ZH_DIM}:{BGE_BASE_ZH_POOLING}:{BGE_BASE_ZH_NORM}"
)
BGE_BASE_ZH_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
DEFAULT_MIN_SCORE_THRESHOLD = 0.45

ProviderMode = Literal["disabled", "builtin_onnx", "openai_compatible_api"]
LocalProviderMode = Literal["disabled", "remote_archive", "openai_compatible_api"]
EmbeddingPurpose = Literal["query", "passage"]
InferencePriority = Literal["interactive", "backfill"]
SemanticStatusKind = Literal[
    "disabled",
    "model_downloading",
    "building",
    "ready",
    "degraded",
    "space_mismatch",
]
RelevanceTier = Literal["high", "medium", "low"]
DownloadState = Literal["idle", "downloading", "verifying", "ready", "failed"]
CompatibilityReason = Literal[
    "ok",
    "dimension_mismatch",
    "cosine_below_threshold",
    "invalid_vector",
]
BackfillStatus = Literal["idle", "building", "ready", "error"]


class SemanticError(RuntimeError):
    """Base exception for all semantic kernel errors.

    Messages MUST NOT contain user message text, search queries, or API keys.
    """


class SemanticDisabledError(SemanticError):
    """Raised when semantic retrieval or embedding execution is disabled."""


class SemanticUnavailableError(SemanticError):
    """Raised when the embedding engine or runtime dependency is unavailable."""


class SemanticBusyError(SemanticError):
    """Raised when inference capacity is saturated and callers should back off."""

    def __init__(self, message: str = "semantic inference busy", *, retry_after: int = 2) -> None:
        self.retry_after = max(1, int(retry_after))
        super().__init__(message)


class SemanticSpaceMismatchError(SemanticError):
    """Raised when an embedding provider's vector space does not match the store."""

    def __init__(
        self,
        message: str = "vector space mismatch",
        *,
        expected_space_id: str,
        observed_space_id: str,
        expected_dim: int,
        observed_dim: int,
        cosine: float | None = None,
    ) -> None:
        self.expected_space_id = expected_space_id
        self.observed_space_id = observed_space_id
        self.expected_dim = expected_dim
        self.observed_dim = observed_dim
        self.cosine = cosine
        super().__init__(message)


class SemanticModelDownloadError(SemanticError):
    """Raised when downloading or verifying local model artifacts fails."""


class SemanticConfigInvalidError(SemanticError):
    """Raised when semantic provider configuration or credentials are invalid."""


class SemanticQueryInvalidError(SemanticError):
    """Raised when query or embedding request inputs fail validation."""


def relevance_tier_for_score(score: float) -> RelevanceTier:
    """Map cosine similarity score to a coarse UI relevance tier."""
    if score >= 0.72:
        return "high"
    if score >= 0.56:
        return "medium"
    return "low"


@dataclass(frozen=True, slots=True)
class VectorSpaceSignature:
    """Identity and canary probe signature of an embedding vector space."""

    vector_space_id: str
    model_family: str
    dim: int
    pooling: str
    norm: str
    canary_vector: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class CanaryCompatibilityResult:
    """Result of comparing an observed provider against an existing vector space."""

    compatible: bool
    reason: CompatibilityReason
    cosine: float | None
    expected_dim: int
    observed_dim: int
    expected_space_id: str
    observed_space_id: str


@dataclass(frozen=True, slots=True)
class ChunkMessage:
    """Normalized message participating in a deterministic conversation chunk."""

    record_key: str
    created_at: int
    source_sequence: int
    source_local_id: int
    text: str = field(repr=False)
    sender_uid: str | None = None
    sender_display_name: str | None = None
    is_self: bool = False
    message_type: str | None = None


@dataclass(frozen=True, slots=True)
class SemanticChunk:
    """Deterministic multi-message conversation segment for semantic indexing."""

    chunk_id: str
    archive_id: str
    source_account_id: str
    conversation_id: str
    start_created_at: int
    end_created_at: int
    start_record_key: str
    end_record_key: str
    anchor_record_key: str
    message_count: int
    char_count: int
    effective_char_count: int
    text: str = field(repr=False)
    message_keys: tuple[str, ...]
    messages: tuple[ChunkMessage, ...] = ()


@dataclass(frozen=True, slots=True)
class SnippetSpan:
    """Character range `[start, end)` inside preview text for subtle underline hints."""

    start: int
    end: int


@dataclass(frozen=True, slots=True)
class SnippetLine:
    """Single message line inside a selected semantic snippet preview."""

    record_key: str
    sender_display_name: str | None
    is_self: bool
    text: str = field(repr=False)
    is_core: bool
    overlap_spans: tuple[SnippetSpan, ...] = ()


@dataclass(frozen=True, slots=True)
class SnippetSelection:
    """Zero-model-cost snippet preview selection and accidental overlap metadata."""

    anchor_record_key: str
    preview_text: str = field(repr=False)
    core_record_keys: tuple[str, ...]
    lines: tuple[SnippetLine, ...]
    overlap_spans: tuple[SnippetSpan, ...] = ()


@dataclass(frozen=True, slots=True)
class StoredChunkHit:
    """Raw scored chunk returned from `SemanticStore.search`."""

    chunk_id: str
    archive_id: str
    source_account_id: str
    conversation_id: str
    start_created_at: int
    end_created_at: int
    start_record_key: str
    end_record_key: str
    anchor_record_key: str
    message_count: int
    char_count: int
    text: str = field(repr=False)
    message_keys: tuple[str, ...]
    score: float
    relevance_tier: RelevanceTier


@dataclass(frozen=True, slots=True)
class SemanticSearchHit:
    """Hydrated semantic search hit ready for API serialization."""

    chunk_id: str
    archive_id: str
    source_account_id: str
    conversation_id: str
    start_created_at: int
    end_created_at: int
    start_record_key: str
    end_record_key: str
    anchor_record_key: str
    score: float
    relevance_tier: RelevanceTier
    snippet: SnippetSelection


@dataclass(frozen=True, slots=True)
class ModelDownloadProgress:
    """Streaming progress snapshot for ONNX model artifact download."""

    state: DownloadState
    downloaded_bytes: int
    total_bytes: int | None = None
    current_file: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class SemanticBackfillState:
    """Per-archive newest-first semantic backfill cursor & coverage state."""

    archive_id: str
    status: BackfillStatus
    cursor_created_at: int | None
    cursor_record_key: str | None
    covered_until_created_at: int | None
    indexed_chunks: int
    updated_at: int


@dataclass(frozen=True, slots=True)
class DirtyWindow:
    """Coalesced dirty conversation time window queued for re-chunking."""

    archive_id: str
    source_account_id: str
    conversation_id: str
    min_created_at: int
    max_created_at: int
    reason: str
    updated_at: int
    revision: int


@dataclass(frozen=True, slots=True)
class SchedulerStats:
    """Point-in-time concurrency snapshot of the inference scheduler."""

    interactive_active: int
    interactive_waiting: int
    backfill_active: int
    backfill_waiting: int


__all__ = [
    "BGE_BASE_ZH_DIM",
    "BGE_BASE_ZH_MODEL_FAMILY",
    "BGE_BASE_ZH_NORM",
    "BGE_BASE_ZH_POOLING",
    "BGE_BASE_ZH_QUERY_PREFIX",
    "BGE_BASE_ZH_VECTOR_SPACE_ID",
    "BackfillStatus",
    "CanaryCompatibilityResult",
    "ChunkMessage",
    "CompatibilityReason",
    "DEFAULT_MIN_SCORE_THRESHOLD",
    "DirtyWindow",
    "DownloadState",
    "EmbeddingPurpose",
    "InferencePriority",
    "LocalProviderMode",
    "ModelDownloadProgress",
    "ProviderMode",
    "RelevanceTier",
    "SchedulerStats",
    "SemanticBackfillState",
    "SemanticBusyError",
    "SemanticChunk",
    "SemanticConfigInvalidError",
    "SemanticDisabledError",
    "SemanticError",
    "SemanticModelDownloadError",
    "SemanticQueryInvalidError",
    "SemanticSearchHit",
    "SemanticSpaceMismatchError",
    "SemanticStatusKind",
    "SemanticUnavailableError",
    "SnippetLine",
    "SnippetSelection",
    "SnippetSpan",
    "StoredChunkHit",
    "VectorSpaceSignature",
    "relevance_tier_for_score",
]
