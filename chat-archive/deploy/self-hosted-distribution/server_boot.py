"""Read-only base supervisor for self-hosted server pure-code app layers (PSU-2.307).

This module lives in the immutable Docker image at ``/app/server_boot.py`` and uses
only the Python standard library. It verifies every candidate app layer in the
writable data volume BEFORE importing or spawning ``uvicorn``:
- Ed25519 signature of ``.layer-authorization.json`` against immutable ``/app/runtime.json`` keys
- Origin match against trusted channels in ``/app/runtime.json``
- ``.layer-archive.zip`` SHA-256 & size match
- Full recursive file SHA-256 verification against ``layer.json`` (rejecting unlisted files,
  symlinks, native binaries/``.so``/ELF headers, local/decryption modules, path traversals)
- Read-only SQLite ``schema_meta`` fail-closed check preventing booting an older layer over
  migrated databases
- Escape hatch ``CHAT_ARCHIVE_APP_LAYER_UPDATES=off`` forcing immutable built-in execution
- In-container graceful restart (``restart-request.json`` or exit code 75) and 3-strike
  pre-healthy crash-loop rollback (bounded by ``schema_meta`` compatibility)
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

RESTART_EXIT_CODE = 75
MAX_STARTUP_CRASHES = 3
DEFAULT_HEALTH_TIMEOUT_SECONDS = 20.0
DEFAULT_HEALTH_POLL_SECONDS = 0.25
DEFAULT_STOP_TIMEOUT_SECONDS = 25.0

_RUNTIME_SCHEMA = "chat-archive.server-runtime.v1"
_LAYER_SCHEMA = "chat-archive.server-layer.v1"
_SERVER_PLATFORM = "linux-amd64-server"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?\Z")
_MAX_LAYER_JSON_BYTES = 2 * 1024 * 1024
_MAX_LAYER_UNPACKED_BYTES = 256 * 1024 * 1024
_MAX_LAYER_FILES = 10_000
_FORBIDDEN_SUFFIXES = (
    ".so",
    ".dll",
    ".dylib",
    ".pyd",
    ".exe",
    ".o",
    ".a",
    ".pyc",
    ".pyo",
)
_FORBIDDEN_PREFIXES = (
    "chat_archive/local/",
    "chat_archive/adapters/chatlog_keeper/",
    "chat_archive/adapters/windows/",
    "chat_archive/adapters/macos/",
    "chat_archive/adapters/pyav/",
    "chat_archive/adapters/pysilk/",
    "chat_archive_boot/",
)
_FORBIDDEN_EXACT = frozenset({"chat_archive/media.py"})
_BINARY_MAGICS = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)
_SERVER_SQLITE_FILES = (
    "metadata.sqlite",
    "blob-state.sqlite",
    "auth.sqlite",
    "object-storage.sqlite",
    "backup.sqlite",
    "shares.sqlite",
    "agent-access.sqlite",
    "search.sqlite",
    "semantic-config.sqlite",
    "semantic.sqlite",
)

# Pure-stdlib RFC 8032 Ed25519 verifier (zero third-party dependency at boot).
_ED_P = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, -1, _ED_P)) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)
_ED_BY = (4 * pow(5, -1, _ED_P)) % _ED_P


def _ed_recover_x(y: int, sign: int) -> int | None:
    if y >= _ED_P:
        return None
    y2 = (y * y) % _ED_P
    u = (y2 - 1) % _ED_P
    v = (_ED_D * y2 + 1) % _ED_P
    x2 = (u * pow(v, -1, _ED_P)) % _ED_P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_ED_P + 3) // 8, _ED_P)
    if (x * x - x2) % _ED_P != 0:
        x = (x * _ED_I) % _ED_P
        if (x * x - x2) % _ED_P != 0:
            return None
    if (x & 1) != sign:
        x = _ED_P - x
    return x


_ED_BX = _ed_recover_x(_ED_BY, 0)
if _ED_BX is None:
    raise RuntimeError("invalid Ed25519 base point")
_ED_B = (_ED_BX, _ED_BY, 1, (_ED_BX * _ED_BY) % _ED_P)


def _ed_point_add(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _ED_P
    b = ((y1 + x1) * (y2 + x2)) % _ED_P
    c = (2 * _ED_D * t1 * t2) % _ED_P
    d = (2 * z1 * z2) % _ED_P
    e = (b - a) % _ED_P
    f = (d - c) % _ED_P
    g = (d + c) % _ED_P
    h = (b + a) % _ED_P
    return (e * f) % _ED_P, (g * h) % _ED_P, (f * g) % _ED_P, (e * h) % _ED_P


def _ed_point_mul(scalar: int, point: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    acc = (0, 1, 1, 0)
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            acc = _ed_point_add(acc, addend)
        addend = _ed_point_add(addend, addend)
        k >>= 1
    return acc


def _ed_point_equal(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> bool:
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return (x1 * z2 - x2 * z1) % _ED_P == 0 and (y1 * z2 - y2 * z1) % _ED_P == 0


def _ed_decode_point(raw: bytes) -> tuple[int, int, int, int] | None:
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little")
    sign = (y >> 255) & 1
    y &= (1 << 255) - 1
    x = _ed_recover_x(y, sign)
    if x is None:
        return None
    return x, y, 1, (x * y) % _ED_P


def verify_ed25519_stdlib(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a_point = _ed_decode_point(public_key)
    r_point = _ed_decode_point(signature[:32])
    if a_point is None or r_point is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _ED_L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _ED_L
    lhs = _ed_point_mul(s, _ED_B)
    rhs = _ed_point_add(r_point, _ed_point_mul(h, a_point))
    return _ed_point_equal(lhs, rhs)


def _canonical_bytes(document: Mapping[str, Any]) -> bytes:
    return json.dumps(
        {k: v for k, v in document.items() if k != "signature"},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")


def _https_origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    port = parts.port
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError("invalid_origin")
    return parts.scheme, parts.hostname.lower(), port or 443


def _decode_keys(raw_keys: Sequence[object]) -> list[bytes]:
    keys: list[bytes] = []
    for item in raw_keys:
        if not isinstance(item, str):
            raise ValueError("invalid_key")
        try:
            decoded = base64.b64decode(item.encode("ascii"), validate=True)
        except (UnicodeError, binascii.Error):
            raise ValueError("invalid_key") from None
        if len(decoded) != 32:
            raise ValueError("invalid_key")
        keys.append(decoded)
    if not keys:
        raise ValueError("empty_keys")
    return keys


def _verify_signature(document: Mapping[str, Any], public_keys: Sequence[bytes]) -> bool:
    sig_raw = document.get("signature")
    if not isinstance(sig_raw, str):
        return False
    try:
        signature = base64.b64decode(sig_raw.encode("ascii"), validate=True)
    except (UnicodeError, binascii.Error):
        return False
    if len(signature) != 64:
        return False
    payload = _canonical_bytes(document)
    return any(verify_ed25519_stdlib(key, payload, signature) for key in public_keys)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dict(payload), ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        delete=False,
    ) as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
        tmp = Path(handle.name)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def read_sqlite_schema_versions_readonly(db_path: Path) -> dict[str, int]:
    """Read ``schema_meta`` from ``db_path`` without modifying any file or creating sidecars."""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return {}
    wal_path = Path(f"{db_path}-wal")
    journal_path = Path(f"{db_path}-journal")
    has_wal = wal_path.is_file() and wal_path.stat().st_size > 0
    has_journal = journal_path.is_file() and journal_path.stat().st_size > 0

    def _query(conn: sqlite3.Connection) -> dict[str, int]:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
        ).fetchone()
        if has_table is None:
            return {}
        rows = conn.execute("SELECT component, version FROM schema_meta").fetchall()
        result: dict[str, int] = {}
        for comp, ver in rows:
            if isinstance(ver, bool) or not isinstance(ver, int) or ver < 0:
                raise ValueError("invalid_schema_meta")
            result[str(comp)] = ver
        return result

    if has_wal or has_journal:
        with tempfile.TemporaryDirectory(prefix="server-boot-schema-") as tmpdir:
            probe_db = Path(tmpdir) / "probe.sqlite"
            shutil.copyfile(db_path, probe_db)
            if has_wal:
                shutil.copyfile(wal_path, Path(f"{probe_db}-wal"))
            if has_journal:
                shutil.copyfile(journal_path, Path(f"{probe_db}-journal"))
            uri = f"{probe_db.as_uri()}?mode={'rw' if has_journal else 'ro'}"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                return _query(conn)

    uri = f"{db_path.as_uri()}?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return _query(conn)


def schema_compatible_with_data_dir(
    data_dir: Path,
    schema_max_versions: Mapping[str, int] | None,
) -> tuple[bool, str | None]:
    """Return ``(True, None)`` if every existing SQLite DB in ``data_dir`` fits ``schema_max_versions``."""
    if not schema_max_versions:
        return True, None
    for filename in _SERVER_SQLITE_FILES:
        db_path = data_dir / filename
        if not db_path.is_file():
            continue
        try:
            observed = read_sqlite_schema_versions_readonly(db_path)
        except Exception:
            return False, f"schema_probe_failed:{filename}"
        for component, found in observed.items():
            limit = schema_max_versions.get(component)
            if limit is not None and found > limit:
                return False, f"schema_version_too_new:{component}:{found}>{limit}"
    return True, None


def load_runtime_metadata(base_root: Path) -> dict[str, Any]:
    runtime_path = base_root / "runtime.json"
    if not runtime_path.is_file() or runtime_path.is_symlink():
        raise ValueError("runtime_json_missing")
    raw: object = json.loads(runtime_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("runtime_json_invalid")
    doc = cast(dict[str, Any], raw)
    if (
        doc.get("schema") != _RUNTIME_SCHEMA
        or doc.get("platform") != _SERVER_PLATFORM
        or not isinstance(doc.get("runtime_id"), str)
        or _SHA256_RE.fullmatch(doc["runtime_id"]) is None
        or type(doc.get("boot_protocol")) is not int
        or doc["boot_protocol"] < 1
    ):
        raise ValueError("runtime_json_invalid")
    trust = doc.get("trust")
    if not isinstance(trust, dict):
        raise ValueError("runtime_trust_invalid")
    trust_dict = cast(dict[str, Any], trust)
    channels = trust_dict.get("channels")
    keys = trust_dict.get("public_keys")
    if not isinstance(channels, dict) or not isinstance(keys, list) or not keys:
        raise ValueError("runtime_trust_invalid")
    _decode_keys(cast(list[object], keys))
    return doc


def _validate_rel_path(rel: str) -> None:
    if (
        not rel
        or "\\" in rel
        or rel.startswith("/")
        or rel.endswith("/")
        or "\x00" in rel
        or ":" in rel
    ):
        raise ValueError("path_invalid")
    parts = rel.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("path_traversal")
    if rel != "layer.json" and not (rel.startswith("chat_archive/") or rel.startswith("web/")):
        raise ValueError("path_unapproved")
    lowered = rel.lower()
    if any(lowered.endswith(ext) for ext in _FORBIDDEN_SUFFIXES) or ".so." in lowered:
        raise ValueError("native_binary_forbidden")
    if rel in _FORBIDDEN_EXACT or any(rel.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES):
        raise ValueError("local_module_forbidden")


def verify_candidate_layer(
    layer_dir: Path,
    *,
    expected_version: str,
    runtime_meta: Mapping[str, Any],
    data_dir: Path,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Re-verify every cryptographic, binary, extra-file, and SQLite schema invariant on a layer."""
    if _VERSION_RE.fullmatch(expected_version) is None:
        return False, "layer_version_invalid", None
    if not layer_dir.is_dir() or layer_dir.is_symlink():
        return False, "layer_missing", None
    auth_path = layer_dir / ".layer-authorization.json"
    archive_path = layer_dir / ".layer-archive.zip"
    layer_json_path = layer_dir / "layer.json"
    for required in (auth_path, archive_path, layer_json_path):
        if not required.is_file() or required.is_symlink():
            return False, "layer_metadata_missing", None
    try:
        with auth_path.open("rb") as auth_handle:
            auth_bytes = auth_handle.read(_MAX_LAYER_JSON_BYTES + 1)
        if len(auth_bytes) > _MAX_LAYER_JSON_BYTES:
            return False, "layer_json_invalid", None
        auth_raw: object = json.loads(auth_bytes.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False, "layer_json_unreadable", None
    if not isinstance(auth_raw, dict):
        return False, "layer_json_invalid", None
    auth_doc = cast(dict[str, Any], auth_raw)

    trust = cast(dict[str, Any], runtime_meta["trust"])
    try:
        public_keys = _decode_keys(cast(list[object], trust["public_keys"]))
        allowed_origins = {
            _https_origin(str(url))
            for url in cast(dict[str, Any], trust["channels"]).values()
        }
    except ValueError:
        return False, "runtime_trust_invalid", None

    if not _verify_signature(auth_doc, public_keys):
        return False, "signature_invalid", None

    raw_layer_meta = auth_doc.get("layer")
    if not isinstance(raw_layer_meta, dict):
        return False, "layer_meta_invalid", None
    layer_meta = cast(dict[str, Any], raw_layer_meta)
    try:
        if _https_origin(str(layer_meta.get("url", ""))) not in allowed_origins:
            return False, "origin_invalid", None
    except ValueError:
        return False, "origin_invalid", None

    with archive_path.open("rb") as handle:
        archive_size = os.fstat(handle.fileno()).st_size
        if auth_doc.get("version") != expected_version or archive_size != layer_meta.get("size"):
            return False, "archive_digest_mismatch", None
        archive_sha = hashlib.file_digest(handle, "sha256").hexdigest()
        if archive_sha != layer_meta.get("sha256"):
            return False, "archive_digest_mismatch", None
        # Bind on-disk layer.json strictly to layer.json inside the verified signed ZIP.
        handle.seek(0)
        try:
            with zipfile.ZipFile(handle, "r") as archive:
                entry = archive.getinfo("layer.json")
                if entry.file_size > _MAX_LAYER_JSON_BYTES:
                    return False, "layer_json_invalid", None
                with archive.open(entry) as source:
                    expected_layer_bytes = source.read(_MAX_LAYER_JSON_BYTES + 1)
        except (KeyError, zipfile.BadZipFile, OSError, RuntimeError):
            return False, "layer_json_invalid", None
    if len(expected_layer_bytes) > _MAX_LAYER_JSON_BYTES:
        return False, "layer_json_invalid", None
    try:
        with layer_json_path.open("rb") as current:
            actual_layer_bytes = current.read(_MAX_LAYER_JSON_BYTES + 1)
    except OSError:
        return False, "layer_json_unreadable", None
    if actual_layer_bytes != expected_layer_bytes:
        return False, "layer_manifest_tampered", None
    try:
        layer_raw: object = json.loads(expected_layer_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return False, "layer_json_invalid", None
    if not isinstance(layer_raw, dict):
        return False, "layer_json_invalid", None
    layer_doc = cast(dict[str, Any], layer_raw)

    expected_runtime_id = str(runtime_meta["runtime_id"])
    local_boot_protocol = int(runtime_meta["boot_protocol"])
    if (
        layer_doc.get("schema") != _LAYER_SCHEMA
        or layer_doc.get("version") != expected_version
        or layer_doc.get("platform") != _SERVER_PLATFORM
        or layer_doc.get("runtime_id") != expected_runtime_id
        or type(layer_doc.get("min_boot_protocol")) is not int
        or int(layer_doc["min_boot_protocol"]) > local_boot_protocol
        or layer_doc.get("schema_max_versions") != layer_meta.get("schema_max_versions")
    ):
        return False, "layer_identity_mismatch", None

    declared_raw = layer_doc.get("files")
    if not isinstance(declared_raw, dict):
        return False, "layer_files_invalid", None
    declared = cast(dict[str, str], declared_raw)
    if len(declared) > _MAX_LAYER_FILES:
        return False, "layer_files_invalid", None
    meta_file_count = layer_meta.get("file_count")
    if type(meta_file_count) is int and len(declared) != meta_file_count:
        return False, "layer_files_invalid", None
    meta_unpacked = layer_meta.get("unpacked_size")
    max_unpacked = (
        min(meta_unpacked, _MAX_LAYER_UNPACKED_BYTES)
        if type(meta_unpacked) is int and meta_unpacked > 0
        else _MAX_LAYER_UNPACKED_BYTES
    )

    observed: dict[str, str] = {}
    total_unpacked = len(expected_layer_bytes)
    reserved = {".layer-authorization.json", ".layer-archive.zip", "layer.json"}
    try:
        for entry in sorted(layer_dir.rglob("*")):
            if entry.is_symlink():
                return False, "symlink_forbidden", None
            if entry.is_dir():
                continue
            rel = entry.relative_to(layer_dir).as_posix()
            if rel in reserved:
                continue
            _validate_rel_path(rel)
            st = entry.stat()
            if not stat.S_ISREG(st.st_mode):
                return False, "layer_files_tampered", None
            remaining = max_unpacked - total_unpacked
            if st.st_size > remaining:
                return False, "layer_files_tampered", None
            with entry.open("rb") as entry_handle:
                data = entry_handle.read(remaining + 1)
            total_unpacked += len(data)
            if total_unpacked > max_unpacked:
                return False, "layer_files_tampered", None
            if any(data.startswith(magic) for magic in _BINARY_MAGICS):
                return False, "native_binary_forbidden", None
            observed[rel] = hashlib.sha256(data).hexdigest()
    except ValueError as exc:
        return False, str(exc), None
    except OSError:
        return False, "layer_read_failed", None

    if observed != declared:
        return False, "layer_files_tampered", None

    schema_limits_raw = layer_doc.get("schema_max_versions")
    schema_limits = (
        {
            str(k): int(v)
            for k, v in cast(dict[object, object], schema_limits_raw).items()
            if type(v) is int
        }
        if isinstance(schema_limits_raw, dict)
        else None
    )
    ok_schema, schema_reason = schema_compatible_with_data_dir(data_dir, schema_limits)
    if not ok_schema:
        return False, schema_reason, None

    return True, None, layer_doc


def _default_health_probe(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            if resp.status != 200:
                return False
            body: object = json.loads(resp.read(65536).decode("utf-8"))
            return isinstance(body, dict) and cast(dict[str, object], body).get("status") == "ok"
    except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError):
        return False


def _default_spawn(cmd: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(cmd, env=env)


class ServerBootSupervisor:
    """Supervises single-worker uvicorn with verified pure-code app layers and safe rollback."""

    def __init__(
        self,
        *,
        base_root: Path,
        data_dir: Path,
        environ: Mapping[str, str] | None = None,
        spawn_fn: Callable[[list[str], dict[str, str]], Any] = _default_spawn,
        health_probe_fn: Callable[[str], bool] = _default_health_probe,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        health_timeout_seconds: float = DEFAULT_HEALTH_TIMEOUT_SECONDS,
        health_poll_seconds: float = DEFAULT_HEALTH_POLL_SECONDS,
        max_startup_crashes: int = MAX_STARTUP_CRASHES,
        uvicorn_command: Sequence[str] | None = None,
        health_url: str | None = None,
    ) -> None:
        self._base_root = base_root
        self._data_dir = data_dir
        self._updates_dir = data_dir / "updates"
        self._layers_dir = self._updates_dir / "layers"
        self._state_path = self._updates_dir / "server-update-state.json"
        self._restart_request_path = self._updates_dir / "restart-request.json"
        self._environ = dict(os.environ if environ is None else environ)
        self._spawn = spawn_fn
        self._health_probe = health_probe_fn
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self._health_timeout = health_timeout_seconds
        self._health_poll = health_poll_seconds
        self._max_crashes = max_startup_crashes
        raw_port = self._environ.get("CHAT_ARCHIVE_PORT", "8080").strip()
        port = raw_port if raw_port.isdigit() and 1 <= int(raw_port) <= 65535 else "8080"
        self._uvicorn_command = list(
            uvicorn_command
            if uvicorn_command is not None
            else [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "chat_archive.server.runtime:create_runtime_app",
                "--host",
                "0.0.0.0",  # noqa: S104 - container internal bind behind reverse proxy
                "--port",
                port,
                "--workers",
                "1",
                "--no-proxy-headers",
            ]
        )
        detected_port = port
        for idx, arg in enumerate(self._uvicorn_command[:-1]):
            if arg == "--port" and self._uvicorn_command[idx + 1].isdigit():
                detected_port = self._uvicorn_command[idx + 1]
                break
        self._health_url = health_url or f"http://127.0.0.1:{detected_port}/api/v1/health"
        self._shutdown_requested = False
        self._active_process: Any = None
        self._runtime_meta: dict[str, Any] | None = None
        try:
            self._runtime_meta = load_runtime_metadata(base_root)
        except (OSError, ValueError, json.JSONDecodeError):
            self._runtime_meta = None

    def is_immutable_locked(self) -> bool:
        raw = self._environ.get("CHAT_ARCHIVE_APP_LAYER_UPDATES", "on").strip().lower()
        return raw in {"off", "false", "0", "disabled"}

    def _load_state(self) -> dict[str, Any]:
        if not self._state_path.is_file() or self._state_path.is_symlink():
            return {}
        try:
            raw: object = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {}
        return cast(dict[str, Any], raw) if isinstance(raw, dict) else {}

    def _update_state(self, mutator: Callable[[dict[str, Any]], None]) -> None:
        state = self._load_state()
        mutator(state)
        try:
            _atomic_write_json(self._state_path, state)
        except OSError:
            pass

    def _builtin_schema_limits(self) -> dict[str, int] | None:
        if self._runtime_meta is None:
            return None
        raw = self._runtime_meta.get("builtin_schema_max_versions")
        if not isinstance(raw, dict):
            return None
        return {
            str(k): int(v)
            for k, v in cast(dict[object, object], raw).items()
            if type(v) is int
        }

    def select_target(self) -> tuple[str | None, Path | None, str | None]:
        """Select ``(version, layer_dir_or_None_for_builtin, failure_reason)``."""
        if self.is_immutable_locked() or self._runtime_meta is None:
            ok_schema, reason = schema_compatible_with_data_dir(
                self._data_dir, self._builtin_schema_limits()
            )
            if not ok_schema:
                return None, None, reason
            builtin_ver = (
                str(self._runtime_meta.get("builtin_version", ""))
                if self._runtime_meta is not None
                else None
            )
            return builtin_ver or None, None, None

        state = self._load_state()
        # Explicit rollback or selection of read-only built-in layer must not fall through
        # to a previously healthy writable layer.
        if state.get("active_layer") == "builtin":
            ok_builtin, builtin_reason = schema_compatible_with_data_dir(
                self._data_dir, self._builtin_schema_limits()
            )
            if not ok_builtin:
                return None, None, builtin_reason
            return str(self._runtime_meta.get("builtin_version", "")) or None, None, None

        failed_raw = state.get("failed_versions")
        failed: set[str] = (
            {str(item) for item in cast(list[object], failed_raw)}
            if isinstance(failed_raw, list)
            else set()
        )
        candidates: list[str] = []
        for field in ("active_layer", "last_healthy", "previous_layer"):
            val = state.get(field)
            if (
                isinstance(val, str)
                and val
                and val != "builtin"
                and _VERSION_RE.fullmatch(val) is not None
                and val not in failed
                and val not in candidates
            ):
                candidates.append(val)

        for version in candidates:
            layer_dir = self._layers_dir / version
            ok, reason, _doc = verify_candidate_layer(
                layer_dir,
                expected_version=version,
                runtime_meta=self._runtime_meta,
                data_dir=self._data_dir,
            )
            if ok:
                return version, layer_dir, None
            sys.stderr.write(
                f"server_boot: rejected layer {version} ({reason}); checking fallback\n"
            )
            sys.stderr.flush()

        # Fallback to read-only built-in image layer — fail closed if SQLite schema is newer!
        ok_builtin, builtin_reason = schema_compatible_with_data_dir(
            self._data_dir, self._builtin_schema_limits()
        )
        if not ok_builtin:
            return None, None, builtin_reason
        return str(self._runtime_meta.get("builtin_version", "")) or None, None, None

    def build_child_env(self, version: str | None, layer_dir: Path | None) -> dict[str, str]:
        env = dict(self._environ)
        env["CHAT_ARCHIVE_SERVER_BASE_ROOT"] = str(self._base_root)
        # Never load or store bytecode on the persistent writable data volume:
        # CPython executes matching timestamp-based .pyc files even when
        # PYTHONDONTWRITEBYTECODE=1, which would bypass Ed25519 verification
        # and read-only container guarantees (PSU-2.331 R-02).
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("PYTHONPYCACHEPREFIX", None)
        if self.is_immutable_locked():
            env["CHAT_ARCHIVE_SERVER_BOOT_MODE"] = "immutable_locked"
        elif self._runtime_meta is not None:
            env["CHAT_ARCHIVE_SERVER_BOOT_MODE"] = "app_layer"
        else:
            env["CHAT_ARCHIVE_SERVER_BOOT_MODE"] = "legacy_container"

        if layer_dir is not None:
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                f"{layer_dir}{os.pathsep}{existing_pp}" if existing_pp else str(layer_dir)
            )
            env["CHAT_ARCHIVE_FRONTEND_DIST"] = str(layer_dir / "web")
            if version:
                env["CHAT_ARCHIVE_SERVER_LAYER_VERSION"] = version
        else:
            builtin_web = (
                str(self._runtime_meta.get("builtin_frontend_dist", "/app/frontend-dist"))
                if self._runtime_meta is not None
                else env.get("CHAT_ARCHIVE_FRONTEND_DIST", "/app/frontend-dist")
            )
            env["CHAT_ARCHIVE_FRONTEND_DIST"] = builtin_web
            if version:
                env["CHAT_ARCHIVE_SERVER_LAYER_VERSION"] = version
            else:
                env.pop("CHAT_ARCHIVE_SERVER_LAYER_VERSION", None)
        return env

    def _consume_restart_request(self) -> bool:
        if self._restart_request_path.is_file() and not self._restart_request_path.is_symlink():
            try:
                self._restart_request_path.unlink()
            except OSError:
                pass
            return True
        return False

    def request_shutdown(self, _signum: int | None = None, _frame: object = None) -> None:
        self._shutdown_requested = True
        proc = self._active_process
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def run_forever(self, *, max_cycles: int | None = None) -> int:
        crashes_by_target: dict[str, int] = {}
        cycles = 0
        while not self._shutdown_requested:
            if max_cycles is not None and cycles >= max_cycles:
                return 0
            cycles += 1
            version, layer_dir, select_error = self.select_target()
            if select_error is not None:
                sys.stderr.write(
                    "server_boot: FAIL-CLOSED — cannot boot older server code against newer SQLite "
                    f"database ({select_error}). Restore from "
                    f"{self._updates_dir / 'pre-upgrade-snapshots'} or upgrade the container image.\n"
                )
                sys.stderr.flush()
                return 2

            target_key = version if layer_dir is not None and version is not None else "builtin"
            env = self.build_child_env(version, layer_dir)
            proc = self._spawn(list(self._uvicorn_command), env)
            self._active_process = proc

            became_healthy = False
            deadline = self._monotonic() + self._health_timeout
            while proc.poll() is None and not self._shutdown_requested:
                if not became_healthy:
                    if self._health_probe(self._health_url):
                        became_healthy = True
                        crashes_by_target[target_key] = 0
                        if layer_dir is not None and version is not None:
                            def _mark_healthy(state: dict[str, Any], ver: str = version) -> None:
                                state["last_healthy"] = ver
                                state["active_layer"] = ver
                                if state.get("staged_version") == ver:
                                    state["staged_version"] = None
                            self._update_state(_mark_healthy)
                        elif self._state_path.is_file():
                            def _mark_builtin_healthy(
                                state: dict[str, Any], ver: str | None = version
                            ) -> None:
                                state["last_healthy"] = "builtin"
                                if state.get("active_layer") == "builtin":
                                    state["active_layer"] = None
                                if ver is not None and state.get("staged_version") == ver:
                                    state["staged_version"] = None
                            self._update_state(_mark_builtin_healthy)
                    elif self._monotonic() >= deadline:
                        try:
                            proc.terminate()
                            proc.wait(timeout=5.0)
                        except Exception:
                            try:
                                proc.kill()
                            except OSError:
                                sys.stderr.write("server_boot: child kill ignored\n")
                        break
                self._sleep(self._health_poll)

            if self._shutdown_requested and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=DEFAULT_STOP_TIMEOUT_SECONDS)
                except Exception:
                    try:
                        proc.kill()
                    except OSError:
                        sys.stderr.write("server_boot: shutdown kill ignored\n")

            exit_code = proc.wait()
            self._active_process = None

            if self._shutdown_requested:
                return exit_code

            if self._consume_restart_request() or exit_code == RESTART_EXIT_CODE:
                continue

            if not became_healthy:
                crashes_by_target[target_key] = crashes_by_target.get(target_key, 0) + 1
                if crashes_by_target[target_key] >= self._max_crashes:
                    if layer_dir is not None and version is not None:
                        def _mark_failed(state: dict[str, Any], ver: str = version) -> None:
                            failed_list_raw = state.setdefault("failed_versions", [])
                            if isinstance(failed_list_raw, list):
                                failed_list = cast(list[object], failed_list_raw)
                                if ver not in failed_list:
                                    failed_list.append(ver)
                            if state.get("active_layer") == ver:
                                fallback = state.get("previous_layer") or state.get("last_healthy")
                                state["active_layer"] = (
                                    fallback
                                    if fallback and fallback not in {ver, "builtin"}
                                    else None
                                )
                            if state.get("last_healthy") == ver:
                                state["last_healthy"] = None
                            state["staged_version"] = None
                            state["last_error_code"] = "UPDATE_INSTALL_FAILED"
                        self._update_state(_mark_failed)
                        sys.stderr.write(
                            f"server_boot: layer {version} crashed {self._max_crashes} times before healthy; "
                            "rolling back to last healthy compatible layer.\n"
                        )
                        sys.stderr.flush()
                        continue
                    # Built-in itself crashed max_crashes times before healthy -> exit non-zero for Docker.
                    return exit_code or 1
                continue

            # Exited unexpectedly after being healthy: let Docker handle restart policy if non-zero.
            if exit_code != 0:
                return exit_code
            return 0
        return 0


def main() -> int:
    base_root = Path(os.environ.get("CHAT_ARCHIVE_SERVER_BASE_ROOT", "/app"))
    data_dir = Path(os.environ.get("CHAT_ARCHIVE_DATA_DIR", "/var/lib/chat-archive"))
    supervisor = ServerBootSupervisor(base_root=base_root, data_dir=data_dir)
    signal.signal(signal.SIGTERM, supervisor.request_shutdown)
    signal.signal(signal.SIGINT, supervisor.request_shutdown)
    return supervisor.run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
