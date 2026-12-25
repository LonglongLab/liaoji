"""Quantized int8 `semantic.sqlite` vector store with `sqlite-vec` and Python fallback.

Shared between desktop and self-hosted server: strictly zero `numpy` imports so
desktop app-layer AST scans (`build_app_layer.scan_modules`) never see `numpy`.
Server deployments may inject an optional `ScopeVectorScorer` (see
`chat_archive.server.semantic.numpy_scorer.NumpyScopeScorer`).
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
import time
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Protocol, cast

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.adapters.sqlite.schema_version import (
    SEMANTIC_SCHEMA_VERSION,
    ensure_sqlite_schema_version,
    verify_sqlite_schema_versions,
)
from chat_archive.semantic.canary import l2_normalize
from chat_archive.semantic.models import (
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


class SqliteVecModule(Protocol):
    def load(self, conn: sqlite3.Connection) -> None: ...


class ScopeVectorScorer(Protocol):
    """Optional accelerated single-conversation scope scorer (e.g. server NumPy cache)."""

    def score_scope(
        self,
        conn: sqlite3.Connection,
        params: tuple[str | int | None, ...],
        query: bytes,
        min_score: float,
        limit: int,
    ) -> list[tuple[sqlite3.Row, float]] | None: ...

    def release(self) -> None: ...


def _load_sqlite_vec_module() -> SqliteVecModule | None:
    try:
        import sqlite_vec  # type: ignore[import-not-found]
    except ImportError:
        return None
    return cast(SqliteVecModule, sqlite_vec)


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


def _normalize_conversation_filter(
    conversation_id: str | None,
    conversation_ids: Sequence[str] | None,
) -> tuple[str | None, str | None, bool]:
    """Return `(single_conv_id, conv_ids_json, impossible_empty)`."""
    if conversation_ids is None:
        return conversation_id, None, False
    unique = tuple(dict.fromkeys(cid for cid in conversation_ids if cid))
    if conversation_id is not None:
        if conversation_id not in unique:
            return None, None, True
        return conversation_id, None, False
    if not unique:
        return None, None, True
    if len(unique) == 1:
        return unique[0], None, False
    return None, json.dumps(list(unique), ensure_ascii=False), False


class SemanticStore:
    """SQLite + optional `sqlite-vec` store for quantized conversation chunk vectors."""

    def __init__(
        self,
        database_path: Path,
        *,
        busy_timeout_ms: int = 5_000,
        require_vec: bool = False,
        vec_module: SqliteVecModule | None = None,
        scope_scorer: ScopeVectorScorer | None = None,
    ) -> None:
        if busy_timeout_ms <= 0:
            raise ValueError("busy_timeout_ms must be positive")
        self._database_path = database_path
        self._busy_timeout_ms = busy_timeout_ms
        self._scope_scorer = scope_scorer
        self._vec_module = vec_module if vec_module is not None else _load_sqlite_vec_module()
        if require_vec and self._vec_module is None:
            raise RuntimeError("sqlite-vec is required but not installed")
        self._has_vec_extension = self._vec_module is not None
        self._has_vec_cosine = self._probe_vec_cosine()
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
            migrations=(
                (2, self._migrate_reviewed_index),
                (3, self._migrate_short_fact_rebackfill),
                (4, self._migrate_v2a_nontext_rebackfill),
            ),
            required_tables=(
                "semantic_space_meta",
                "semantic_chunks",
                "semantic_backfill_state",
                "semantic_dirty_windows",
            ),
        )
        self._vec_table_ready = self._check_vec_table_exists()

    @property
    def database_path(self) -> Path:
        return self._database_path

    @property
    def has_vec_extension(self) -> bool:
        return self._has_vec_extension

    @property
    def has_vec_cosine(self) -> bool:
        return self._has_vec_cosine

    def storage_bytes(self) -> int:
        """Total bytes on disk used by `semantic.sqlite` and its WAL/SHM sidecars."""
        total = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self._database_path}{suffix}")
            try:
                if candidate.is_file() and not candidate.is_symlink():
                    total += candidate.stat().st_size
            except OSError:
                continue
        return total

    def delete_database(self) -> None:
        """Remove `semantic.sqlite` and WAL/SHM sidecars if present."""
        self.release_query_cache()
        self._vec_table_ready = False
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self._database_path}{suffix}")
            try:
                if candidate.exists() and not candidate.is_symlink():
                    candidate.unlink()
            except OSError:
                continue

    def _connect(
        self,
        *,
        wal: bool = False,
        read_only: bool = False,
        load_vec: bool = True,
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

    def _probe_vec_cosine(self) -> bool:
        """Probe `vec_distance_cosine` on an in-memory DB without touching disk."""
        if self._vec_module is None:
            return False
        try:
            with closing(sqlite3.connect(":memory:")) as conn:
                self._load_extension(conn)
                probe = struct.pack("4b", 127, 0, 0, 0)
                row = conn.execute(
                    "SELECT vec_distance_cosine(vec_int8(?), vec_int8(?))",
                    (probe, probe),
                ).fetchone()
                return row is not None and row[0] is not None
        except sqlite3.Error:
            return False

    def _check_vec_table_exists(self) -> bool:
        if not self._has_vec_extension or not self._database_path.exists():
            return False
        with closing(self._connect(read_only=True)) as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'semantic_vec'"
            ).fetchone()
            return row is not None

    def _migrate_reviewed_index(self, conn: sqlite3.Connection) -> None:
        conn.execute("DROP TABLE IF EXISTS semantic_vec")
        conn.execute("DELETE FROM semantic_chunks")
        conn.execute("DELETE FROM semantic_backfill_state")
        conn.execute("DROP TABLE IF EXISTS semantic_sync_watermarks")
        conn.execute("DROP TABLE IF EXISTS semantic_dirty_windows")
        self._apply_baseline_schema(conn)
        row = conn.execute("SELECT dim FROM semantic_space_meta WHERE id = 1").fetchone()
        if row is not None:
            self._maybe_create_vec_table(conn, int(row[0]))

    def _migrate_short_fact_rebackfill(self, conn: sqlite3.Connection) -> None:
        """Re-queue existing archives from newest to index newly eligible short facts.

        Preserves `semantic_chunks`, `semantic_vec`, `semantic_space_meta`, and
        `semantic_dirty_windows` so unchanged passages reuse existing int8 vectors
        with zero re-inference.
        """
        self._apply_baseline_schema(conn)
        conn.execute(
            """
            UPDATE semantic_backfill_state
            SET status = 'building',
                cursor_created_at = NULL,
                cursor_record_key = NULL,
                covered_until_created_at = NULL,
                updated_at = ?
            """,
            (int(time.time()),),
        )

    def _migrate_v2a_nontext_rebackfill(self, conn: sqlite3.Connection) -> None:
        """Re-queue existing archives from newest to index V2a clean non-text carriers.

        Preserves `semantic_chunks`, `semantic_vec`, `semantic_space_meta`, and
        `semantic_dirty_windows` so unchanged `text`/`audio` passages reuse existing
        int8 vectors with zero re-inference while newly eligible `quote`/`file`/`link`/
        curated `app` chunks are incrementally added.
        """
        self._apply_baseline_schema(conn)
        conn.execute(
            """
            UPDATE semantic_backfill_state
            SET status = 'building',
                cursor_created_at = NULL,
                cursor_record_key = NULL,
                covered_until_created_at = NULL,
                updated_at = ?
            """,
            (int(time.time()),),
        )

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
        self.release_query_cache()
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

    def _validate_quantized_pairs(
        self,
        quantized_pairs: Sequence[tuple[bytes, float]],
        *,
        space: tuple[VectorSpaceSignature, float],
        context: str,
    ) -> list[tuple[bytes, float]]:
        expected_dim = space[0].dim
        validated: list[tuple[bytes, float]] = []
        for vec_bytes, vec_scale in quantized_pairs:
            if len(vec_bytes) != expected_dim:
                raise SemanticSpaceMismatchError(
                    f"quantized vector dimension mismatch during {context}",
                    expected_space_id=space[0].vector_space_id,
                    observed_space_id=f"unknown@{len(vec_bytes)}",
                    expected_dim=expected_dim,
                    observed_dim=len(vec_bytes),
                    cosine=None,
                )
            validated.append((bytes(vec_bytes), float(vec_scale)))
        return validated

    def upsert_quantized_chunks(
        self,
        chunks: Sequence[SemanticChunk],
        quantized_pairs: Sequence[tuple[bytes, float]],
    ) -> int:
        """Insert/update chunks with pre-quantized `(int8_bytes, scale)` vectors atomically."""
        if len(chunks) != len(quantized_pairs):
            raise ValueError("chunks and quantized_pairs length mismatch")
        if not chunks:
            return 0
        space = self.get_space_meta()
        if space is None:
            raise RuntimeError("vector space metadata must be initialized before inserting chunks")
        validated = self._validate_quantized_pairs(quantized_pairs, space=space, context="upsert")
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for chunk, (vec_int8, vec_scale) in zip(chunks, validated, strict=True):
                    self._insert_chunk_row(conn, chunk, vec_int8, vec_scale)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return len(chunks)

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

        return self.upsert_quantized_chunks(chunks, quantized_pairs)

    def load_reusable_passage_vectors(
        self,
        *,
        expected_space_id: str,
        expected_dim: int,
        archive_id: str,
        source_account_id: str | None,
        conversation_id: str,
        windows: Sequence[tuple[int, int]],
        texts: Sequence[str],
        purpose: Literal["passage"] = "passage",
    ) -> dict[str, tuple[bytes, float]]:
        """Load existing quantized passage vectors for exact matching chunk texts.

        Reuse is strictly scoped to:
        - matching persisted vector space (`vector_space_id` and `dim`),
        - the exact `(archive_id, source_account_id, conversation_id)` scope,
        - overlapping time `windows`,
        - exact passage embedding input string (`chunk.text`),
        - `purpose == "passage"` only (never queries).
        """
        if purpose != "passage":
            raise ValueError("only passage vectors may be reused from semantic_chunks")
        if not windows or not texts or expected_dim <= 0:
            return {}
        wanted = set(texts)
        norm_account = source_account_id or ""
        reusable: dict[str, tuple[bytes, float]] = {}
        with closing(self._connect(read_only=True, load_vec=False)) as conn:
            meta = conn.execute(
                "SELECT vector_space_id, dim FROM semantic_space_meta WHERE id = 1"
            ).fetchone()
            if meta is None:
                return {}
            if str(meta["vector_space_id"]) != expected_space_id or int(meta["dim"]) != expected_dim:
                return {}
            for win_start, win_end in windows:
                if len(reusable) == len(wanted):
                    break
                rows = conn.execute(
                    """
                    SELECT text, vec_int8, vec_scale
                    FROM semantic_chunks
                    WHERE archive_id = ?
                      AND source_account_id = ?
                      AND conversation_id = ?
                      AND end_created_at >= ?
                      AND start_created_at <= ?
                    """,
                    (archive_id, norm_account, conversation_id, win_start, win_end),
                ).fetchall()
                for row in rows:
                    row_text = str(row["text"])
                    if row_text not in wanted or row_text in reusable:
                        continue
                    vec_bytes = bytes(row["vec_int8"])
                    if len(vec_bytes) == expected_dim:
                        reusable[row_text] = (vec_bytes, float(row["vec_scale"]))
        return reusable

    def replace_window_quantized_chunks(
        self,
        *,
        archive_id: str,
        source_account_id: str | None,
        conversation_id: str,
        windows: Sequence[tuple[int, int]],
        completed_window: DirtyWindow | None = None,
        chunks: Sequence[SemanticChunk],
        quantized_pairs: Sequence[tuple[bytes, float]],
    ) -> tuple[int, int]:
        """Atomically replace chunks overlapping `windows` using pre-quantized int8 vectors."""
        if len(chunks) != len(quantized_pairs):
            raise ValueError("chunks and quantized_pairs length mismatch")
        norm_account = source_account_id or ""
        if not windows and not chunks and completed_window is None:
            return 0, 0

        space = self.get_space_meta()
        if space is None:
            raise RuntimeError("vector space metadata must be initialized before replacing chunks")
        validated = self._validate_quantized_pairs(
            quantized_pairs, space=space, context="window replace"
        )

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

                for chunk, (vec_int8, vec_scale) in zip(chunks, validated, strict=True):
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
        if deleted > 0 or chunks:
            self.release_query_cache()
        return deleted, len(chunks)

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

        return self.replace_window_quantized_chunks(
            archive_id=archive_id,
            source_account_id=source_account_id,
            conversation_id=conversation_id,
            windows=windows,
            completed_window=completed_window,
            chunks=chunks,
            quantized_pairs=quantized_pairs,
        )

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
        conversation_ids_json: str | None,
        excluded_conversation_ids_json: str | None = None,
        date_from: int | None,
        date_to: int | None,
        query_q_bytes: bytes,
        min_score: float,
        limit: int,
    ) -> list[StoredChunkHit]:
        if self._has_vec_cosine:
            if conversation_id is not None:
                sql = """
                    WITH best AS MATERIALIZED (
                        SELECT chunk_rowid,
                               COALESCE(
                                   1.0 - vec_distance_cosine(vec_int8(vec_int8), vec_int8(?)),
                                   0.0
                               ) AS score
                        FROM semantic_chunks
                        WHERE archive_id = ?
                          AND conversation_id = ?
                          AND (? IS NULL OR source_account_id = ?)
                          AND (? IS NULL OR end_created_at >= ?)
                          AND (? IS NULL OR start_created_at <= ?)
                        ORDER BY score DESC, end_created_at DESC, chunk_id LIMIT ?
                    )
                    SELECT c.*, best.score FROM best JOIN semantic_chunks c USING (chunk_rowid)
                    WHERE best.score >= ? ORDER BY best.score DESC, c.end_created_at DESC, c.chunk_id
                """
                args: tuple[object, ...] = (
                    query_q_bytes,
                    archive_id,
                    conversation_id,
                    source_account_id,
                    source_account_id,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                    limit,
                    min_score,
                )
            elif conversation_ids_json is not None:
                sql = """
                    WITH best AS MATERIALIZED (
                        SELECT chunk_rowid,
                               COALESCE(
                                   1.0 - vec_distance_cosine(vec_int8(vec_int8), vec_int8(?)),
                                   0.0
                               ) AS score
                        FROM semantic_chunks
                        WHERE archive_id = ?
                          AND (? IS NULL OR source_account_id = ?)
                          AND conversation_id IN (SELECT value FROM json_each(?))
                          AND (? IS NULL OR end_created_at >= ?)
                          AND (? IS NULL OR start_created_at <= ?)
                        ORDER BY score DESC, end_created_at DESC, chunk_id LIMIT ?
                    )
                    SELECT c.*, best.score FROM best JOIN semantic_chunks c USING (chunk_rowid)
                    WHERE best.score >= ? ORDER BY best.score DESC, c.end_created_at DESC, c.chunk_id
                """
                args = (
                    query_q_bytes,
                    archive_id,
                    source_account_id,
                    source_account_id,
                    conversation_ids_json,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                    limit,
                    min_score,
                )
            else:
                sql = """
                    WITH best AS MATERIALIZED (
                        SELECT chunk_rowid,
                               COALESCE(
                                   1.0 - vec_distance_cosine(vec_int8(vec_int8), vec_int8(?)),
                                   0.0
                               ) AS score
                        FROM semantic_chunks
                        WHERE archive_id = ?
                          AND (? IS NULL OR source_account_id = ?)
                          AND (? IS NULL OR conversation_id NOT IN (SELECT value FROM json_each(?)))
                          AND (? IS NULL OR end_created_at >= ?)
                          AND (? IS NULL OR start_created_at <= ?)
                        ORDER BY score DESC, end_created_at DESC, chunk_id LIMIT ?
                    )
                    SELECT c.*, best.score FROM best JOIN semantic_chunks c USING (chunk_rowid)
                    WHERE best.score >= ? ORDER BY best.score DESC, c.end_created_at DESC, c.chunk_id
                """
                args = (
                    query_q_bytes,
                    archive_id,
                    source_account_id,
                    source_account_id,
                    excluded_conversation_ids_json,
                    excluded_conversation_ids_json,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                    limit,
                    min_score,
                )
            return [
                self._row_to_hit(row, max(-1.0, min(1.0, float(row["score"]))))
                for row in conn.execute(sql, args)
            ]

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
              AND (? IS NULL OR conversation_id IN (SELECT value FROM json_each(?)))
              AND (? IS NULL OR conversation_id NOT IN (SELECT value FROM json_each(?)))
              AND (? IS NULL OR end_created_at >= ?)
              AND (? IS NULL OR start_created_at <= ?)
            """,
            (
                archive_id,
                source_account_id,
                source_account_id,
                conversation_id,
                conversation_id,
                conversation_ids_json,
                conversation_ids_json,
                excluded_conversation_ids_json,
                excluded_conversation_ids_json,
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
        if self._scope_scorer is not None:
            self._scope_scorer.release()

    def search(
        self,
        *,
        archive_id: str,
        query_vector: Sequence[float],
        source_account_id: str | None = None,
        conversation_id: str | None = None,
        conversation_ids: Sequence[str] | None = None,
        excluded_conversation_ids: Sequence[str] | None = None,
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

        excluded_set = frozenset(cid for cid in (excluded_conversation_ids or ()) if cid)
        effective_conv_id = conversation_id
        effective_conv_ids = conversation_ids
        if excluded_set:
            if effective_conv_id is not None and effective_conv_id in excluded_set:
                return []
            if effective_conv_ids is not None:
                filtered = tuple(cid for cid in effective_conv_ids if cid not in excluded_set)
                if not filtered:
                    return []
                effective_conv_ids = filtered

        eff_conv_id, conv_ids_json, impossible = _normalize_conversation_filter(
            effective_conv_id, effective_conv_ids
        )
        if impossible:
            return []
        excluded_json = (
            json.dumps(sorted(excluded_set), ensure_ascii=False)
            if excluded_set and eff_conv_id is None and conv_ids_json is None
            else None
        )

        defer_vec = eff_conv_id is not None and self._scope_scorer is not None
        with closing(self._connect(read_only=True, load_vec=not defer_vec)) as conn:
            conn.execute("BEGIN")
            meta = conn.execute(
                "SELECT vector_space_id, dim, min_score_threshold FROM semantic_space_meta WHERE id=1"
            ).fetchone()
            if meta is None:
                return []
            if len(query_vector) != meta["dim"]:
                raise SemanticSpaceMismatchError(
                    "query vector dimension mismatch",
                    expected_space_id=str(meta["vector_space_id"]),
                    observed_space_id=f"query@{len(query_vector)}",
                    expected_dim=int(meta["dim"]),
                    observed_dim=len(query_vector),
                    cosine=None,
                )
            effective_min_score = (
                float(meta["min_score_threshold"]) if min_score is None else min_score
            )
            query_q_bytes, _ = quantize_int8(query_vector)

            if eff_conv_id is not None and (self._scope_scorer is not None or self._has_vec_cosine):
                if self._scope_scorer is not None:
                    params = (
                        archive_id,
                        eff_conv_id,
                        source_account_id,
                        source_account_id,
                        date_from,
                        date_from,
                        date_to,
                        date_to,
                    )
                    scored_rows = self._scope_scorer.score_scope(
                        conn, params, query_q_bytes, effective_min_score, limit
                    )
                    if scored_rows is not None:
                        return [self._row_to_hit(row, score) for row, score in scored_rows]
                    self._load_extension(conn)
                if self._has_vec_cosine:
                    return self._scan_filtered_rows(
                        conn,
                        archive_id=archive_id,
                        source_account_id=source_account_id,
                        conversation_id=eff_conv_id,
                        conversation_ids_json=None,
                        date_from=date_from,
                        date_to=date_to,
                        query_q_bytes=query_q_bytes,
                        min_score=effective_min_score,
                        limit=limit,
                    )

            count_row = conn.execute(
                """
                SELECT COUNT(*)
                FROM semantic_chunks
                WHERE archive_id = ?
                  AND (? IS NULL OR source_account_id = ?)
                  AND (? IS NULL OR conversation_id = ?)
                  AND (? IS NULL OR conversation_id IN (SELECT value FROM json_each(?)))
                  AND (? IS NULL OR conversation_id NOT IN (SELECT value FROM json_each(?)))
                  AND (? IS NULL OR end_created_at >= ?)
                  AND (? IS NULL OR start_created_at <= ?)
                """,
                (
                    archive_id,
                    source_account_id,
                    source_account_id,
                    eff_conv_id,
                    eff_conv_id,
                    conv_ids_json,
                    conv_ids_json,
                    excluded_json,
                    excluded_json,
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
                or eff_conv_id is not None
                or conv_ids_json is not None
                or candidate_count <= _SMALL_CANDIDATE_SCAN_THRESHOLD
            ):
                return self._scan_filtered_rows(
                    conn,
                    archive_id=archive_id,
                    source_account_id=source_account_id,
                    conversation_id=eff_conv_id,
                    conversation_ids_json=conv_ids_json,
                    excluded_conversation_ids_json=excluded_json,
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
                    conversation_id=eff_conv_id,
                    conversation_ids_json=conv_ids_json,
                    excluded_conversation_ids_json=excluded_json,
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
                  AND (? IS NULL OR c.conversation_id NOT IN (SELECT value FROM json_each(?)))
                  AND (? IS NULL OR c.end_created_at >= ?)
                  AND (? IS NULL OR c.start_created_at <= ?)
                """,
                (
                    query_q_bytes,
                    knn_k,
                    archive_id,
                    source_account_id,
                    source_account_id,
                    eff_conv_id,
                    eff_conv_id,
                    excluded_json,
                    excluded_json,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                ),
            ).fetchall()

            if len(knn_rows) < limit and knn_k < total_rows:
                return self._scan_filtered_rows(
                    conn,
                    archive_id=archive_id,
                    source_account_id=source_account_id,
                    conversation_id=eff_conv_id,
                    conversation_ids_json=conv_ids_json,
                    excluded_conversation_ids_json=excluded_json,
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
        self,
        *,
        archive_id: str,
        limit: int = 32,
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
    "ScopeVectorScorer",
    "SemanticStore",
    "SqliteVecModule",
    "quantize_int8",
    "quantized_cosine",
]
