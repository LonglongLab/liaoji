"""Server-side `SemanticStore` with optional NumPy single-conversation hot-scope scorer."""

from __future__ import annotations

from pathlib import Path

from chat_archive.semantic.store import (
    SEMANTIC_SCHEMA_COMPONENT,
    SEMANTIC_SCHEMA_VERSION,
    ScopeVectorScorer,
    SqliteVecModule,
    quantize_int8,
    quantized_cosine,
)
from chat_archive.semantic.store import SemanticStore as _SharedSemanticStore
from chat_archive.server.semantic.numpy_scorer import NumpyScopeScorer


class SemanticStore(_SharedSemanticStore):
    """Self-hosted server `SemanticStore` enabling the optional NumPy hot-scope cache."""

    def __init__(
        self,
        database_path: Path,
        *,
        busy_timeout_ms: int = 5_000,
        require_vec: bool = False,
        vec_module: SqliteVecModule | None = None,
        scope_scorer: ScopeVectorScorer | None = None,
    ) -> None:
        super().__init__(
            database_path,
            busy_timeout_ms=busy_timeout_ms,
            require_vec=require_vec,
            vec_module=vec_module,
            scope_scorer=scope_scorer if scope_scorer is not None else NumpyScopeScorer(),
        )


__all__ = [
    "SEMANTIC_SCHEMA_COMPONENT",
    "SEMANTIC_SCHEMA_VERSION",
    "SemanticStore",
    "quantize_int8",
    "quantized_cosine",
]
