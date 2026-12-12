"""Self-hosted SQLite schema version tracking and fail-closed startup guards.

Every self-hosted server SQLite database stamps its applied schema version per
component in ``schema_meta(component, version, updated_at)``.

Key guarantees:
1. **Zero-byte-modification fail-closed guard**: before opening a database
   read-write or enabling WAL, a read-only check inspects ``schema_meta``. If
   any component's stored version is higher than ``target_version``, startup
   raises :class:`SchemaVersionTooNewError` (``REMOTE_SCHEMA_FROM_NEWER_VERSION``)
   without modifying a single byte of the file or creating WAL/SHM sidecars.
2. **Fast no-op path**: when the stored version already equals
   ``target_version``, initialization returns immediately without acquiring a
   write lock or running DDL.
3. **Atomic adoption & step migrations**: legacy unversioned databases (no
   ``schema_meta`` row yet) adopt ``target_version`` via ``baseline_fn`` inside
   a single ``BEGIN IMMEDIATE`` transaction; forward version bumps execute each
   ordered ``(step_version, step_fn)`` in its own atomic ``BEGIN IMMEDIATE``
   transaction (never ``executescript()``).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from types import MappingProxyType

from chat_archive.adapters.sqlite.connection import open_sqlite

_MAX_SNAPSHOT_ATTEMPTS = 5

SCHEMA_VERSION_TOO_NEW_CODE = "REMOTE_SCHEMA_FROM_NEWER_VERSION"

METADATA_SCHEMA_VERSION = 3
BLOB_STATE_SCHEMA_VERSION = 1
DEVICE_AUTH_SCHEMA_VERSION = 1
BROWSER_AUTH_SCHEMA_VERSION = 1
BROWSER_REAUTH_SCHEMA_VERSION = 1
OBJECT_STORAGE_CONFIG_SCHEMA_VERSION = 1
BACKUP_CONFIG_SCHEMA_VERSION = 1
SHARES_SCHEMA_VERSION = 1
AGENT_POLICY_SCHEMA_VERSION = 1
AGENT_OAUTH_SCHEMA_VERSION = 1
AGENT_POLICY_LINKS_SCHEMA_VERSION = 1
AGENT_SELECTIONS_SCHEMA_VERSION = 1
REMOTE_SEARCH_SCHEMA_VERSION = 1
SEMANTIC_CONFIG_SCHEMA_VERSION = 2
SEMANTIC_SCHEMA_VERSION = 4

SERVER_SQLITE_MAX_SCHEMA_VERSIONS: Mapping[str, Mapping[str, int]] = MappingProxyType(
    {
        "metadata.sqlite": MappingProxyType({"metadata": METADATA_SCHEMA_VERSION}),
        "blob-state.sqlite": MappingProxyType({"blob_state": BLOB_STATE_SCHEMA_VERSION}),
        "auth.sqlite": MappingProxyType(
            {
                "device_auth": DEVICE_AUTH_SCHEMA_VERSION,
                "browser_auth": BROWSER_AUTH_SCHEMA_VERSION,
                "browser_reauth": BROWSER_REAUTH_SCHEMA_VERSION,
            }
        ),
        "object-storage.sqlite": MappingProxyType(
            {"object_storage_config": OBJECT_STORAGE_CONFIG_SCHEMA_VERSION}
        ),
        "backup.sqlite": MappingProxyType({"backup_config": BACKUP_CONFIG_SCHEMA_VERSION}),
        "shares.sqlite": MappingProxyType({"shares": SHARES_SCHEMA_VERSION}),
        "agent-access.sqlite": MappingProxyType(
            {
                "agent_policy": AGENT_POLICY_SCHEMA_VERSION,
                "agent_oauth": AGENT_OAUTH_SCHEMA_VERSION,
                "agent_policy_links": AGENT_POLICY_LINKS_SCHEMA_VERSION,
                "agent_selections": AGENT_SELECTIONS_SCHEMA_VERSION,
            }
        ),
        "search.sqlite": MappingProxyType({"remote_search": REMOTE_SEARCH_SCHEMA_VERSION}),
        "semantic-config.sqlite": MappingProxyType(
            {"semantic_config": SEMANTIC_CONFIG_SCHEMA_VERSION}
        ),
        "semantic.sqlite": MappingProxyType({"semantic": SEMANTIC_SCHEMA_VERSION}),
    }
)

ALL_KNOWN_COMPONENT_MAX_VERSIONS: Mapping[str, int] = MappingProxyType(
    {
        component: max_version
        for components in SERVER_SQLITE_MAX_SCHEMA_VERSIONS.values()
        for component, max_version in components.items()
    }
)

_CREATE_SCHEMA_META_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    component TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

_UPSERT_SCHEMA_META_SQL = """
INSERT INTO schema_meta (component, version, updated_at)
VALUES (?, ?, ?)
ON CONFLICT(component) DO UPDATE SET
    version = excluded.version,
    updated_at = excluded.updated_at
