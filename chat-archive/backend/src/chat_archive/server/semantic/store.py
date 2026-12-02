"""Quantized int8 `semantic.sqlite` vector store with `sqlite-vec` and Python fallback."""

from __future__ import annotations

import json
import math
import sqlite3
import struct
import threading
import time
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.adapters.sqlite.schema_version import (
    SEMANTIC_SCHEMA_VERSION,
    ensure_sqlite_schema_version,
    verify_sqlite_schema_versions,
)
from chat_archive.server.semantic.canary import l2_normalize
from chat_archive.server.semantic.models import (
    DEFAULT_MIN_SCORE_THRESHOLD,
    BackfillStatus,
    DirtyWindow,
    SemanticBackfillState,
    SemanticChunk,
    SemanticSpaceMismatchError,
    StoredChunkHit,
    VectorSpaceSignature,
    relevance_tier_for_score,
)

SEMANTIC_SCHEMA_COMPONENT = "semantic"

_SMALL_CANDIDATE_SCAN_THRESHOLD = 5_000
_MAX_CACHED_VECTOR_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class _ScopeVectors:
    key: tuple[object, ...]
    row_ids: tuple[int, ...]
    matrix: NDArray[np.int8]
    lengths: NDArray[np.float64]


# Static DDL statements per supported embedding dimension avoid any SQL string interpolation (S608).
_VEC0_DDL_BY_DIM: MappingProxyType[int, str] = MappingProxyType(
    {
        4: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[4] distance_metric=cosine)",
        8: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[8] distance_metric=cosine)",
        16: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[16] distance_metric=cosine)",
        32: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[32] distance_metric=cosine)",
        64: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[64] distance_metric=cosine)",
        128: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[128] distance_metric=cosine)",
        256: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[256] distance_metric=cosine)",
        384: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[384] distance_metric=cosine)",
        512: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[512] distance_metric=cosine)",
        768: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[768] distance_metric=cosine)",
        1024: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[1024] distance_metric=cosine)",
        1536: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[1536] distance_metric=cosine)",
        2048: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[2048] distance_metric=cosine)",
        3072: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[3072] distance_metric=cosine)",
        4096: "CREATE VIRTUAL TABLE IF NOT EXISTS semantic_vec USING vec0(embedding int8[4096] distance_metric=cosine)",
    }
)


class _SqliteVecModule(Protocol):
    def load(self, conn: sqlite3.Connection) -> None: ...


def _load_sqlite_vec_module() -> _SqliteVecModule | None:
    try:
        import sqlite_vec  # type: ignore[import-not-found]
    except ImportError:
        return None
    return cast(_SqliteVecModule, sqlite_vec)


def quantize_int8(vector: Sequence[float]) -> tuple[bytes, float]:
    """L2-normalize and symmetrically quantize a float vector into signed int8 bytes."""
    unit = l2_normalize(vector)
    max_abs = max(abs(x) for x in unit)
    scale = max_abs / 127.0 if max_abs > 0.0 else 1.0
    quantized = [max(-127, min(127, round(x / scale))) for x in unit]
    packed = struct.pack(f"{len(quantized)}b", *quantized)
    return packed, scale


def quantized_cosine(q1_bytes: bytes, q2_bytes: bytes) -> float:
    """Compute exact cosine similarity between two signed int8 quantized vectors."""
    mv1 = memoryview(q1_bytes).cast("b")
    mv2 = memoryview(q2_bytes).cast("b")
    if len(mv1) != len(mv2) or len(mv1) == 0:
        raise ValueError("quantized vectors must be non-empty and equal length")
    dot = 0
    norm1_sq = 0
    norm2_sq = 0
    for a, b in zip(mv1, mv2, strict=True):
        dot += a * b
        norm1_sq += a * a
        norm2_sq += b * b
    if norm1_sq == 0 or norm2_sq == 0:
        return 0.0
    cos = dot / math.sqrt(norm1_sq * norm2_sq)
    return max(-1.0, min(1.0, float(cos)))


def _pack_fp32(vector: Sequence[float]) -> bytes:
    return struct.pack(f"{len(vector)}f", *vector)


def _unpack_fp32(blob: bytes, dim: int) -> tuple[float, ...]:
    return tuple(float(x) for x in struct.unpack(f"{dim}f", blob))


