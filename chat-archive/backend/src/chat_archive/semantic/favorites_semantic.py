"""Shared lightweight semantic retrieval over WeChat favorites (desktop & self-hosted SQLite).

Strictly zero `numpy` imports and zero `chat_archive.local` imports:
- Respects default-off 0-byte / 0-thread / 0-network gate: callers pass an embedder only when
  semantic search is enabled; when disabled, this module never creates a database file.
- Caches quantized int8 vectors in `<semantic_db_path>.with_name("semantic-favorites.sqlite")`
  keyed by `(scope_key, favorite_id, content_hash, vector_space_id)` so model switches
  automatically re-embed cleanly without space-mismatch errors.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.semantic.models import (
    DEFAULT_MIN_SCORE_THRESHOLD,
    EmbeddingPurpose,
    relevance_tier_for_score,
)
from chat_archive.semantic.store import quantize_int8, quantized_cosine

_MAX_EMBED_TEXT_CHARS = 950
_EMBED_BATCH_SIZE = 32
_MAX_NEW_EMBEDS_PER_QUERY = 128

FavoriteEmbedFn = Callable[[Sequence[str], EmbeddingPurpose], tuple[str, list[list[float]]]]


@dataclass(frozen=True)
class FavoriteSemanticDoc:
    favorite_id: str
    fav_type: int
    type_label: str
    category: str
    title: str
    summary: str
    content_text: str
    article_text: str | None
    source_display_name: str | None
    favorited_at: int
    content_hash: str
    cache_key: str | None = None
    tags: tuple[str, ...] = ()

    @property
    def storage_key(self) -> str:
        return self.cache_key or self.favorite_id


@dataclass(frozen=True)
class FavoriteSemanticHit:
    favorite_id: str
    fav_type: int
    type_label: str
    category: str
    title: str
    snippet: str
    source_display_name: str | None
    favorited_at: int
    score: float
    relevance_tier: str
    tags: tuple[str, ...] = ()

    def to_contract(self) -> dict[str, object]:
        return {
            "favorite_id": self.favorite_id,
            "fav_type": self.fav_type,
            "type_label": self.type_label,
            "category": self.category,
            "title": self.title,
            "snippet": self.snippet,
            "source_display_name": self.source_display_name,
            "favorited_at": self.favorited_at,
            "score": round(self.score, 4),
            "relevance_tier": self.relevance_tier,
            "tags": list(self.tags),
        }


def _favorite_search_text(doc: FavoriteSemanticDoc) -> str:
    parts = [doc.title.strip()]
    if doc.tags:
        parts.append(f"标签：{'、'.join(doc.tags)}")
    if doc.summary.strip() and doc.summary.strip() != doc.title.strip():
        parts.append(doc.summary.strip())
    if doc.content_text.strip() and doc.content_text.strip() not in parts:
        parts.append(doc.content_text.strip())
    if doc.article_text and doc.article_text.strip():
        parts.append(doc.article_text.strip())
    joined = "\n".join(p for p in parts if p)
    return joined[:_MAX_EMBED_TEXT_CHARS]


def _doc_digest(doc: FavoriteSemanticDoc, text: str) -> str:
    return hashlib.sha256(f"{doc.content_hash}\0{text}".encode()).hexdigest()[:32]


def _build_snippet(doc: FavoriteSemanticDoc, query: str) -> str:
    source = (
        doc.article_text
        if doc.article_text and len(doc.article_text.strip()) > len(doc.content_text.strip())
        else doc.content_text
    ) or doc.summary or doc.title
    compact = " ".join(source.split())
    if not compact:
        return doc.title
    q_clean = query.strip().lower()
    idx = compact.lower().find(q_clean) if q_clean else -1
    if idx >= 0:
        start = max(0, idx - 36)
        end = min(len(compact), idx + len(q_clean) + 96)
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(compact) else ""
        return f"{prefix}{compact[start:end]}{suffix}"
    return compact[:140] + ("…" if len(compact) > 140 else "")


def _ensure_vector_cache(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_sqlite(db_path, wal=True, guard_name="semantic-favorites")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS favorite_semantic_vectors (
            scope_key TEXT NOT NULL,
            favorite_id TEXT NOT NULL,
            vector_space_id TEXT NOT NULL,
            doc_digest TEXT NOT NULL,
            embedding BLOB NOT NULL,
            scale REAL NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (scope_key, favorite_id, vector_space_id)
        )
        """
    )
    conn.commit()
    return conn