"""


class SchemaVersionTooNewError(RuntimeError):
    """Raised when a SQLite database was written by a newer server schema version."""

    def __init__(
        self,
        *,
        component: str,
        found_version: int,
        max_supported_version: int,
    ) -> None:
        self.code = SCHEMA_VERSION_TOO_NEW_CODE
        self.component = component
        self.found_version = found_version
        self.max_supported_version = max_supported_version
        super().__init__(
            f"{SCHEMA_VERSION_TOO_NEW_CODE}: {component} schema version "
            f"{found_version} exceeds supported version {max_supported_version}"
        )


class SchemaSnapshotInconsistentError(RuntimeError):
    """Raised when concurrent writes prevent a consistent read-only SQLite snapshot."""

    def __init__(self) -> None:
        super().__init__(
            "SQLite schema version check failed: concurrent writes prevented a consistent read-only snapshot"
        )


def _has_schema_meta(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
    ).fetchone()
    return row is not None


def _parse_version_value(value: object, *, component: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid schema_meta version for component {component}")
    return value


def read_component_schema_version(
    connection: sqlite3.Connection,
    component: str,
) -> int | None:
    """Read one component's schema version from an open SQLite connection."""
    if not _has_schema_meta(connection):
        return None
    row = connection.execute(
        "SELECT version FROM schema_meta WHERE component = ?",
        (component,),
    ).fetchone()
    if row is None:
        return None
    return _parse_version_value(row[0], component=component)


def read_all_component_schema_versions(
    connection: sqlite3.Connection,
) -> dict[str, int]:
    """Read all recorded ``schema_meta`` component versions from an open connection."""
    if not _has_schema_meta(connection):
        return {}
    rows = connection.execute(
        "SELECT component, version FROM schema_meta ORDER BY component"
    ).fetchall()
    return {
        str(row[0]): _parse_version_value(row[1], component=str(row[0]))
        for row in rows
    }


_FileToken = tuple[int, int, int, int, bytes] | None
_DatabaseToken = tuple[_FileToken, _FileToken, _FileToken, _FileToken]


def _file_snapshot_token(
    path: Path,
    *,
    prefix_bytes: int = 0,
    hash_full: bool = False,
) -> _FileToken:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    payload = b""
    if st.st_size > 0:
        if hash_full:
            try:
                with path.open("rb") as handle:
                    payload = hashlib.file_digest(handle, "sha256").digest()
            except FileNotFoundError:
                return None
        elif prefix_bytes > 0:
            try:
                with path.open("rb") as handle:
                    payload = handle.read(prefix_bytes)
            except FileNotFoundError:
                return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, payload)


def _database_snapshot_token(database_path: Path) -> _DatabaseToken:
    """Capture a change-sensitive fingerprint across main DB, WAL, SHM, and rollback journal."""
    return (
        _file_snapshot_token(database_path, prefix_bytes=100),
        _file_snapshot_token(Path(f"{database_path}-wal"), hash_full=True),
        _file_snapshot_token(Path(f"{database_path}-shm"), prefix_bytes=128),
        _file_snapshot_token(Path(f"{database_path}-journal"), prefix_bytes=32),
    )


def _stage_probe_file(source: Path, destination: Path, *, allow_hardlink: bool) -> bool:
    if allow_hardlink:
        try:
            os.link(source, destination)
            return True
        except FileNotFoundError:
            raise
        except OSError:
            destination.unlink(missing_ok=True)
    shutil.copyfile(source, destination)
    return False


