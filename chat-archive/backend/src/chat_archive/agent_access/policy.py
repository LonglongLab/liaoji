"""Versioned authorization, independent of archive data and device upload credentials."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import string
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.adapters.sqlite.guards import BoundedWriterLock
from chat_archive.adapters.sqlite.schema_version import (
    AGENT_POLICY_SCHEMA_VERSION,
    AGENT_SELECTIONS_SCHEMA_VERSION,
    ensure_sqlite_schema_version,
)

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=512)]
DEFAULT_SELECTION_TTL_SECONDS = 86_400
MAX_SELECTION_MESSAGES = 500
MAX_SELECTION_HANDOFFS = 200
_BASE62 = string.ascii_letters + string.digits
_SELECTION_MESSAGE_IDS = TypeAdapter(tuple[Identifier, ...])


class ChatScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["selected", "all"]
    conversation_ids: tuple[Identifier, ...] = Field(default=(), max_length=500)
    allow_favorites: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_mode(self) -> ChatScope:
        ids = self.conversation_ids
        if (self.mode == "selected") != bool(ids) or len(set(ids)) != len(ids):
            raise ValueError("Invalid conversation selection")
        return self

    def allows(self, conversation_id: str) -> bool:
        return self.mode == "all" or conversation_id in self.conversation_ids


@dataclass(frozen=True)
class Grant:
    id: str
    archive_id: str
    account_id: str
    version: int
    scope: ChatScope | None


@dataclass(frozen=True)
class SelectionHandoff:
    selection_id: str
    archive_id: str
    account_id: str
    conversation_id: str
    message_ids: tuple[str, ...]
    created_at: int
    expires_at: int
    last_accessed_at: int


class PolicyConflict(Exception):
    """The caller must re-read the effective policy before trying a new edit."""


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PolicyStore:
    def __init__(self, path: Path, *, busy_timeout_ms: int = 5_000) -> None:
        if busy_timeout_ms <= 0:
            raise ValueError("policy busy timeout must be positive")
        self.path = path
        self._busy_timeout_ms = busy_timeout_ms
        self._writer_lock = BoundedWriterLock(name="agent-access")

    @contextmanager
    def transaction(self, *, write: bool = False) -> Generator[sqlite3.Connection]:
        if write:
            with self._writer_lock, closing(
                open_sqlite(
                    self.path,
                    busy_timeout_ms=self._busy_timeout_ms,
                    wal=False,
                    guard_name="agent-access",
                )
            ) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN IMMEDIATE")
                try:
                    yield connection
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
            return
        with closing(
            open_sqlite(
                self.path,
                busy_timeout_ms=self._busy_timeout_ms,
                wal=False,
                guard_name="agent-access",
            )
        ) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection

    def initialize(self) -> None:
        ensure_sqlite_schema_version(
            self.path,
            component="agent_policy",
            target_version=AGENT_POLICY_SCHEMA_VERSION,
            connect=lambda: open_sqlite(
                self.path,
                busy_timeout_ms=self._busy_timeout_ms,
                wal=True,
                guard_name="agent-access",
            ),
            baseline_fn=self._apply_baseline_schema,
        )
        ensure_sqlite_schema_version(
            self.path,
            component="agent_selections",
            target_version=AGENT_SELECTIONS_SCHEMA_VERSION,
            connect=lambda: open_sqlite(
                self.path,
                busy_timeout_ms=self._busy_timeout_ms,
                wal=True,
                guard_name="agent-access",
            ),
            baseline_fn=self._apply_selections_baseline_schema,
            required_tables=("selection_handoffs",),
        )

    @staticmethod
    def _apply_selections_baseline_schema(db: sqlite3.Connection) -> None:
        for statement in (
            """
            CREATE TABLE IF NOT EXISTS selection_handoffs (
                selection_id TEXT PRIMARY KEY,
                archive_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                message_ids_json TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                last_accessed_at INTEGER NOT NULL
            ) WITHOUT ROWID
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_selection_handoffs_expires
                ON selection_handoffs (expires_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_selection_handoffs_lru
                ON selection_handoffs (last_accessed_at, selection_id)
            """,
        ):
            db.execute(statement)

    @staticmethod
    def _apply_baseline_schema(db: sqlite3.Connection) -> None:
        for statement in (
            """
            CREATE TABLE IF NOT EXISTS grants (
                id TEXT PRIMARY KEY, archive_id TEXT NOT NULL, account_id TEXT NOT NULL,
                version INTEGER NOT NULL, scope TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS policy_operations (
                grant_id TEXT NOT NULL REFERENCES grants(id),
                operation_id TEXT NOT NULL, request_digest TEXT NOT NULL,
                PRIMARY KEY (grant_id, operation_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS connections (
                id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(id),
                token_digest TEXT UNIQUE NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS grant_creation (
                archive_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                grant_id TEXT NOT NULL REFERENCES grants(id), request_digest TEXT NOT NULL,
                PRIMARY KEY (archive_id, operation_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS declined_chats (
                grant_id TEXT NOT NULL REFERENCES grants(id), conversation_id TEXT NOT NULL,
                PRIMARY KEY (grant_id, conversation_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS agent_service (
                id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL
            )
            """,
            "INSERT OR IGNORE INTO agent_service VALUES (1, 0)",
        ):
            db.execute(statement)

    @staticmethod
    def _grant(row: sqlite3.Row) -> Grant:
        return Grant(
            row["id"], row["archive_id"], row["account_id"], row["version"],
            ChatScope.model_validate_json(row["scope"]) if row["scope"] is not None else None,
        )

    def enabled(self) -> bool:
        with self.transaction() as db:
            return bool(db.execute("SELECT enabled FROM agent_service WHERE id=1").fetchone()[0])

    def set_enabled(self, enabled: bool) -> None:
        with self.transaction(write=True) as db:
            db.execute("UPDATE agent_service SET enabled=? WHERE id=1", (enabled,))

    def list_grants(self, archive_id: str) -> tuple[Grant, ...]:
        with self.transaction() as db:
            return tuple(self._grant(row) for row in db.execute(
                "SELECT * FROM grants WHERE archive_id=? AND scope IS NOT NULL ORDER BY rowid",
                (archive_id,),
            ))

    def get_grant(self, grant_id: str, archive_id: str) -> Grant | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM grants WHERE id=? AND archive_id=?",
                             (grant_id, archive_id)).fetchone()
        return self._grant(row) if row is not None else None

    def additions(self, grant: Grant, requested: tuple[str, ...]) -> tuple[str, ...]:
        if grant.scope is None or grant.scope.mode == "all":
            return ()
        return tuple(sorted(set(requested) - set(self.declined(grant)) - set(grant.scope.conversation_ids)))

    def declined(self, grant: Grant) -> tuple[str, ...]:
        with self.transaction() as db:
            return tuple(
                row[0] for row in db.execute(
                    "SELECT conversation_id FROM declined_chats WHERE grant_id=? ORDER BY conversation_id",
                    (grant.id,),
                )
            )

    def decline(self, grant: Grant, ids: tuple[str, ...]) -> None:
        with self.transaction(write=True) as db:
            current = db.execute("SELECT version FROM grants WHERE id=? AND scope IS NOT NULL",
                                 (grant.id,)).fetchone()
            if current is None or current[0] != grant.version:
                raise PolicyConflict
            db.executemany("INSERT OR IGNORE INTO declined_chats VALUES (?, ?)",
                           [(grant.id, cid) for cid in ids])


    def create(
        self, archive_id: str, account_id: str, scope: ChatScope, operation_id: str | None = None
    ) -> Grant:
        grant = Grant(secrets.token_urlsafe(18), archive_id, account_id, 1, scope)
        digest = token_digest(json.dumps([account_id, scope.model_dump_json()]))
        with self.transaction(write=True) as db:
            if operation_id is not None:
                row = db.execute("""
                    SELECT g.*, c.request_digest FROM grant_creation c JOIN grants g ON g.id=c.grant_id
                    WHERE c.archive_id=? AND c.operation_id=?
                    """, (archive_id, operation_id)).fetchone()
                if row is not None:
                    if row["request_digest"] != digest:
                        raise PolicyConflict
                    return self._grant(row)
            db.execute(
                "INSERT INTO grants VALUES (?, ?, ?, ?, ?)",
                (grant.id, archive_id, account_id, grant.version, scope.model_dump_json()),
            )
            if operation_id is not None:
                db.execute("INSERT INTO grant_creation VALUES (?,?,?,?)",
                           (archive_id, operation_id, grant.id, digest))
        return grant

    def change(
        self,
        grant_id: str,
        archive_id: str,
        *,
        expected_version: int,
        operation_id: str,
        scope: ChatScope | None,
    ) -> Grant:
        scope_json = scope.model_dump_json() if scope is not None else None
        fingerprint = token_digest(json.dumps([expected_version, scope_json]))
        with self.transaction(write=True) as db:
            row = db.execute(
                "SELECT * FROM grants WHERE id=? AND archive_id=?", (grant_id, archive_id)
            ).fetchone()
            if row is None:
                raise PolicyConflict
            current = self._grant(row)
            applied = db.execute(
                "SELECT request_digest FROM policy_operations WHERE grant_id=? AND operation_id=?",
                (grant_id, operation_id),
            ).fetchone()
            if applied is not None:
                if applied[0] != fingerprint:
                    raise PolicyConflict
                return current
            if current.scope is None or current.version != expected_version:
                raise PolicyConflict
            db.execute("UPDATE grants SET version=version+1, scope=? WHERE id=?",
                       (scope_json, grant_id))
            db.execute("INSERT INTO policy_operations VALUES (?, ?, ?)",
                       (grant_id, operation_id, fingerprint))
            if scope is None:
                db.execute("DELETE FROM connections WHERE grant_id=?", (grant_id,))
            return Grant(grant_id, archive_id, current.account_id, current.version + 1, scope)

    def authenticate(self, token: str) -> tuple[str, Grant] | None:
        with self.transaction() as db:
            row = db.execute(
                """
                SELECT c.id AS connection_id, g.* FROM connections AS c
                JOIN grants AS g ON g.id=c.grant_id
                JOIN agent_service AS s ON s.id=1 AND s.enabled=1
                WHERE c.token_digest=? AND g.scope IS NOT NULL
                """,
                (token_digest(token),),
            ).fetchone()
        return (row["connection_id"], self._grant(row)) if row is not None else None

    def create_selection(
        self,
        archive_id: str,
        account_id: str,
        conversation_id: str,
        message_ids: Sequence[str],
        *,
        ttl_seconds: int = DEFAULT_SELECTION_TTL_SECONDS,
        now: int | None = None,
    ) -> SelectionHandoff:
        if ttl_seconds <= 0:
            raise ValueError("selection ttl must be positive")
        raw_ids = tuple(message_ids)
        if not 1 <= len(raw_ids) <= MAX_SELECTION_MESSAGES:
            raise ValueError("selection must contain 1 to 500 messages")
        normalized = tuple(dict.fromkeys(raw_ids))
        if any(not 1 <= len(mid) <= 512 for mid in normalized):
            raise ValueError("invalid message identifier in selection")
        now_ts = int(time.time()) if now is None else int(now)
        expires_at = now_ts + ttl_seconds
        payload_json = json.dumps(list(normalized), ensure_ascii=False, separators=(",", ":"))
        with self.transaction(write=True) as db:
            db.execute("DELETE FROM selection_handoffs WHERE expires_at <= ?", (now_ts,))
            count = int(db.execute("SELECT COUNT(*) FROM selection_handoffs").fetchone()[0])
            if count >= MAX_SELECTION_HANDOFFS:
                to_evict = count - MAX_SELECTION_HANDOFFS + 1
                db.execute(
                    """
                    DELETE FROM selection_handoffs
                    WHERE selection_id IN (
                        SELECT selection_id FROM selection_handoffs
                        ORDER BY last_accessed_at ASC, created_at ASC, selection_id ASC
                        LIMIT ?
                    )
                    """,
                    (to_evict,),
                )
            selection_id = ""
            for _attempt in range(16):
                candidate = "sel_" + "".join(secrets.choice(_BASE62) for _ in range(12))
                try:
                    db.execute(
                        """
                        INSERT INTO selection_handoffs (
                            selection_id, archive_id, account_id, conversation_id,
                            message_ids_json, created_at, expires_at, last_accessed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            candidate,
                            archive_id,
                            account_id,
                            conversation_id,
                            payload_json,
                            now_ts,
                            expires_at,
                            now_ts,
                        ),
                    )
                    selection_id = candidate
                    break
                except sqlite3.IntegrityError:
                    continue
            if not selection_id:
                raise RuntimeError("failed to allocate unique selection_id")
        return SelectionHandoff(
            selection_id=selection_id,
            archive_id=archive_id,
            account_id=account_id,
            conversation_id=conversation_id,
            message_ids=normalized,
            created_at=now_ts,
            expires_at=expires_at,
            last_accessed_at=now_ts,
        )

    def get_selection(
        self,
        selection_id: str,
        *,
        archive_id: str,
        account_id: str,
        is_conversation_allowed: Callable[[str], bool],
        now: int | None = None,
    ) -> SelectionHandoff | None:
        now_ts = int(time.time()) if now is None else int(now)
        with self.transaction(write=True) as db:
            db.execute("DELETE FROM selection_handoffs WHERE expires_at <= ?", (now_ts,))
            row = db.execute(
                """
                SELECT selection_id, archive_id, account_id, conversation_id,
                       message_ids_json, created_at, expires_at, last_accessed_at
                FROM selection_handoffs
                WHERE selection_id = ?
                """,
                (selection_id,),
            ).fetchone()
            if row is None or int(row["expires_at"]) <= now_ts:
                return None
            if str(row["archive_id"]) != archive_id or str(row["account_id"]) != account_id:
                return None
            conversation_id = str(row["conversation_id"])
            if not is_conversation_allowed(conversation_id):
                return None
            db.execute(
                "UPDATE selection_handoffs SET last_accessed_at = ? WHERE selection_id = ?",
                (now_ts, selection_id),
            )
            message_ids = _SELECTION_MESSAGE_IDS.validate_json(str(row["message_ids_json"]))
        return SelectionHandoff(
            selection_id=str(row["selection_id"]),
            archive_id=str(row["archive_id"]),
            account_id=str(row["account_id"]),
            conversation_id=conversation_id,
            message_ids=message_ids,
            created_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
            last_accessed_at=now_ts,
        )