def search_favorites_semantic(
    *,
    cache_db_path: Path,
    scope_key: str,
    query: str,
    docs: Sequence[FavoriteSemanticDoc],
    embed_fn: FavoriteEmbedFn,
    category: str | None = None,
    limit: int = 20,
    min_score: float = DEFAULT_MIN_SCORE_THRESHOLD,
) -> dict[str, object]:
    """Incrementally cache favorite embeddings and return cosine-ranked semantic hits."""
    cleaned_q = query.strip()
    if not cleaned_q:
        return {"items": [], "semantic_status": "ready"}
    clamped = max(1, min(int(limit), 50))
    effective_category = None if category in (None, "", "all") else category
    filtered_docs = [
        doc for doc in docs if effective_category is None or doc.category == effective_category
    ]
    if not filtered_docs:
        return {"items": [], "semantic_status": "ready"}

    # Embed query first to learn the live vector_space_id and fail fast if provider is down.
    vector_space_id, query_vecs = embed_fn([cleaned_q], "query")
    if not query_vecs:
        return {"items": [], "semantic_status": "unavailable"}
    q_bytes, _ = quantize_int8(query_vecs[0])

    with closing(_ensure_vector_cache(cache_db_path)) as conn:
        cached_rows = conn.execute(
            """
            SELECT favorite_id, doc_digest, embedding
            FROM favorite_semantic_vectors
            WHERE scope_key = ? AND vector_space_id = ?
            """,
            (scope_key, vector_space_id),
        ).fetchall()
        cached: dict[str, tuple[str, bytes]] = {
            str(row["favorite_id"]): (str(row["doc_digest"]), bytes(row["embedding"]))
            for row in cached_rows
        }

        missing: list[tuple[FavoriteSemanticDoc, str, str]] = []
        doc_vectors: dict[str, bytes] = {}
        for doc in filtered_docs:
            text = _favorite_search_text(doc)
            if not text:
                continue
            digest = _doc_digest(doc, text)
            skey = doc.storage_key
            hit = cached.get(skey)
            if hit is not None and hit[0] == digest:
                doc_vectors[skey] = hit[1]
            else:
                missing.append((doc, text, digest))

        to_embed = missing[:_MAX_NEW_EMBEDS_PER_QUERY]
        now = int(time.time())
        for start in range(0, len(to_embed), _EMBED_BATCH_SIZE):
            chunk = to_embed[start : start + _EMBED_BATCH_SIZE]
            space_id, vecs = embed_fn([entry[1] for entry in chunk], "passage")
            if space_id != vector_space_id or len(vecs) != len(chunk):
                continue
            rows_to_upsert: list[tuple[str, str, str, str, bytes, float, int]] = []
            for (doc, _text, digest), vec in zip(chunk, vecs, strict=True):
                q_doc, scale = quantize_int8(vec)
                skey = doc.storage_key
                doc_vectors[skey] = q_doc
                rows_to_upsert.append(
                    (scope_key, skey, vector_space_id, digest, q_doc, scale, now)
                )
            if rows_to_upsert:
                conn.executemany(
                    """
                    INSERT INTO favorite_semantic_vectors (
                        scope_key, favorite_id, vector_space_id, doc_digest,
                        embedding, scale, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(scope_key, favorite_id, vector_space_id) DO UPDATE SET
                        doc_digest = excluded.doc_digest,
                        embedding = excluded.embedding,
                        scale = excluded.scale,
                        updated_at = excluded.updated_at
                    """,
                    rows_to_upsert,
                )
                conn.commit()

    scored: list[FavoriteSemanticHit] = []
    for doc in filtered_docs:
        vec_bytes = doc_vectors.get(doc.storage_key)
        if vec_bytes is None:
            continue
        try:
            score = quantized_cosine(q_bytes, vec_bytes)
        except ValueError:
            continue
        if score < min_score:
            continue
        scored.append(
            FavoriteSemanticHit(
                favorite_id=doc.favorite_id,
                fav_type=doc.fav_type,
                type_label=doc.type_label,
                category=doc.category,
                title=doc.title,
                snippet=_build_snippet(doc, cleaned_q),
                source_display_name=doc.source_display_name,
                favorited_at=doc.favorited_at,
                score=score,
                relevance_tier=relevance_tier_for_score(score),
                tags=doc.tags,
            )
        )
    scored.sort(key=lambda h: (h.score, h.favorited_at), reverse=True)
    status = "building" if len(missing) > _MAX_NEW_EMBEDS_PER_QUERY else "ready"
    return {
        "items": [hit.to_contract() for hit in scored[:clamped]],
        "semantic_status": status,
    }