def _read_consistent_sqlite_snapshot[T](
    database_path: Path,
    reader: Callable[[sqlite3.Connection], T],
    *,
    default: T,
) -> T:
    """Execute ``reader`` against a consistent, sidecar-free read-only snapshot of ``database_path``.

    - When neither a non-empty ``-wal`` nor a non-empty ``-journal`` exists, SQLite's
      ``mode=ro&immutable=1`` reads the main file directly without creating ``-wal``/``-shm``
      sidecars (even when the database header records WAL journal mode), and verifies the
      database state token did not change during the read.
    - When a non-empty ``-wal`` exists, staging the main file and ``-wal`` into a disposable
      temp directory lets SQLite replay committed WAL frames into a temporary ``-shm`` file
      while leaving the source directory untouched. The source state token is verified before
      and after staging (and after reading when hardlinked) so a checkpoint or truncation
      between staging main DB and WAL can never return a stale pre-checkpoint version.
    - When a non-empty rollback ``-journal`` exists, copying into a disposable temp directory
      allows SQLite to roll back uncommitted frames on the isolated copy after verifying the
      source state token remained stable across both copies.
    - If concurrent writes prevent confirming snapshot consistency within the retry budget,
      raises :class:`SchemaSnapshotInconsistentError` (fail-closed).
    """
    wal_path = Path(f"{database_path}-wal")
    journal_path = Path(f"{database_path}-journal")

    for _attempt in range(_MAX_SNAPSHOT_ATTEMPTS):
        try:
            token_before = _database_snapshot_token(database_path)
        except OSError:
            continue
        db_state, wal_state, shm_state, journal_state = token_before
        if db_state is None or db_state[2] == 0:
            try:
                if _database_snapshot_token(database_path) == token_before:
                    return default
            except OSError:
                pass
            continue

        has_journal = journal_state is not None and journal_state[2] > 0
        has_wal = wal_state is not None and wal_state[2] > 0
        has_shm = shm_state is not None

        try:
            if has_journal:
                with tempfile.TemporaryDirectory(prefix="chat-archive-schema-probe-") as tmpdir:
                    probe_db = Path(tmpdir) / "probe.sqlite"
                    probe_journal = Path(f"{probe_db}-journal")
                    shutil.copyfile(database_path, probe_db)
                    shutil.copyfile(journal_path, probe_journal)
                    if _database_snapshot_token(database_path) != token_before:
                        continue
                    with closing(
                        open_sqlite(
                            probe_db,
                            mode="rw",
                            foreign_keys=False,
                            statement_abort_seconds=None,
                        )
                    ) as connection:
                        return reader(connection)

            if has_wal:
                with tempfile.TemporaryDirectory(prefix="chat-archive-schema-probe-") as tmpdir:
                    probe_db = Path(tmpdir) / "probe.sqlite"
                    probe_wal = Path(f"{probe_db}-wal")
                    allow_link = not has_shm
                    linked_db = _stage_probe_file(database_path, probe_db, allow_hardlink=allow_link)
                    linked_wal = _stage_probe_file(wal_path, probe_wal, allow_hardlink=allow_link)
                    if _database_snapshot_token(database_path) != token_before:
                        continue
                    with closing(
                        open_sqlite(
                            probe_db,
                            read_only=True,
                            foreign_keys=False,
                            statement_abort_seconds=None,
                        )
                    ) as connection:
                        result = reader(connection)
                    if (linked_db or linked_wal) and _database_snapshot_token(database_path) != token_before:
                        continue
                    return result

            with closing(
                open_sqlite(
                    database_path,
                    read_only=True,
                    immutable=True,
                    foreign_keys=False,
                    statement_abort_seconds=None,
                )
            ) as connection:
                result = reader(connection)
            if _database_snapshot_token(database_path) != token_before:
                continue
            return result
        except (OSError, sqlite3.DatabaseError):
            try:
                token_now = _database_snapshot_token(database_path)
            except OSError:
                continue
            if token_now != token_before:
                continue
            raise

    raise SchemaSnapshotInconsistentError()


def inspect_sqlite_readonly[T](
    database_path: Path,
    reader: Callable[[sqlite3.Connection], T],
    *,
    default: T,
) -> T:
    """Run ``reader`` on a consistent, sidecar-free read-only snapshot of ``database_path``."""
    return _read_consistent_sqlite_snapshot(database_path, reader, default=default)


