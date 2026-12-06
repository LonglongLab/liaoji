"""Optional server-only NumPy hot-scope vector cache scorer for `SemanticStore`."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

_MAX_CACHED_VECTOR_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class _ScopeVectors:
    key: tuple[object, ...]
    row_ids: tuple[int, ...]
    matrix: NDArray[np.int8]
    lengths: NDArray[np.float64]


class NumpyScopeScorer:
    """Server-only in-RAM int8 matrix scorer (never imported on desktop)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached: _ScopeVectors | None = None

    def release(self) -> None:
        with self._lock:
            self._cached = None

    def score_scope(
        self,
        conn: sqlite3.Connection,
        params: tuple[str | int | None, ...],
        query: bytes,
        min_score: float,
        limit: int,
    ) -> list[tuple[sqlite3.Row, float]] | None:
        count, newest = conn.execute(
            """SELECT COUNT(*), MAX(chunk_rowid) FROM semantic_chunks
               WHERE archive_id = ? AND conversation_id = ? AND (? IS NULL OR source_account_id = ?)
               AND (? IS NULL OR end_created_at >= ?) AND (? IS NULL OR start_created_at <= ?)""",
            params,
        ).fetchone()
        if not count:
            return []
        if count * (len(query) + 64) > _MAX_CACHED_VECTOR_BYTES or len(query) > 4096:
            return None
        try:
            import numpy as np
        except ImportError:
            return None
        key = (*params, count, newest, len(query))
        with self._lock:
            cached = self._cached
            if cached is None or cached.key != key:
                rows = conn.execute(
                    """SELECT chunk_rowid, vec_int8 FROM semantic_chunks
                       WHERE archive_id = ? AND conversation_id = ? AND (? IS NULL OR source_account_id = ?)
                       AND (? IS NULL OR end_created_at >= ?) AND (? IS NULL OR start_created_at <= ?)
                       ORDER BY end_created_at DESC, chunk_id""",
                    params,
                ).fetchall()
                matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype=np.int8).reshape(
                    count, len(query)
                )
                lengths = np.sqrt(
                    np.einsum("ij,ij->i", matrix, matrix, dtype=np.int32).astype(np.float64)
                )
                cached = _ScopeVectors(key, tuple(int(row[0]) for row in rows), matrix, lengths)
                self._cached = cached
        vec = np.frombuffer(query, dtype=np.int8)
        dot = np.einsum("ij,j->i", cached.matrix, vec, dtype=np.int32)
        q_norm = math.sqrt(int(np.einsum("i,i->", vec, vec, dtype=np.int32)))
        denom = cached.lengths * q_norm
        scores = np.zeros(dot.shape, dtype=np.float64)
        np.divide(dot, denom, out=scores, where=denom > 0.0)
        np.clip(scores, -1.0, 1.0, out=scores)
        winners = np.argsort(-scores, kind="stable")[:limit]
        ranked = [(cached.row_ids[int(i)], float(scores[i])) for i in winners if scores[i] >= min_score]
        if not ranked:
            return []
        row_ids = json.dumps([row_id for row_id, _ in ranked])
        rows = conn.execute(
            "SELECT * FROM semantic_chunks WHERE chunk_rowid IN (SELECT value FROM json_each(?))",
            (row_ids,),
        )
        by_id = {int(row["chunk_rowid"]): row for row in rows}
        return [(by_id[row_id], score) for row_id, score in ranked]


__all__ = ["NumpyScopeScorer"]
