"""Semantic result overlap deduplication (`semantic ↔ semantic`).

Sliding-window chunking (`CHUNK_OVERLAP_MESSAGES = 2`) and oversized single-message
slicing produce neighboring chunks that share `message_keys` or `anchor_record_key`.
This module deduplicates ranked `StoredChunkHit` streams within each
`(source_account_id, conversation_id)` scope so overlapping hits collapse to their
highest-scoring representative.
"""

from __future__ import annotations

from collections.abc import Sequence

from chat_archive.semantic.models import StoredChunkHit

_MAX_STORE_FETCH_LIMIT = 100


def semantic_fetch_limit(limit: int) -> int:
    """Compute candidate over-fetch limit so Top-K remains full after overlap dedup."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    return min(_MAX_STORE_FETCH_LIMIT, max(limit * 3, limit + 10))


class SemanticHitDeduplicator:
    """Stateful highest-score-first deduplicator over `anchor_record_key` and `message_keys`."""

    def __init__(self) -> None:
        self._seen_by_scope: dict[tuple[str, str], set[str]] = {}

    @staticmethod
    def _scope_of(hit: StoredChunkHit) -> tuple[str, str]:
        return (hit.source_account_id, hit.conversation_id)

    @staticmethod
    def _keys_of(hit: StoredChunkHit, resolved_anchor: str | None = None) -> set[str]:
        keys = {k for k in hit.message_keys if k}
        if hit.anchor_record_key:
            keys.add(hit.anchor_record_key)
        if resolved_anchor:
            keys.add(resolved_anchor)
        return keys

    def is_duplicate(
        self,
        hit: StoredChunkHit,
        *,
        resolved_anchor: str | None = None,
    ) -> bool:
        """Return True if `hit` overlaps any previously accepted hit in the same conversation."""
        seen = self._seen_by_scope.get(self._scope_of(hit))
        if not seen:
            return False
        keys = self._keys_of(hit, resolved_anchor)
        return bool(keys and not seen.isdisjoint(keys))

    def accept(
        self,
        hit: StoredChunkHit,
        *,
        resolved_anchor: str | None = None,
    ) -> None:
        """Record `hit`'s anchor and constituent `message_keys` as accepted."""
        keys = self._keys_of(hit, resolved_anchor)
        if not keys:
            return
        bucket = self._seen_by_scope.setdefault(self._scope_of(hit), set())
        bucket.update(keys)


def dedupe_stored_chunk_hits(
    hits: Sequence[StoredChunkHit],
    *,
    limit: int | None = None,
) -> list[StoredChunkHit]:
    """Keep the highest-ranked non-overlapping hits in input order."""
    if limit is not None and limit <= 0:
        return []
    deduper = SemanticHitDeduplicator()
    kept: list[StoredChunkHit] = []
    for hit in hits:
        if deduper.is_duplicate(hit):
            continue
        deduper.accept(hit)
        kept.append(hit)
        if limit is not None and len(kept) >= limit:
            break
    return kept


__all__ = [
    "SemanticHitDeduplicator",
    "dedupe_stored_chunk_hits",
    "semantic_fetch_limit",
]