def read_sqlite_schema_versions(database_path: Path) -> dict[str, int]:
    """Read all ``schema_meta`` component versions from a SQLite file without writing."""
    return _read_consistent_sqlite_snapshot(
        database_path,
        read_all_component_schema_versions,
        default={},
    )


def _check_schema_versions_within_limits(
    versions: Mapping[str, int],
    max_supported: Mapping[str, int],
) -> None:
    for component, found in versions.items():
        limit = max_supported.get(component)
        if limit is not None and found > limit:
            raise SchemaVersionTooNewError(
                component=component,
                found_version=found,
                max_supported_version=limit,
            )


def verify_sqlite_schema_versions(
    database_path: Path,
    max_supported: Mapping[str, int],
) -> dict[str, int]:
    """Read-only guard ensuring no recorded component exceeds ``max_supported``."""
    versions = read_sqlite_schema_versions(database_path)
    _check_schema_versions_within_limits(versions, max_supported)
    return versions


def verify_server_data_dir_schema_versions(
    data_dir: Path,
    *,
    filenames: Sequence[str] | None = None,
) -> dict[str, dict[str, int]]:
    """Verify every existing server SQLite database in ``data_dir`` before any store writes."""
    names = tuple(SERVER_SQLITE_MAX_SCHEMA_VERSIONS) if filenames is None else tuple(filenames)
    observed: dict[str, dict[str, int]] = {}
    for name in names:
        limits = SERVER_SQLITE_MAX_SCHEMA_VERSIONS.get(name)
        if limits is None:
            continue
        db_path = data_dir / name
        if not db_path.is_file():
            continue
        observed[name] = verify_sqlite_schema_versions(db_path, limits)
    return observed


def _validate_migrations(
    target_version: int,
    migrations: Sequence[tuple[int, Callable[[sqlite3.Connection], None]]],
) -> tuple[tuple[int, Callable[[sqlite3.Connection], None]], ...]:
    if isinstance(target_version, bool) or target_version < 1:
        raise ValueError("target_version must be a positive integer")
    ordered = tuple(migrations)
    previous = 0
    for step_version, _fn in ordered:
        if isinstance(step_version, bool) or step_version <= previous:
            raise ValueError("migration step versions must be strictly increasing positive integers")
        if step_version > target_version:
            raise ValueError("migration step version cannot exceed target_version")
        previous = step_version
    return ordered


def _run_in_immediate_tx(
    connection: sqlite3.Connection,
    action: Callable[[sqlite3.Connection], None],
) -> None:
    if connection.in_transaction:
        connection.rollback()
    connection.execute("BEGIN IMMEDIATE")
    try:
        action(connection)
        connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        raise


def _missing_required_tables(
    connection: sqlite3.Connection,
    required_tables: Sequence[str],
) -> bool:
    if not required_tables:
        return False
    existing = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    return any(table not in existing for table in required_tables)