class SemanticStore:
    """SQLite + optional `sqlite-vec` store for quantized conversation chunk vectors."""

    def __init__(
        self,
        database_path: Path,
        *,
        busy_timeout_ms: int = 5_000,
        require_vec: bool = False,
        vec_module: _SqliteVecModule | None = None,
    ) -> None:
        if busy_timeout_ms <= 0:
            raise ValueError("busy_timeout_ms must be positive")
        self._database_path = database_path
        self._busy_timeout_ms = busy_timeout_ms
        self._scope_lock = threading.Lock()
        self._scope_vectors: _ScopeVectors | None = None
        self._vec_module = vec_module if vec_module is not None else _load_sqlite_vec_module()
        if require_vec and self._vec_module is None:
            raise RuntimeError("sqlite-vec is required but not installed")
        self._has_vec_extension = self._vec_module is not None
        self._vec_table_ready = False

        # Fail-closed check MUST run before touching disk or creating parent dirs/sidecars.
        versions = verify_sqlite_schema_versions(
            self._database_path,
            {SEMANTIC_SCHEMA_COMPONENT: SEMANTIC_SCHEMA_VERSION},
        )
        if versions.get(SEMANTIC_SCHEMA_COMPONENT) == SEMANTIC_SCHEMA_VERSION:
            self._vec_table_ready = self._check_vec_table_exists()
            return

        database_path.parent.mkdir(parents=True, exist_ok=True)
        ensure_sqlite_schema_version(
            self._database_path,
            component=SEMANTIC_SCHEMA_COMPONENT,
            target_version=SEMANTIC_SCHEMA_VERSION,
            connect=lambda: self._connect(wal=True),
            baseline_fn=self._apply_baseline_schema,
            migrations=((2, self._migrate_reviewed_index),),
            required_tables=(
                "semantic_space_meta",
                "semantic_chunks",
                "semantic_backfill_state",
                "semantic_dirty_windows",
            ),
        )
        self._vec_table_ready = self._check_vec_table_exists()

    @property
    def has_vec_extension(self) -> bool:
        return self._has_vec_extension

    def _connect(
        self, *, wal: bool = False, read_only: bool = False, load_vec: bool = True,
    ) -> sqlite3.Connection:
        conn = open_sqlite(
            self._database_path,
            read_only=read_only,
            busy_timeout_ms=self._busy_timeout_ms,
            wal=wal,
            guard_name="semantic",
        )
        if load_vec:
            self._load_extension(conn)
        return conn

    def _load_extension(self, conn: sqlite3.Connection) -> None:
        if self._vec_module is not None and hasattr(conn, "enable_load_extension"):
            conn.enable_load_extension(True)
            try:
                self._vec_module.load(conn)
            finally:
                conn.enable_load_extension(False)

    def _check_vec_table_exists(self) -> bool:
        if not self._has_vec_extension or not self._database_path.exists():
            return False
        with closing(self._connect(read_only=True)) as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'semantic_vec'"
            ).fetchone()
            return row is not None

    def _migrate_reviewed_index(self, conn: sqlite3.Connection) -> None:
        # The original index could include attachment metadata and skip interrupted
        # pages. Rebuild only derived rows, preserving the saved space signature.
        conn.execute("DROP TABLE IF EXISTS semantic_vec")
        conn.execute("DELETE FROM semantic_chunks")
        conn.execute("DELETE FROM semantic_backfill_state")
        conn.execute("DROP TABLE IF EXISTS semantic_sync_watermarks")
        conn.execute("DROP TABLE IF EXISTS semantic_dirty_windows")
        self._apply_baseline_schema(conn)
        row = conn.execute("SELECT dim FROM semantic_space_meta WHERE id = 1").fetchone()
        if row is not None:
            self._maybe_create_vec_table(conn, int(row[0]))

    @staticmethod
    def _apply_baseline_schema(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_space_meta (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                vector_space_id TEXT NOT NULL,
                model_family TEXT NOT NULL,
                dim INTEGER NOT NULL,
                pooling TEXT NOT NULL,
                norm TEXT NOT NULL,
                canary_vector BLOB NOT NULL,
                min_score_threshold REAL NOT NULL DEFAULT 0.45,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_chunks (
                chunk_rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                chunk_id TEXT NOT NULL UNIQUE,
                archive_id TEXT NOT NULL,
                source_account_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                start_created_at INTEGER NOT NULL,
                end_created_at INTEGER NOT NULL,
                start_record_key TEXT NOT NULL,
                end_record_key TEXT NOT NULL,
                anchor_record_key TEXT NOT NULL,
                message_count INTEGER NOT NULL,
                char_count INTEGER NOT NULL,
                text TEXT NOT NULL,
                message_keys_json TEXT NOT NULL,
                vec_int8 BLOB NOT NULL,
                vec_scale REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_semantic_chunks_scope_time
            ON semantic_chunks(
                archive_id, source_account_id, conversation_id,
                start_created_at, end_created_at
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_semantic_chunks_archive_time
            ON semantic_chunks(archive_id, start_created_at, end_created_at)
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_semantic_chunks_conversation_time "
            "ON semantic_chunks(archive_id, conversation_id, source_account_id, start_created_at, end_created_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_backfill_state (
                archive_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                cursor_created_at INTEGER,
                cursor_record_key TEXT,
                covered_until_created_at INTEGER,
                indexed_chunks INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_dirty_windows (
                archive_id TEXT NOT NULL,
                source_account_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                min_created_at INTEGER NOT NULL,
                max_created_at INTEGER NOT NULL,
                reason TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (archive_id, source_account_id, conversation_id)
            )
            """
        )

    def _maybe_create_vec_table(self, conn: sqlite3.Connection, dim: int) -> None:
        if not self._has_vec_extension:
            return
        ddl = _VEC0_DDL_BY_DIM.get(dim)
        if ddl is None:
            return
        try:
            conn.execute(ddl)
            self._vec_table_ready = True
        except sqlite3.OperationalError:
            self._vec_table_ready = False

    def get_space_meta(self) -> tuple[VectorSpaceSignature, float] | None:
        """Return persisted `(VectorSpaceSignature, min_score_threshold)` or None if unset."""
        with closing(self._connect(read_only=True)) as conn:
            row = conn.execute(
                """
                SELECT vector_space_id, model_family, dim, pooling, norm,
                       canary_vector, min_score_threshold
                FROM semantic_space_meta
                WHERE id = 1
                """
            ).fetchone()
            if row is None:
                return None
            dim = int(row["dim"])
            sig = VectorSpaceSignature(
                vector_space_id=str(row["vector_space_id"]),
                model_family=str(row["model_family"]),
                dim=dim,
                pooling=str(row["pooling"]),
                norm=str(row["norm"]),
                canary_vector=_unpack_fp32(bytes(row["canary_vector"]), dim),
            )
            return sig, float(row["min_score_threshold"])

    def ensure_vector_space(
        self,
        signature: VectorSpaceSignature,
        *,
        min_score_threshold: float = DEFAULT_MIN_SCORE_THRESHOLD,
        now: int | None = None,
    ) -> None:
        """Initialize `semantic_space_meta` and `semantic_vec` if unset, or verify dim match."""
        ts = int(time.time()) if now is None else int(now)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT vector_space_id, dim FROM semantic_space_meta WHERE id = 1"
                ).fetchone()
                if existing is not None:
                    existing_dim = int(existing["dim"])
                    if existing_dim != signature.dim:
                        raise SemanticSpaceMismatchError(
                            "stored vector space dimension mismatch",
                            expected_space_id=str(existing["vector_space_id"]),
                            observed_space_id=signature.vector_space_id,
                            expected_dim=existing_dim,
                            observed_dim=signature.dim,
                            cosine=None,
                        )
                    conn.execute(
                        """
                        UPDATE semantic_space_meta
                        SET vector_space_id = ?,
                            model_family = ?,
                            pooling = ?,
                            norm = ?,
                            canary_vector = ?,
                            min_score_threshold = ?,
                            updated_at = ?
                        WHERE id = 1
                        """,
                        (
                            signature.vector_space_id,
                            signature.model_family,
                            signature.pooling,
                            signature.norm,
                            _pack_fp32(signature.canary_vector),
                            float(min_score_threshold),
                            ts,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO semantic_space_meta (
                            id, vector_space_id, model_family, dim, pooling, norm,
                            canary_vector, min_score_threshold, updated_at
                        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            signature.vector_space_id,
                            signature.model_family,
                            signature.dim,
                            signature.pooling,
                            signature.norm,
                            _pack_fp32(signature.canary_vector),
                            float(min_score_threshold),
                            ts,
                        ),
                    )
                self._maybe_create_vec_table(conn, signature.dim)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def reset_index(
        self,
        signature: VectorSpaceSignature | None = None,
        *,
        min_score_threshold: float = DEFAULT_MIN_SCORE_THRESHOLD,
        now: int | None = None,
    ) -> None:
        """Clear all indexed chunks, vec rows, backfill cursors, and optionally set new space."""
        ts = int(time.time()) if now is None else int(now)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DROP TABLE IF EXISTS semantic_vec")
                self._vec_table_ready = False
                conn.execute("DELETE FROM semantic_chunks")
                conn.execute("DELETE FROM semantic_backfill_state")
                conn.execute("DELETE FROM semantic_dirty_windows")
                conn.execute("DELETE FROM semantic_space_meta")
                if signature is not None:
                    conn.execute(
                        """
                        INSERT INTO semantic_space_meta (
                            id, vector_space_id, model_family, dim, pooling, norm,
                            canary_vector, min_score_threshold, updated_at
                        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            signature.vector_space_id,
                            signature.model_family,
                            signature.dim,
                            signature.pooling,
                            signature.norm,
                            _pack_fp32(signature.canary_vector),
                            float(min_score_threshold),
                            ts,
                        ),
                    )
                    self._maybe_create_vec_table(conn, signature.dim)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _insert_chunk_row(
        self,
        conn: sqlite3.Connection,
        chunk: SemanticChunk,
        vec_int8: bytes,
        vec_scale: float,
    ) -> None:
        existing_row = conn.execute(
            "SELECT chunk_rowid FROM semantic_chunks WHERE chunk_id = ?",
            (chunk.chunk_id,),
        ).fetchone()
        if existing_row is not None:
            if self._vec_table_ready:
                conn.execute(
                    "DELETE FROM semantic_vec WHERE rowid = ?",
                    (int(existing_row["chunk_rowid"]),),
                )
            conn.execute(
                "DELETE FROM semantic_chunks WHERE chunk_id = ?",
                (chunk.chunk_id,),
            )

        cursor = conn.execute(
            """
            INSERT INTO semantic_chunks (
                chunk_id, archive_id, source_account_id, conversation_id,
                start_created_at, end_created_at, start_record_key, end_record_key,
                anchor_record_key, message_count, char_count, text,
                message_keys_json, vec_int8, vec_scale
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chunk.chunk_id,
                chunk.archive_id,
                chunk.source_account_id,
                chunk.conversation_id,
                chunk.start_created_at,
                chunk.end_created_at,
                chunk.start_record_key,
                chunk.end_record_key,
                chunk.anchor_record_key,
                chunk.message_count,
                chunk.char_count,
                chunk.text,
                json.dumps(list(chunk.message_keys), ensure_ascii=False),
                vec_int8,
                float(vec_scale),
            ),
        )
        rowid = int(cursor.lastrowid) if cursor.lastrowid is not None else 0
        if self._vec_table_ready and rowid > 0:
            conn.execute(
                "INSERT INTO semantic_vec(rowid, embedding) VALUES (?, vec_int8(?))",
                (rowid, vec_int8),
            )

    def upsert_chunks(
        self,
        chunks: Sequence[SemanticChunk],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        """Quantize and insert/update chunks and their vectors atomically."""
        if len(chunks) != len(vectors):
            raise ValueError("chunks and vectors length mismatch")
        if not chunks:
            return 0

        space = self.get_space_meta()
        if space is None:
            raise RuntimeError("vector space metadata must be initialized before inserting chunks")
        expected_dim = space[0].dim

        quantized_pairs: list[tuple[bytes, float]] = []
        for vec in vectors:
            if len(vec) != expected_dim:
                raise SemanticSpaceMismatchError(
                    "vector dimension mismatch during upsert",
                    expected_space_id=space[0].vector_space_id,
                    observed_space_id=f"unknown@{len(vec)}",
                    expected_dim=expected_dim,
                    observed_dim=len(vec),
                    cosine=None,
                )
            quantized_pairs.append(quantize_int8(vec))

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for chunk, (vec_int8, vec_scale) in zip(chunks, quantized_pairs, strict=True):
                    self._insert_chunk_row(conn, chunk, vec_int8, vec_scale)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return len(chunks)

    def replace_window_chunks(
        self,
        *,
        archive_id: str,
        source_account_id: str | None,
        conversation_id: str,
        windows: Sequence[tuple[int, int]],
        completed_window: DirtyWindow | None = None,
        chunks: Sequence[SemanticChunk],
        vectors: Sequence[Sequence[float]],
    ) -> tuple[int, int]:
        """Atomically replace chunks overlapping `windows` in one conversation scope."""
        if len(chunks) != len(vectors):
            raise ValueError("chunks and vectors length mismatch")
        norm_account = source_account_id or ""
        if not windows and not chunks and completed_window is None:
            return 0, 0

        space = self.get_space_meta()
        if space is None:
            raise RuntimeError("vector space metadata must be initialized before replacing chunks")
        expected_dim = space[0].dim

        quantized_pairs: list[tuple[bytes, float]] = []
        for vec in vectors:
            if len(vec) != expected_dim:
                raise SemanticSpaceMismatchError(
                    "vector dimension mismatch during window replace",
                    expected_space_id=space[0].vector_space_id,
                    observed_space_id=f"unknown@{len(vec)}",
                    expected_dim=expected_dim,
                    observed_dim=len(vec),
                    cosine=None,
                )
            quantized_pairs.append(quantize_int8(vec))

        deleted = 0
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for win_start, win_end in windows:
                    rowids = [
                        int(row["chunk_rowid"])
                        for row in conn.execute(
                            """
                            SELECT chunk_rowid
                            FROM semantic_chunks
                            WHERE archive_id = ?
                              AND source_account_id = ?
                              AND conversation_id = ?
                              AND end_created_at >= ?
                              AND start_created_at <= ?
                            """,
                            (archive_id, norm_account, conversation_id, win_start, win_end),
                        ).fetchall()
                    ]
                    if rowids:
                        rowids_json = json.dumps(rowids)
                        if self._vec_table_ready:
                            conn.execute(
                                """
                                DELETE FROM semantic_vec
                                WHERE rowid IN (SELECT value FROM json_each(?))
                                """,
                                (rowids_json,),
                            )
                        cur = conn.execute(
                            """
                            DELETE FROM semantic_chunks
                            WHERE chunk_rowid IN (SELECT value FROM json_each(?))
                            """,
                            (rowids_json,),
                        )
                        deleted += int(cur.rowcount)

                for chunk, (vec_int8, vec_scale) in zip(chunks, quantized_pairs, strict=True):
                    self._insert_chunk_row(conn, chunk, vec_int8, vec_scale)
                if completed_window is not None:
                    conn.execute(
                        "DELETE FROM semantic_dirty_windows WHERE archive_id = ? "
                        "AND source_account_id = ? AND conversation_id = ? AND revision = ?",
                        (archive_id, norm_account, conversation_id, completed_window.revision),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return deleted, len(chunks)

    def count_chunks(self, archive_id: str | None = None) -> int:
        with closing(self._connect(read_only=True)) as conn:
            if archive_id is None:
                row = conn.execute("SELECT COUNT(*) FROM semantic_chunks").fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM semantic_chunks WHERE archive_id = ?",
                    (archive_id,),
                ).fetchone()
            return int(row[0]) if row is not None else 0

    def _row_to_hit(self, row: sqlite3.Row, score: float) -> StoredChunkHit:
        msg_keys_raw = json.loads(str(row["message_keys_json"]))
        message_keys = tuple(str(k) for k in msg_keys_raw)
        return StoredChunkHit(
            chunk_id=str(row["chunk_id"]),
            archive_id=str(row["archive_id"]),
            source_account_id=str(row["source_account_id"]),
            conversation_id=str(row["conversation_id"]),
            start_created_at=int(row["start_created_at"]),
            end_created_at=int(row["end_created_at"]),
            start_record_key=str(row["start_record_key"]),
            end_record_key=str(row["end_record_key"]),
            anchor_record_key=str(row["anchor_record_key"]),
            message_count=int(row["message_count"]),
            char_count=int(row["char_count"]),
            text=str(row["text"]),
            message_keys=message_keys,
            score=score,
            relevance_tier=relevance_tier_for_score(score),
        )

    def _scan_filtered_rows(
        self,
        conn: sqlite3.Connection,
        *,
        archive_id: str,
        source_account_id: str | None,
        conversation_id: str | None,
        date_from: int | None,
        date_to: int | None,
        query_q_bytes: bytes,
        min_score: float,
        limit: int,
    ) -> list[StoredChunkHit]:
        rows = conn.execute(
            """
            SELECT chunk_id, archive_id, source_account_id, conversation_id,
                   start_created_at, end_created_at, start_record_key, end_record_key,
                   anchor_record_key, message_count, char_count, text,
                   message_keys_json, vec_int8
            FROM semantic_chunks
            WHERE archive_id = ?
              AND (? IS NULL OR source_account_id = ?)
              AND (? IS NULL OR conversation_id = ?)
              AND (? IS NULL OR end_created_at >= ?)
              AND (? IS NULL OR start_created_at <= ?)
            """,
            (
                archive_id,
                source_account_id,
                source_account_id,
                conversation_id,
                conversation_id,
                date_from,
                date_from,
                date_to,
                date_to,
            ),
        ).fetchall()

        scored: list[StoredChunkHit] = []
        for row in rows:
            score = quantized_cosine(query_q_bytes, bytes(row["vec_int8"]))
            if score >= min_score:
                scored.append(self._row_to_hit(row, score))
        scored.sort(key=lambda hit: (-hit.score, -hit.end_created_at, hit.chunk_id))
        return scored[:limit]

    def release_query_cache(self) -> None:
        with self._scope_lock:
            self._scope_vectors = None

    def _cached_scope_search(
        self, conn: sqlite3.Connection, params: tuple[str | int | None, ...],
        query: bytes, min_score: float, limit: int,
    ) -> list[StoredChunkHit] | None:
        # Chunk rowids are AUTOINCREMENT. Every replacement allocates new rowids.
        # Within a read transaction, (count, max rowid) changes for every different
        # surviving set, even after deletions or writes through another store.
        count, newest = conn.execute(
            """SELECT COUNT(*), MAX(chunk_rowid) FROM semantic_chunks
               WHERE archive_id = ? AND conversation_id = ? AND (? IS NULL OR source_account_id = ?)
               AND (? IS NULL OR end_created_at >= ?) AND (? IS NULL OR start_created_at <= ?)""", params,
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
        with self._scope_lock:
            cached = self._scope_vectors
            if cached is None or cached.key != key:
                rows = conn.execute(
                    """SELECT chunk_rowid, vec_int8 FROM semantic_chunks
                       WHERE archive_id = ? AND conversation_id = ? AND (? IS NULL OR source_account_id = ?)
                       AND (? IS NULL OR end_created_at >= ?) AND (? IS NULL OR start_created_at <= ?)
                       ORDER BY end_created_at DESC, chunk_id""", params,
                ).fetchall()
                matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype=np.int8).reshape(count, len(query))
                lengths = np.sqrt(np.einsum("ij,ij->i", matrix, matrix, dtype=np.int32).astype(np.float64))
                cached = _ScopeVectors(key, tuple(int(row[0]) for row in rows), matrix, lengths)
                self._scope_vectors = cached
        vec = np.frombuffer(query, dtype=np.int8)
        dot = np.einsum("ij,j->i", cached.matrix, vec, dtype=np.int32)
        scores = dot / (cached.lengths * math.sqrt(int(np.einsum("i,i->", vec, vec, dtype=np.int32))))
        np.clip(scores, -1.0, 1.0, out=scores)
        # Stable ties retain SQL's newest-first, then chunk-id order.
        winners = np.argsort(-scores, kind="stable")[:limit]
        ranked = [(cached.row_ids[int(i)], float(scores[i])) for i in winners if scores[i] >= min_score]
        if not ranked:
            return []
        row_ids = json.dumps([row_id for row_id, _ in ranked])
        rows = conn.execute(
            "SELECT * FROM semantic_chunks WHERE chunk_rowid IN (SELECT value FROM json_each(?))", (row_ids,),
        )
        by_id = {int(row["chunk_rowid"]): row for row in rows}
        return [self._row_to_hit(by_id[row_id], score) for row_id, score in ranked]

    def search(
        self,
        *,
        archive_id: str,
        query_vector: Sequence[float],
        source_account_id: str | None = None,
        conversation_id: str | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
        limit: int = 20,
        min_score: float | None = None,
    ) -> list[StoredChunkHit]:
        """Search quantized chunk vectors with metadata filters and minimum score floor."""
        if source_account_id == "":
            raise ValueError("source_account_id filter must not be empty string")
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")

        with closing(self._connect(read_only=True, load_vec=conversation_id is None)) as conn:
            conn.execute("BEGIN")
            meta = conn.execute("SELECT vector_space_id, dim, min_score_threshold FROM semantic_space_meta WHERE id=1").fetchone()
            if meta is None:
                return []
            if len(query_vector) != meta["dim"]:
                raise SemanticSpaceMismatchError(
                    "query vector dimension mismatch", expected_space_id=str(meta["vector_space_id"]),
                    observed_space_id=f"query@{len(query_vector)}", expected_dim=int(meta["dim"]),
                    observed_dim=len(query_vector), cosine=None,
                )
            effective_min_score = float(meta["min_score_threshold"]) if min_score is None else min_score
            query_q_bytes, _ = quantize_int8(query_vector)
            if conversation_id is not None and self._vec_table_ready and self._has_vec_extension:
                params = (archive_id, conversation_id, source_account_id, source_account_id,
                          date_from, date_from, date_to, date_to)
                cached_hits = self._cached_scope_search(conn, params, query_q_bytes, effective_min_score, limit)
                if cached_hits is not None:
                    return cached_hits
                self._load_extension(conn)
                # Apply scope before native scoring; only fetch message text for the winning rows.
                sql = """
                    WITH best AS MATERIALIZED (
                        SELECT chunk_rowid, 1.0 - vec_distance_cosine(vec_int8(vec_int8), vec_int8(?)) AS score
                        FROM semantic_chunks
                        WHERE archive_id = ? AND conversation_id = ?
                          AND (? IS NULL OR source_account_id = ?)
                          AND (? IS NULL OR end_created_at >= ?)
                          AND (? IS NULL OR start_created_at <= ?)
                        ORDER BY score DESC, end_created_at DESC, chunk_id LIMIT ?
                    )
                    SELECT c.*, best.score FROM best JOIN semantic_chunks c USING (chunk_rowid)
                    WHERE best.score >= ? ORDER BY best.score DESC, c.end_created_at DESC, c.chunk_id
                """
                args = (query_q_bytes, archive_id, conversation_id, source_account_id, source_account_id,
                        date_from, date_from, date_to, date_to, limit, effective_min_score)
                return [
                    self._row_to_hit(row, float(row["score"])) for row in conn.execute(sql, args)
                ]
            count_row = conn.execute(
                """
                SELECT COUNT(*)
                FROM semantic_chunks
                WHERE archive_id = ?
                  AND (? IS NULL OR source_account_id = ?)
                  AND (? IS NULL OR conversation_id = ?)
                  AND (? IS NULL OR end_created_at >= ?)
                  AND (? IS NULL OR start_created_at <= ?)
                """,
                (
                    archive_id,
                    source_account_id,
                    source_account_id,
                    conversation_id,
                    conversation_id,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                ),
            ).fetchone()
            candidate_count = int(count_row[0]) if count_row is not None else 0
            if candidate_count == 0:
                return []

            if (
                not self._vec_table_ready
                or conversation_id is not None
                or candidate_count <= _SMALL_CANDIDATE_SCAN_THRESHOLD
            ):
                return self._scan_filtered_rows(
                    conn,
                    archive_id=archive_id,
                    source_account_id=source_account_id,
                    conversation_id=conversation_id,
                    date_from=date_from,
                    date_to=date_to,
                    query_q_bytes=query_q_bytes,
                    min_score=effective_min_score,
                    limit=limit,
                )

            total_row = conn.execute("SELECT COUNT(*) FROM semantic_chunks").fetchone()
            total_rows = int(total_row[0]) if total_row is not None else candidate_count
            vec_row = conn.execute("SELECT COUNT(*) FROM semantic_vec").fetchone()
            vec_rows = int(vec_row[0]) if vec_row is not None else 0
            if vec_rows < total_rows:
                return self._scan_filtered_rows(
                    conn,
                    archive_id=archive_id,
                    source_account_id=source_account_id,
                    conversation_id=conversation_id,
                    date_from=date_from,
                    date_to=date_to,
                    query_q_bytes=query_q_bytes,
                    min_score=effective_min_score,
                    limit=limit,
                )

            knn_k = min(total_rows, max(limit * 20, 200))

            knn_rows = conn.execute(
                """
                WITH knn AS (
                    SELECT rowid, distance
                    FROM semantic_vec
                    WHERE embedding MATCH vec_int8(?)
                      AND k = ?
                    ORDER BY distance
                )
                SELECT c.chunk_id, c.archive_id, c.source_account_id, c.conversation_id,
                       c.start_created_at, c.end_created_at, c.start_record_key,
                       c.end_record_key, c.anchor_record_key, c.message_count,
                       c.char_count, c.text, c.message_keys_json, c.vec_int8, knn.distance
                FROM knn
                JOIN semantic_chunks AS c ON c.chunk_rowid = knn.rowid
                WHERE c.archive_id = ?
                  AND (? IS NULL OR c.source_account_id = ?)
                  AND (? IS NULL OR c.conversation_id = ?)
                  AND (? IS NULL OR c.end_created_at >= ?)
                  AND (? IS NULL OR c.start_created_at <= ?)
                """,
                (
                    query_q_bytes,
                    knn_k,
                    archive_id,
                    source_account_id,
                    source_account_id,
                    conversation_id,
                    conversation_id,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                ),
            ).fetchall()

            # Starvation guard: if filtered KNN didn't exhaust archive/narrow filter, fall back to exact scan.
            if len(knn_rows) < limit and knn_k < total_rows:
                return self._scan_filtered_rows(
                    conn,
                    archive_id=archive_id,
                    source_account_id=source_account_id,
                    conversation_id=conversation_id,
                    date_from=date_from,
                    date_to=date_to,
                    query_q_bytes=query_q_bytes,
                    min_score=effective_min_score,
                    limit=limit,
                )

            hits: list[StoredChunkHit] = []
            for row in knn_rows:
                score = quantized_cosine(query_q_bytes, bytes(row["vec_int8"]))
                if score >= effective_min_score:
                    hits.append(self._row_to_hit(row, score))
            hits.sort(key=lambda hit: (-hit.score, -hit.end_created_at, hit.chunk_id))
            return hits[:limit]

    def get_backfill_state(self, archive_id: str) -> SemanticBackfillState | None:
        with closing(self._connect(read_only=True)) as conn:
            row = conn.execute(
                """
                SELECT archive_id, status, cursor_created_at, cursor_record_key,
                       covered_until_created_at, indexed_chunks, updated_at
                FROM semantic_backfill_state
                WHERE archive_id = ?
                """,
                (archive_id,),
            ).fetchone()
            if row is None:
                return None
            return SemanticBackfillState(
                archive_id=str(row["archive_id"]),
                status=cast(BackfillStatus, str(row["status"])),
                cursor_created_at=(
                    int(row["cursor_created_at"])
                    if row["cursor_created_at"] is not None
                    else None
                ),
                cursor_record_key=(
                    str(row["cursor_record_key"])
                    if row["cursor_record_key"] is not None
                    else None
                ),
                covered_until_created_at=(
                    int(row["covered_until_created_at"])
                    if row["covered_until_created_at"] is not None
                    else None
                ),
                indexed_chunks=int(row["indexed_chunks"]),
                updated_at=int(row["updated_at"]),
            )

    def upsert_backfill_state(
        self,
        *,
        archive_id: str,
        status: BackfillStatus,
        cursor_created_at: int | None,
        cursor_record_key: str | None,
        covered_until_created_at: int | None,
        indexed_chunks: int | None = None,
        now: int | None = None,
    ) -> SemanticBackfillState:
        ts = int(time.time()) if now is None else int(now)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if indexed_chunks is None:
                    cnt_row = conn.execute(
                        "SELECT COUNT(*) FROM semantic_chunks WHERE archive_id = ?",
                        (archive_id,),
                    ).fetchone()
                    actual_chunks = int(cnt_row[0]) if cnt_row is not None else 0
                else:
                    actual_chunks = int(indexed_chunks)

                conn.execute(
                    """
                    INSERT INTO semantic_backfill_state (
                        archive_id, status, cursor_created_at, cursor_record_key,
                        covered_until_created_at, indexed_chunks, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(archive_id) DO UPDATE SET
                        status = excluded.status,
                        cursor_created_at = excluded.cursor_created_at,
                        cursor_record_key = excluded.cursor_record_key,
                        covered_until_created_at = CASE
                            WHEN semantic_backfill_state.covered_until_created_at IS NULL
                                THEN excluded.covered_until_created_at
                            WHEN excluded.covered_until_created_at IS NULL
                                THEN semantic_backfill_state.covered_until_created_at
                            ELSE MIN(
                                semantic_backfill_state.covered_until_created_at,
                                excluded.covered_until_created_at
                            )
                        END,
                        indexed_chunks = excluded.indexed_chunks,
                        updated_at = excluded.updated_at
                    """,
                    (
                        archive_id,
                        status,
                        cursor_created_at,
                        cursor_record_key,
                        covered_until_created_at,
                        actual_chunks,
                        ts,
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        state = self.get_backfill_state(archive_id)
        if state is None:
            raise RuntimeError("failed to read back persisted backfill state")
        return state

    def enqueue_dirty_window(
        self,
        *,
        archive_id: str,
        source_account_id: str | None,
        conversation_id: str,
        min_created_at: int,
        max_created_at: int,
        reason: str = "late_message",
        now: int | None = None,
    ) -> None:
        ts = int(time.time()) if now is None else int(now)
        norm_account = source_account_id or ""
        low = min(int(min_created_at), int(max_created_at))
        high = max(int(min_created_at), int(max_created_at))
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO semantic_dirty_windows (
                        archive_id, source_account_id, conversation_id,
                        min_created_at, max_created_at, reason, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(archive_id, source_account_id, conversation_id) DO UPDATE SET
                        revision = semantic_dirty_windows.revision + 1,
                        min_created_at = MIN(
                            semantic_dirty_windows.min_created_at,
                            excluded.min_created_at
                        ),
                        max_created_at = MAX(
                            semantic_dirty_windows.max_created_at,
                            excluded.max_created_at
                        ),
                        reason = excluded.reason,
                        updated_at = excluded.updated_at
                    """,
                    (archive_id, norm_account, conversation_id, low, high, reason, ts),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def pending_dirty_windows(
        self, *, archive_id: str, limit: int = 32,
    ) -> list[DirtyWindow]:
        """Read work without removing it. A completed window is acknowledged on index commit."""
        with closing(self._connect(read_only=True)) as conn:
            rows = conn.execute(
                "SELECT * FROM semantic_dirty_windows WHERE archive_id = ? "
                "ORDER BY updated_at, source_account_id, conversation_id LIMIT ?",
                (archive_id, max(0, limit)),
            )
            return [DirtyWindow(**dict(row)) for row in rows]


__all__ = [
    "SEMANTIC_SCHEMA_COMPONENT",
    "SEMANTIC_SCHEMA_VERSION",
    "SemanticStore",
    "quantize_int8",
    "quantized_cosine",
]