def ensure_sqlite_schema_version(
    database_path: Path,
    *,
    component: str,
    target_version: int,
    connect: Callable[[], sqlite3.Connection],
    baseline_fn: Callable[[sqlite3.Connection], None],
    migrations: Sequence[tuple[int, Callable[[sqlite3.Connection], None]]] = (),
    required_tables: Sequence[str] = (),
    schema_intact: Callable[[sqlite3.Connection], bool] | None = None,
    peer_max_versions: Mapping[str, int] | None = None,
    now: Callable[[], int] | None = None,
) -> int:
    """Verify, adopt, or migrate one component's schema in ``database_path``.

    Returns the applied schema version (always equal to ``target_version`` on
    success). Raises :class:`SchemaVersionTooNewError` without modifying the
    file or creating WAL/SHM sidecars if the database already records a version
    higher than supported for ``component`` or any sibling known component in
    the same shared database.
    """
    if not component:
        raise ValueError("component must be non-empty")
    ordered_migrations = _validate_migrations(target_version, migrations)
    clock = now if now is not None else (lambda: int(time.time()))
    version_limits: dict[str, int] = dict(ALL_KNOWN_COMPONENT_MAX_VERSIONS)
    if peer_max_versions is not None:
        version_limits.update(peer_max_versions)
    version_limits[component] = target_version

    def _is_intact(conn: sqlite3.Connection) -> bool:
        if _missing_required_tables(conn, required_tables):
            return False
        return True if schema_intact is None else bool(schema_intact(conn))

    def _inspect_readonly(conn: sqlite3.Connection) -> tuple[dict[str, int], bool]:
        all_versions = read_all_component_schema_versions(conn)
        observed = all_versions.get(component)
        intact = _is_intact(conn) if observed == target_version else False
        return all_versions, intact

    all_versions, intact = _read_consistent_sqlite_snapshot(
        database_path,
        _inspect_readonly,
        default=({}, False),
    )
    if all_versions:
        _check_schema_versions_within_limits(all_versions, version_limits)
        if all_versions.get(component) == target_version and intact:
            return target_version

    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as connection:
        current: int | None = None
        adopted = False

        def _adopt_or_check(conn: sqlite3.Connection) -> None:
            nonlocal current, adopted
            all_versions = read_all_component_schema_versions(conn)
            _check_schema_versions_within_limits(all_versions, version_limits)
            current = all_versions.get(component)
            if current == target_version and _is_intact(conn):
                adopted = True
                return
            if current is None or current == target_version:
                conn.execute(_CREATE_SCHEMA_META_SQL)
                baseline_fn(conn)
                conn.execute(
                    _UPSERT_SCHEMA_META_SQL,
                    (component, target_version, int(clock())),
                )
                current = target_version
                adopted = True

        _run_in_immediate_tx(connection, _adopt_or_check)
        if adopted:
            return target_version

        if current is None:
            raise RuntimeError(f"schema version state missing for component {component}")
        for step_version, step_fn in ordered_migrations:
            if step_version <= current:
                continue

            def _apply_step(
                conn: sqlite3.Connection,
                *,
                _version: int = step_version,
                _fn: Callable[[sqlite3.Connection], None] = step_fn,
            ) -> None:
                nonlocal current
                all_versions = read_all_component_schema_versions(conn)
                _check_schema_versions_within_limits(all_versions, version_limits)
                latest = all_versions.get(component)
                if latest is not None and latest >= _version:
                    current = latest
                    return
                conn.execute(_CREATE_SCHEMA_META_SQL)
                _fn(conn)
                conn.execute(
                    _UPSERT_SCHEMA_META_SQL,
                    (component, _version, int(clock())),
                )
                current = _version

            _run_in_immediate_tx(connection, _apply_step)

        if current < target_version:
            raise ValueError(
                f"migrations for {component} stopped at version {current} "
                f"before target {target_version}"
            )
        return current


__all__ = [
    "AGENT_OAUTH_SCHEMA_VERSION",
    "AGENT_POLICY_LINKS_SCHEMA_VERSION",
    "AGENT_POLICY_SCHEMA_VERSION",
    "AGENT_SELECTIONS_SCHEMA_VERSION",
    "ALL_KNOWN_COMPONENT_MAX_VERSIONS",
    "BACKUP_CONFIG_SCHEMA_VERSION",
    "BLOB_STATE_SCHEMA_VERSION",
    "BROWSER_AUTH_SCHEMA_VERSION",
    "BROWSER_REAUTH_SCHEMA_VERSION",
    "DEVICE_AUTH_SCHEMA_VERSION",
    "METADATA_SCHEMA_VERSION",
    "OBJECT_STORAGE_CONFIG_SCHEMA_VERSION",
    "REMOTE_SEARCH_SCHEMA_VERSION",
    "SCHEMA_VERSION_TOO_NEW_CODE",
    "SEMANTIC_CONFIG_SCHEMA_VERSION",
    "SEMANTIC_SCHEMA_VERSION",
    "SERVER_SQLITE_MAX_SCHEMA_VERSIONS",
    "SHARES_SCHEMA_VERSION",
    "SchemaSnapshotInconsistentError",
    "SchemaVersionTooNewError",
    "ensure_sqlite_schema_version",
    "inspect_sqlite_readonly",
    "read_all_component_schema_versions",
    "read_component_schema_version",
    "read_sqlite_schema_versions",
    "verify_server_data_dir_schema_versions",
    "verify_sqlite_schema_versions",
]
