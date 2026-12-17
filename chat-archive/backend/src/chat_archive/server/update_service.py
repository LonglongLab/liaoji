"""Self-hosted server update lifecycle, Ed25519 layer verification, and pre-upgrade snapshots (PSU-2.307).

Security & architecture invariants:
- Zero imports from ``chat_archive.local`` or desktop boot packages (server import boundary).
- Zero dynamic imports (``importlib``, ``__import__``, ``eval``, ``exec``).
- Background checker only fetches signed manifests (never auto-applies updates) and waits an
  initial startup delay so cold boots make zero outbound network connections.
- App-layer updates are strictly pure Python + static web assets: native binaries (``.so``,
  ``.dll``, ``.dylib``, ``.pyd``, ELF headers), symlinks, path traversals, local modules, and
  unlisted files are rejected before atomic activation.
- Host updater IPC writes only a minimal schema (``schema``, ``request_id``, ``channel``,
  ``requested_at``) with zero URLs, image references, or shell arguments.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import stat
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from chat_archive.adapters.sqlite.schema_version import (
    ALL_KNOWN_COMPONENT_MAX_VERSIONS,
    SERVER_SQLITE_MAX_SCHEMA_VERSIONS,
    read_sqlite_schema_versions,
)
from chat_archive.atomic_io import atomic_write_text
from chat_archive.domain.errors import ArchiveError, ErrorCode
from chat_archive.server.backup_snapshot import SNAPSHOT_DATABASES, DiskUsage
from chat_archive.server_updates import (
    DEFAULT_SERVER_UPDATE_CHANNELS,
    DEFAULT_SERVER_UPDATE_PUBLIC_KEYS,
    DEFAULT_UPGRADE_COMMAND,
    MAX_MANIFEST_LIFETIME_SECONDS,
    MAX_SERVER_LAYER_FILES,
    MAX_SERVER_LAYER_PACKAGE_BYTES,
    MAX_SERVER_LAYER_UNPACKED_BYTES,
    MAX_SERVER_MANIFEST_BYTES,
    SERVER_BOOT_PROTOCOL,
    SERVER_PLATFORM,
    SERVER_UPDATE_SCHEMA,
    ServerManifestError,
    VerifiedChannelLedgerEntry,
    canonical_manifest_bytes,
    decode_public_keys,
    parse_semver_key,
    require_https_origin,
    verify_manifest_signature,
    verify_server_update_manifest_bytes,
)
from chat_archive.tls_context import client_context
from chat_archive.version import SERVER_VERSION

RESTART_EXIT_CODE = 75
AUTO_CHECK_INTERVAL_SECONDS = 30 * 60
DAILY_CHECK_INTERVAL_SECONDS = AUTO_CHECK_INTERVAL_SECONDS
RECOVERY_COOLDOWN_SECONDS = 5 * 60
POSTPONE_MS = 24 * 60 * 60 * 1000
DEFAULT_INITIAL_CHECK_DELAY_SECONDS = 60.0
_BACKOFF_SECONDS = (60, 300, 900, 1_800)
_MAX_WAIT_SLICE_SECONDS = 60.0
MAX_PRE_UPGRADE_SNAPSHOTS = 3
DEFAULT_SNAPSHOT_HEADROOM_BYTES = 128 * 1024 * 1024
_DOWNLOAD_CHUNK_BYTES = 64 * 1024
_MAX_IPC_JSON_BYTES = 32 * 1024
_MAX_LAYER_JSON_BYTES = 2 * 1024 * 1024

_LAYER_SCHEMA = "chat-archive.server-layer.v1"
_RUNTIME_SCHEMA = "chat-archive.server-runtime.v1"
_HOST_CAPABILITIES_SCHEMA = "chat-archive.host-updater-capabilities.v1"
_HOST_REQUEST_SCHEMA = "chat-archive.host-updater-request.v1"
_HOST_STATUS_STATES = frozenset(
    {
        "unavailable",
        "idle",
        "requested",
        "checking",
        "pulling",
        "restarting",
        "verifying",
        "succeeded",
        "failed",
    }
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_SAFE_CODE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}\Z")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?\Z")
_FORBIDDEN_LAYER_SUFFIXES = (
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
_FORBIDDEN_LAYER_PREFIXES = (
    "chat_archive/local/",
    "chat_archive/adapters/chatlog_keeper/",
    "chat_archive/adapters/windows/",
    "chat_archive/adapters/macos/",
    "chat_archive/adapters/pyav/",
    "chat_archive/adapters/pysilk/",
)
_FORBIDDEN_LAYER_EXACT = frozenset({"chat_archive/media.py"})
_BINARY_MAGICS = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)

RuntimeMode = Literal["app_layer", "immutable_locked", "legacy_container"]
UpdateChannel = Literal["stable", "preview"]
UpdateKind = Literal["quick", "full_host", "full_cli", "immutable_manual"]
UpdatePhase = Literal[
    "idle",
    "checking",
    "downloading",
    "snapshotting",
    "draining",
    "restarting",
    "host_upgrading",
]
ApplyMode = Literal["auto", "quick", "host_full"]
CheckTrigger = Literal["manual", "startup", "focus", "visible", "online"]
_AUTO_CHECK_TRIGGERS = frozenset({"startup", "focus", "visible", "online"})


class _CheckTicket:
    def __init__(self, generation: int) -> None:
        self.generation = generation
        self.done = False
        self.status: dict[str, object] | None = None
        self.error: ArchiveError | None = None

FetchBytesFn = Callable[[str, int], bytes]
StreamDownloadFn = Callable[[str, Path, int, Callable[[int, int | None], None]], str]


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise OSError("redirect_rejected")


def _default_fetch_bytes(url: str, max_bytes: int) -> bytes:
    require_https_origin(url)
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=client_context()),
        _RejectRedirects(),
    )
    request = urllib.request.Request(  # noqa: S310
        url,
        headers={"User-Agent": f"Liaoji-Server/{SERVER_VERSION}", "Accept": "application/json"},
    )
    with opener.open(request, timeout=20) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ServerManifestError("manifest_size")
    return data


def _default_stream_download(
    url: str,
    destination: Path,
    max_bytes: int,
    on_progress: Callable[[int, int | None], None],
) -> str:
    require_https_origin(url)
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=client_context()),
        _RejectRedirects(),
    )
    request = urllib.request.Request(  # noqa: S310
        url,
        headers={"User-Agent": f"Liaoji-Server/{SERVER_VERSION}"},
    )
    digest = hashlib.sha256()
    downloaded = 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    with opener.open(request, timeout=60) as response:
        raw_length = response.headers.get("Content-Length")
        total: int | None = None
        if raw_length is not None and raw_length.strip().isdigit():
            parsed = int(raw_length.strip(), 10)
            if parsed > max_bytes:
                raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
            if parsed > 0:
                total = parsed
        on_progress(0, total)
        with destination.open("wb") as handle:
            while chunk := response.read(_DOWNLOAD_CHUNK_BYTES):
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                handle.write(chunk)
                digest.update(chunk)
                on_progress(downloaded, total)
    return digest.hexdigest()


@dataclass(frozen=True)
class ServerRuntimeInfo:
    runtime_mode: RuntimeMode
    immutable_locked: bool
    runtime_id: str | None
    boot_protocol: int
    builtin_version: str
    builtin_schema_max_versions: dict[str, int]
    channels: dict[str, str]
    public_keys: tuple[bytes, ...]


def _load_runtime_info(
    *,
    base_root: Path | None,
    policy_raw: str | None,
    boot_mode_raw: str | None,
    channels_override: Mapping[str, str] | None,
    public_keys_override: Sequence[str] | None,
    builtin_version_override: str | None,
) -> ServerRuntimeInfo:
    policy_norm = (policy_raw or "on").strip().lower()
    immutable_locked = policy_norm in {"off", "false", "0", "disabled"} or (
        (boot_mode_raw or "").strip().lower() == "immutable_locked"
    )
    channels = dict(DEFAULT_SERVER_UPDATE_CHANNELS)
    raw_keys: list[str] = list(DEFAULT_SERVER_UPDATE_PUBLIC_KEYS)
    runtime_id: str | None = None
    boot_protocol = SERVER_BOOT_PROTOCOL
    builtin_version = builtin_version_override or SERVER_VERSION
    builtin_schema_max: dict[str, int] = dict(ALL_KNOWN_COMPONENT_MAX_VERSIONS)
    runtime_mode: RuntimeMode = "legacy_container"

    if base_root is not None:
        runtime_path = base_root / "runtime.json"
        if runtime_path.is_file() and not runtime_path.is_symlink():
            try:
                raw: object = json.loads(runtime_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    doc = cast(dict[str, Any], raw)
                    candidate_rid = doc.get("runtime_id")
                    candidate_proto = doc.get("boot_protocol")
                    if (
                        doc.get("schema") == _RUNTIME_SCHEMA
                        and doc.get("platform") == SERVER_PLATFORM
                        and isinstance(candidate_rid, str)
                        and _SHA256_RE.fullmatch(candidate_rid) is not None
                        and type(candidate_proto) is int
                        and candidate_proto >= 1
                    ):
                        runtime_id = candidate_rid
                        boot_protocol = candidate_proto
                        runtime_mode = "immutable_locked" if immutable_locked else "app_layer"
                        raw_builtin = doc.get("builtin_version")
                        if isinstance(raw_builtin, str) and raw_builtin.strip():
                            builtin_version = builtin_version_override or raw_builtin.strip()
                        raw_schema_max = doc.get("builtin_schema_max_versions")
                        if isinstance(raw_schema_max, dict):
                            parsed_max: dict[str, int] = {}
                            valid_schema = True
                            for k, v in cast(dict[object, object], raw_schema_max).items():
                                if isinstance(k, str) and type(v) is int and v >= 1:
                                    parsed_max[k] = v
                                else:
                                    valid_schema = False
                                    break
                            if valid_schema and parsed_max:
                                builtin_schema_max = parsed_max
                        raw_trust = doc.get("trust")
                        if isinstance(raw_trust, dict):
                            trust = cast(dict[str, Any], raw_trust)
                            raw_channels = trust.get("channels")
                            if isinstance(raw_channels, dict):
                                for ch in ("stable", "preview"):
                                    url = cast(dict[object, object], raw_channels).get(ch)
                                    if isinstance(url, str):
                                        require_https_origin(url)
                                        channels[ch] = url
                            trust_keys = trust.get("public_keys")
                            if isinstance(trust_keys, list) and trust_keys:
                                str_keys = [
                                    item for item in cast(list[object], trust_keys)
                                    if isinstance(item, str)
                                ]
                                if len(str_keys) == len(cast(list[object], trust_keys)):
                                    raw_keys = str_keys
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                runtime_mode = "immutable_locked" if immutable_locked else "legacy_container"

    if immutable_locked:
        runtime_mode = "immutable_locked"

    if channels_override is not None:
        channels = dict(channels_override)
    if public_keys_override is not None:
        raw_keys = list(public_keys_override)

    decoded_keys = tuple(decode_public_keys(raw_keys))
    return ServerRuntimeInfo(
        runtime_mode=runtime_mode,
        immutable_locked=immutable_locked,
        runtime_id=runtime_id,
        boot_protocol=boot_protocol,
        builtin_version=builtin_version,
        builtin_schema_max_versions=builtin_schema_max,
        channels=channels,
        public_keys=decoded_keys,
    )


def _validate_layer_relative_path(name: str) -> str:
    if (
        not name
        or "\\" in name
        or name.startswith("/")
        or name.endswith("/")
        or "\x00" in name
        or ":" in name
    ):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    if parts[0].startswith(".layer-"):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    if name != "layer.json" and not (
        name.startswith("chat_archive/") or name.startswith("web/")
    ):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    lowered = name.lower()
    if any(lowered.endswith(suffix) for suffix in _FORBIDDEN_LAYER_SUFFIXES) or ".so." in lowered:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    if name in _FORBIDDEN_LAYER_EXACT or any(
        name.startswith(prefix) for prefix in _FORBIDDEN_LAYER_PREFIXES
    ):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    return name


def _has_forbidden_binary_magic(payload: bytes) -> bool:
    return any(payload.startswith(magic) for magic in _BINARY_MAGICS)


def verify_and_extract_server_layer(
    zip_path: Path,
    target_dir: Path,
    *,
    manifest: Mapping[str, Any],
    expected_runtime_id: str,
    local_boot_protocol: int,
) -> dict[str, Any]:
    """Verify pure-code server app-layer ZIP against a signed manifest and extract atomically."""
    layer_meta = cast(dict[str, Any], manifest["layer"])
    expected_sha256 = str(layer_meta["sha256"])
    expected_size = int(layer_meta["size"])
    expected_unpacked = int(layer_meta["unpacked_size"])
    expected_file_count = int(layer_meta["file_count"])
    expected_version = str(manifest["version"])
    manifest_runtime_id = str(cast(dict[str, Any], layer_meta["runtime_ids"])[SERVER_PLATFORM])
    min_boot_protocol = int(layer_meta["min_boot_protocol"])
    expected_schema_max = cast(dict[str, int], layer_meta["schema_max_versions"])

    if manifest_runtime_id != expected_runtime_id or min_boot_protocol > local_boot_protocol:
        raise ArchiveError(ErrorCode.UPDATE_STATE_INVALID)

    actual_size = zip_path.stat().st_size
    if actual_size != expected_size or actual_size > MAX_SERVER_LAYER_PACKAGE_BYTES:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    with zip_path.open("rb") as handle:
        actual_sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual_sha256 != expected_sha256:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)

    staging_root = target_dir.parent / f".staging-{expected_version}-{secrets.token_hex(6)}"
    staging_root.mkdir(parents=True, exist_ok=False)
    try:
        file_hashes: dict[str, str] = {}
        total_unpacked = 0
        layer_json_bytes: bytes | None = None
        try:
            with zipfile.ZipFile(zip_path, "r") as archive:
                infos = archive.infolist()
                if len(infos) > MAX_SERVER_LAYER_FILES + 1:
                    raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                seen_names: set[str] = set()
                for info in infos:
                    if info.is_dir():
                        continue
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                    rel = _validate_layer_relative_path(info.filename)
                    if rel in seen_names:
                        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                    seen_names.add(rel)
                    payload = archive.read(info)
                    if _has_forbidden_binary_magic(payload):
                        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                    total_unpacked += len(payload)
                    if (
                        total_unpacked > MAX_SERVER_LAYER_UNPACKED_BYTES
                        or total_unpacked > expected_unpacked
                    ):
                        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                    if rel == "layer.json":
                        layer_json_bytes = payload
                    else:
                        file_hashes[rel] = hashlib.sha256(payload).hexdigest()
                    out_path = staging_root / rel
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(payload)
        except ArchiveError:
            raise
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None

        if layer_json_bytes is None:
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        try:
            raw_layer_doc: object = json.loads(layer_json_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None
        if not isinstance(raw_layer_doc, dict):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        layer_doc = cast(dict[str, Any], raw_layer_doc)
        declared_files_raw = layer_doc.get("files")
        if (
            layer_doc.get("schema") != _LAYER_SCHEMA
            or layer_doc.get("version") != expected_version
            or layer_doc.get("platform") != SERVER_PLATFORM
            or layer_doc.get("runtime_id") != expected_runtime_id
            or layer_doc.get("min_boot_protocol") != min_boot_protocol
            or layer_doc.get("schema_max_versions") != expected_schema_max
            or not isinstance(declared_files_raw, dict)
        ):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        declared_files = cast(dict[str, str], declared_files_raw)
        if len(declared_files) != expected_file_count or file_hashes != declared_files:
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        if "chat_archive/__init__.py" not in declared_files or "web/index.html" not in declared_files:
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)

        # Persist immutable verification proof alongside extracted files for server_boot.py.
        shutil.copyfile(zip_path, staging_root / ".layer-archive.zip")
        atomic_write_text(
            staging_root / ".layer-authorization.json",
            json.dumps(dict(manifest), ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            mode=0o600,
        )

        # Atomically promote staging_root -> target_dir.
        backup_existing: Path | None = None
        if target_dir.exists():
            backup_existing = target_dir.parent / f".replaced-{expected_version}-{secrets.token_hex(4)}"
            os.replace(target_dir, backup_existing)
        try:
            os.replace(staging_root, target_dir)
        except BaseException:
            if backup_existing is not None and backup_existing.exists() and not target_dir.exists():
                os.replace(backup_existing, target_dir)
            raise
        if backup_existing is not None:
            shutil.rmtree(backup_existing, ignore_errors=True)
        return layer_doc
    except BaseException:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise


def verify_installed_server_layer_dir(
    layer_dir: Path,
    *,
    expected_version: str,
    expected_runtime_id: str,
    local_boot_protocol: int,
    public_keys: Sequence[bytes],
    expected_channel_origins: Sequence[tuple[str, str, int]],
) -> dict[str, Any]:
    """Re-verify an extracted layer directory (Ed25519 auth + ZIP-bound layer.json + file SHA-256)."""
    if _VERSION_RE.fullmatch(expected_version) is None:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    if not layer_dir.is_dir() or layer_dir.is_symlink():
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    auth_path = layer_dir / ".layer-authorization.json"
    archive_path = layer_dir / ".layer-archive.zip"
    layer_json_path = layer_dir / "layer.json"
    for required in (auth_path, archive_path, layer_json_path):
        if not required.is_file() or required.is_symlink():
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    try:
        with auth_path.open("rb") as auth_handle:
            auth_bytes = auth_handle.read(_MAX_LAYER_JSON_BYTES + 1)
        if len(auth_bytes) > _MAX_LAYER_JSON_BYTES:
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        raw_auth: object = json.loads(auth_bytes.decode("utf-8"))
    except ArchiveError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None
    if not isinstance(raw_auth, dict):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    auth_doc = cast(dict[str, Any], raw_auth)

    try:
        verify_manifest_signature(auth_doc, public_keys)
    except ServerManifestError:
        raise ArchiveError(ErrorCode.UPDATE_SIGNATURE_INVALID) from None

    raw_layer_meta = auth_doc.get("layer")
    if not isinstance(raw_layer_meta, dict):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    layer_meta = cast(dict[str, Any], raw_layer_meta)
    try:
        layer_origin = require_https_origin(str(layer_meta.get("url", "")))
    except ValueError:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None
    if expected_channel_origins and layer_origin not in expected_channel_origins:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)

    with archive_path.open("rb") as handle:
        archive_size = os.fstat(handle.fileno()).st_size
        if auth_doc.get("version") != expected_version or archive_size != layer_meta.get("size"):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        archive_sha = hashlib.file_digest(handle, "sha256").hexdigest()
        if archive_sha != layer_meta.get("sha256"):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        # Bind on-disk layer.json byte-for-byte to layer.json inside the verified signed archive.
        handle.seek(0)
        try:
            with zipfile.ZipFile(handle, "r") as archive:
                entry = archive.getinfo("layer.json")
                if entry.file_size > _MAX_LAYER_JSON_BYTES:
                    raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
                with archive.open(entry) as source:
                    expected_layer_bytes = source.read(_MAX_LAYER_JSON_BYTES + 1)
        except ArchiveError:
            raise
        except (KeyError, zipfile.BadZipFile, OSError, RuntimeError):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None
    if len(expected_layer_bytes) > _MAX_LAYER_JSON_BYTES:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    try:
        with layer_json_path.open("rb") as current:
            actual_layer_bytes = current.read(_MAX_LAYER_JSON_BYTES + 1)
    except OSError:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None
    if actual_layer_bytes != expected_layer_bytes:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    try:
        raw_layer: object = json.loads(expected_layer_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID) from None
    if not isinstance(raw_layer, dict):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    layer_doc = cast(dict[str, Any], raw_layer)

    if (
        layer_doc.get("schema") != _LAYER_SCHEMA
        or layer_doc.get("version") != expected_version
        or layer_doc.get("platform") != SERVER_PLATFORM
        or layer_doc.get("runtime_id") != expected_runtime_id
        or type(layer_doc.get("min_boot_protocol")) is not int
        or int(layer_doc["min_boot_protocol"]) > local_boot_protocol
        or layer_doc.get("schema_max_versions") != layer_meta.get("schema_max_versions")
    ):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)

    declared_raw = layer_doc.get("files")
    if not isinstance(declared_raw, dict):
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    declared = cast(dict[str, str], declared_raw)
    if len(declared) > MAX_SERVER_LAYER_FILES:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    meta_file_count = layer_meta.get("file_count")
    if type(meta_file_count) is int and len(declared) != meta_file_count:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    meta_unpacked = layer_meta.get("unpacked_size")
    max_unpacked = (
        min(meta_unpacked, MAX_SERVER_LAYER_UNPACKED_BYTES)
        if type(meta_unpacked) is int and meta_unpacked > 0
        else MAX_SERVER_LAYER_UNPACKED_BYTES
    )

    observed: dict[str, str] = {}
    total_unpacked = len(expected_layer_bytes)
    reserved = {".layer-authorization.json", ".layer-archive.zip", "layer.json"}
    for entry in sorted(layer_dir.rglob("*")):
        if entry.is_symlink():
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        if entry.is_dir():
            continue
        rel = entry.relative_to(layer_dir).as_posix()
        if rel in reserved:
            continue
        _validate_layer_relative_path(rel)
        st = entry.stat()
        if not stat.S_ISREG(st.st_mode):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        remaining = max_unpacked - total_unpacked
        if st.st_size > remaining:
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        with entry.open("rb") as entry_handle:
            data = entry_handle.read(remaining + 1)
        total_unpacked += len(data)
        if total_unpacked > max_unpacked:
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        if _has_forbidden_binary_magic(data):
            raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
        observed[rel] = hashlib.sha256(data).hexdigest()

    if observed != declared:
        raise ArchiveError(ErrorCode.UPDATE_PACKAGE_INVALID)
    return layer_doc


class _DownloadProgressTracker:
    """Self-contained download progress tracker matching ``UpdateDownloadProgress``."""

    def __init__(self, version: str, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._version = version
        self._clock = clock
        self._phase: Literal["connecting", "downloading", "verifying"] = "connecting"
        self._downloaded = 0
        self._total: int | None = None
        self._started_at = clock()
        self._last_progress_at = self._started_at
        self._speed: int | None = None
        self._eta: int | None = None

    def update(self, downloaded_bytes: int, total_bytes: int | None) -> None:
        now = self._clock()
        self._phase = "downloading"
        if downloaded_bytes > self._downloaded:
            self._last_progress_at = now
        self._downloaded = max(0, downloaded_bytes)
        if total_bytes is not None and total_bytes > 0:
            self._total = total_bytes
        elapsed = max(now - self._started_at, 0.001)
        if self._downloaded > 0 and elapsed >= 0.05:
            speed = int(self._downloaded / elapsed)
            self._speed = speed
            if self._total is not None and speed > 0:
                remaining = max(self._total - self._downloaded, 0)
                self._eta = int(remaining / speed)

    def mark_verifying(self) -> None:
        self._phase = "verifying"
        self._eta = 0

    def snapshot(self) -> dict[str, object]:
        now = self._clock()
        stalled = (
            self._phase == "downloading"
            and (now - self._last_progress_at) >= 15.0
        )
        return {
            "version": self._version,
            "phase": self._phase,
            "downloaded_bytes": self._downloaded,
            "total_bytes": self._total,
            "speed_bytes_per_sec": self._speed,
            "eta_seconds": self._eta,
            "stalled": stalled,
        }


def _copy_sqlite_online(source: Path, destination: Path) -> str:
    source_uri = f"{source.as_uri()}?mode=ro"
    with (
        closing(sqlite3.connect(source_uri, uri=True)) as src,
        closing(sqlite3.connect(destination)) as dst,
    ):
        src.execute("PRAGMA query_only = ON")
        src.backup(dst)
    with destination.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class ServerUpdateService:
    """Manages self-hosted server update checks, verified hot layers, snapshots, and host IPC."""

    def __init__(
        self,
        data_dir: Path,
        *,
        base_root: Path | None = None,
        updater_ipc_dir: Path | None = None,
        app_layer_updates_policy: str | None = None,
        boot_mode: str | None = None,
        current_version: str | None = None,
        builtin_version: str | None = None,
        channels: Mapping[str, str] | None = None,
        public_keys: Sequence[str] | None = None,
        fetch_bytes: FetchBytesFn | None = None,
        stream_download: StreamDownloadFn | None = None,
        request_restart: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.time,
        monotonic_clock: Callable[[], float] = time.monotonic,
        disk_usage: Callable[[Path], DiskUsage] = shutil.disk_usage,
        snapshot_headroom_bytes: int = DEFAULT_SNAPSHOT_HEADROOM_BYTES,
        initial_check_delay_seconds: float = DEFAULT_INITIAL_CHECK_DELAY_SECONDS,
        async_apply: bool = True,
    ) -> None:
        self._data_dir = data_dir
        self._updates_dir = data_dir / "updates"
        self._layers_dir = self._updates_dir / "layers"
        self._downloads_dir = self._updates_dir / "downloads"
        self._snapshots_dir = self._updates_dir / "pre-upgrade-snapshots"
        self._state_path = self._updates_dir / "server-update-state.json"
        self._restart_request_path = self._updates_dir / "restart-request.json"
        self._ipc_dir = updater_ipc_dir if updater_ipc_dir is not None else (data_dir / "updater-ipc")
        self._runtime = _load_runtime_info(
            base_root=base_root,
            policy_raw=app_layer_updates_policy,
            boot_mode_raw=boot_mode,
            channels_override=channels,
            public_keys_override=public_keys,
            builtin_version_override=builtin_version,
        )
        self._current_version = (
            current_version
            or os.environ.get("CHAT_ARCHIVE_SERVER_LAYER_VERSION")
            or SERVER_VERSION
        )
        self._fetch_bytes: FetchBytesFn = fetch_bytes or _default_fetch_bytes
        self._stream_download: StreamDownloadFn = stream_download or _default_stream_download
        self._request_restart: Callable[[], None] = (
            request_restart or self._default_request_restart
        )
        self._clock = clock
        self._monotonic = monotonic_clock
        self._disk_usage = disk_usage
        self._snapshot_headroom = snapshot_headroom_bytes
        self._initial_check_delay = initial_check_delay_seconds
        self._async_apply = async_apply

        self._lock = threading.RLock()
        self._check_cond = threading.Condition(self._lock)
        self._check_ticket: _CheckTicket | None = None
        self._preference_generation = 0
        self._last_attempt_at: float | None = None
        self._explicit_wake = False
        self._phase: UpdatePhase = "idle"
        self._draining = False
        self._progress: _DownloadProgressTracker | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._checker_thread: threading.Thread | None = None
        self._apply_thread: threading.Thread | None = None
        self._consecutive_failures = 0
        self._state: dict[str, Any] = self._load_state()

    @property
    def runtime_info(self) -> ServerRuntimeInfo:
        return self._runtime

    def is_draining(self) -> bool:
        with self._lock:
            return self._draining

    def _default_request_restart(self) -> None:
        def _signal_later() -> None:
            time.sleep(0.35)
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except OSError:
                os._exit(RESTART_EXIT_CODE)

        threading.Thread(
            target=_signal_later,
            name="chat-archive-server-restart",
            daemon=True,
        ).start()

    def _default_state(self) -> dict[str, Any]:
        return {
            "schema": "chat-archive.server-update-state.v1",
            "channel": "stable",
            "auto_check_enabled": True,
            "checked_at": None,
            "next_check_at": None,
            "last_error_code": None,
            "manifest_state": None,
            "channel_ledger": {},
            "last_offer": None,
            "staged_version": None,
            "active_layer": None,
            "previous_layer": None,
            "last_healthy": None,
            "failed_versions": [],
            "pre_upgrade_snapshot_at": None,
            "schema_max_by_layer": {},
            "postponed_version": None,
            "postponed_until": None,
        }

    def _load_state(self) -> dict[str, Any]:
        default = self._default_state()
        if not self._state_path.is_file() or self._state_path.is_symlink():
            return default
        try:
            raw: object = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return default
        if not isinstance(raw, dict):
            return default
        loaded = cast(dict[str, Any], raw)
        merged = dict(default)
        for key in default:
            if key in loaded:
                merged[key] = loaded[key]
        if merged["channel"] not in {"stable", "preview"}:
            merged["channel"] = "stable"
        merged["auto_check_enabled"] = bool(merged["auto_check_enabled"])
        if not isinstance(merged["channel_ledger"], dict):
            merged["channel_ledger"] = {}
        if not isinstance(merged["failed_versions"], list):
            merged["failed_versions"] = []
        if not isinstance(merged["schema_max_by_layer"], dict):
            merged["schema_max_by_layer"] = {}
        # Clear stale staged_version once we are already running it.
        if merged["staged_version"] == self._current_version:
            merged["staged_version"] = None
        return merged

    def _sync_supervisor_fields_from_disk(self) -> None:
        if not self._state_path.is_file() or self._state_path.is_symlink():
            return
        try:
            raw: object = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        disk = cast(dict[str, Any], raw)
        if "last_healthy" in disk and disk["last_healthy"] is not None:
            self._state["last_healthy"] = disk["last_healthy"]
        if isinstance(disk.get("failed_versions"), list):
            self._state["failed_versions"] = list(disk["failed_versions"])
        if disk.get("staged_version") is None and self._state.get("staged_version") == self._current_version:
            self._state["staged_version"] = None

    def _save_state(self, *, merge_supervisor_fields: bool = True) -> None:
        if merge_supervisor_fields:
            self._sync_supervisor_fields_from_disk()
        self._updates_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self._state_path,
            json.dumps(self._state, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            mode=0o600,
        )

    def _read_safe_ipc_json(self, filename: str) -> dict[str, Any] | None:
        if self._ipc_dir.is_symlink() or not self._ipc_dir.is_dir():
            return None
        path = self._ipc_dir / filename
        if not path.is_file() or path.is_symlink():
            return None
        try:
            if path.stat().st_size > _MAX_IPC_JSON_BYTES:
                return None
            raw: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        return cast(dict[str, Any], raw)

    def _host_updater_status(self) -> dict[str, object]:
        caps = self._read_safe_ipc_json("host-capabilities.json")
        available = bool(
            caps is not None
            and caps.get("schema") == _HOST_CAPABILITIES_SCHEMA
            and caps.get("enabled") is True
        )
        if not available:
            return {
                "available": False,
                "state": "unavailable",
                "target_version": None,
                "last_error_code": None,
                "updated_at": None,
            }
        pending_req = self._read_safe_ipc_json("request.json")
        has_pending_req = bool(
            pending_req is not None and pending_req.get("schema") == _HOST_REQUEST_SCHEMA
        )
        raw_status = self._read_safe_ipc_json("status.json")
        if has_pending_req and (
            raw_status is None
            or raw_status.get("request_id") != cast(dict[str, Any], pending_req).get("request_id")
        ):
            req_at = cast(dict[str, Any], pending_req).get("requested_at")
            return {
                "available": True,
                "state": "requested",
                "target_version": None,
                "last_error_code": None,
                "updated_at": req_at if type(req_at) is int and req_at >= 0 else None,
            }
        if raw_status is None:
            return {
                "available": True,
                "state": "idle",
                "target_version": None,
                "last_error_code": None,
                "updated_at": None,
            }
        state = raw_status.get("state")
        if not isinstance(state, str) or state not in _HOST_STATUS_STATES:
            state = "idle"
        target_version = raw_status.get("target_version")
        if not isinstance(target_version, str) or len(target_version) > 64:
            target_version = None
        last_error = raw_status.get("last_error_code")
        if not isinstance(last_error, str) or _SAFE_CODE_RE.fullmatch(last_error) is None:
            last_error = None
        updated_at = raw_status.get("updated_at")
        if type(updated_at) is not int or updated_at < 0:
            updated_at = None
        return {
            "available": True,
            "state": state,
            "target_version": target_version,
            "last_error_code": last_error,
            "updated_at": updated_at,
        }

    def _previous_target_version(self) -> str | None:
        if self._runtime.runtime_mode != "app_layer":
            return None
        prev = self._state.get("previous_layer")
        if isinstance(prev, str) and prev and prev != self._current_version:
            if prev == "builtin":
                return (
                    self._runtime.builtin_version
                    if self._runtime.builtin_version != self._current_version
                    else None
                )
            if _VERSION_RE.fullmatch(prev) is not None and (self._layers_dir / prev / "layer.json").is_file():
                return prev
        if self._current_version != self._runtime.builtin_version:
            return self._runtime.builtin_version
        return None

    def _schema_limits_for_rollback_target(self, target_version: str) -> dict[str, int] | None:
        if target_version == self._runtime.builtin_version:
            return dict(self._runtime.builtin_schema_max_versions)
        if _VERSION_RE.fullmatch(target_version) is None:
            return None
        layer_json = self._layers_dir / target_version / "layer.json"
        if layer_json.is_file() and not layer_json.is_symlink():
            try:
                raw: object = json.loads(layer_json.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    limits = cast(dict[str, Any], raw).get("schema_max_versions")
                    if isinstance(limits, dict):
                        return {
                            str(k): int(v)
                            for k, v in cast(dict[object, object], limits).items()
                            if type(v) is int
                        }
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
                return None
        stored = cast(dict[str, Any], self._state.get("schema_max_by_layer", {})).get(target_version)
        if isinstance(stored, dict):
            return {
                str(k): int(v)
                for k, v in cast(dict[object, object], stored).items()
                if type(v) is int
            }
        return None

    def _compute_rollback_blocked_reason(self, target_version: str | None) -> str | None:
        if target_version is None:
            return None
        if self._runtime.immutable_locked:
            return "immutable_locked"
        limits = self._schema_limits_for_rollback_target(target_version)
        if limits is None:
            return "layer_unavailable"
        for db_name in SERVER_SQLITE_MAX_SCHEMA_VERSIONS:
            db_path = self._data_dir / db_name
            if not db_path.is_file():
                continue
            try:
                observed = read_sqlite_schema_versions(db_path)
            except Exception:
                return "schema_check_failed"
            for component, found in observed.items():
                allowed = limits.get(component)
                if allowed is not None and found > allowed:
                    return "schema_migrated"
        return None

    @staticmethod
    def _offer_matches_preference(offer: Mapping[str, Any], preference: str) -> bool:
        offer_ch = offer.get("channel")
        if preference == "preview":
            return offer_ch in {"stable", "preview"}
        return offer_ch == "stable"

    def _active_postpone(self) -> tuple[str | None, int | None]:
        version = self._state.get("postponed_version")
        until = self._state.get("postponed_until")
        now_ms = int(self._clock() * 1000)
        if (
            isinstance(version, str)
            and type(until) is int
            and 0 < until - now_ms <= POSTPONE_MS
        ):
            return version, until
        return None, None

    def _classify_offer(
        self,
        offer: Mapping[str, Any] | None,
        host_updater: Mapping[str, object],
    ) -> tuple[
        str | None,
        UpdateChannel | None,
        UpdateKind | None,
        int | None,
        str | None,
        str | None,
    ]:
        if offer is None:
            return None, None, None, None, None, None
        version = offer.get("version")
        if not isinstance(version, str):
            return None, None, None, None, None, None
        failed_versions = self._state.get("failed_versions", [])
        if isinstance(failed_versions, list) and version in failed_versions:
            return None, None, None, None, None, None
        try:
            if parse_semver_key(version) <= parse_semver_key(self._current_version):
                return None, None, None, None, None, None
        except ValueError:
            return None, None, None, None, None, None

        raw_channel = offer.get("channel")
        offer_channel: UpdateChannel | None = (
            cast(UpdateChannel, raw_channel) if raw_channel in {"stable", "preview"} else None
        )
        notes = offer.get("release_notes_summary")
        summary = notes if isinstance(notes, str) else None
        src = offer.get("source_url")
        source_url = src if isinstance(src, str) else None
        raw_layer = offer.get("layer")
        layer = cast(dict[str, Any], raw_layer) if isinstance(raw_layer, dict) else {}
        layer_size = layer.get("size")
        offer_size = layer_size if type(layer_size) is int else None
        layer_runtimes = layer.get("runtime_ids")
        target_runtime_id = (
            cast(dict[str, Any], layer_runtimes).get(SERVER_PLATFORM)
            if isinstance(layer_runtimes, dict)
            else None
        )
        min_boot = layer.get("min_boot_protocol")

        if self._runtime.immutable_locked:
            return version, offer_channel, "immutable_manual", offer_size, summary, source_url
        if (
            self._runtime.runtime_mode == "app_layer"
            and self._runtime.runtime_id is not None
            and target_runtime_id == self._runtime.runtime_id
            and type(min_boot) is int
            and min_boot <= self._runtime.boot_protocol
        ):
            return version, offer_channel, "quick", offer_size, summary, source_url
        if bool(host_updater.get("available")):
            return version, offer_channel, "full_host", offer_size, summary, source_url
        return version, offer_channel, "full_cli", offer_size, summary, source_url

    def status(self) -> dict[str, object]:
        with self._lock:
            self._sync_supervisor_fields_from_disk()
            host_updater = self._host_updater_status()
            raw_offer = self._state.get("last_offer")
            offer = cast(dict[str, Any], raw_offer) if isinstance(raw_offer, dict) else None
            preference = cast(str, self._state["channel"])
            # Stable preference only surfaces stable offers; preview opt-in surfaces both.
            if offer is not None and not self._offer_matches_preference(offer, preference):
                offer = None
            (
                available_version,
                offer_channel,
                update_kind,
                offer_size,
                notes,
                source_url,
            ) = self._classify_offer(offer, host_updater)
            previous_version = self._previous_target_version()
            rollback_blocked = self._compute_rollback_blocked_reason(previous_version)
            postponed_version, postponed_until = self._active_postpone()
            phase = self._phase
            if phase == "idle" and host_updater["state"] in {
                "requested",
                "checking",
                "pulling",
                "restarting",
                "verifying",
            }:
                phase = "host_upgrading"
            return {
                "configured": bool(self._runtime.channels and self._runtime.public_keys),
                "current_version": self._current_version,
                "builtin_version": self._runtime.builtin_version,
                "runtime_mode": self._runtime.runtime_mode,
                "immutable_locked": self._runtime.immutable_locked,
                "channel": self._state["channel"],
                "auto_check_enabled": bool(self._state["auto_check_enabled"]),
                "available_version": available_version,
                "offer_channel": offer_channel,
                "update_kind": update_kind,
                "offer_size": offer_size,
                "release_notes_summary": notes,
                "source_url": source_url,
                "staged_version": self._state.get("staged_version"),
                "previous_version": previous_version,
                "rollback_blocked_reason": rollback_blocked,
                "phase": phase,
                "draining": self._draining,
                "checked_at": self._state.get("checked_at"),
                "next_check_at": self._state.get("next_check_at"),
                "consecutive_check_failures": self._consecutive_failures,
                "postponed_version": postponed_version,
                "postponed_until": postponed_until,
                "last_error_code": self._state.get("last_error_code"),
                "manifest_state": self._state.get("manifest_state"),
                "pre_upgrade_snapshot_at": self._state.get("pre_upgrade_snapshot_at"),
                "upgrade_command": DEFAULT_UPGRADE_COMMAND,
                "download_progress": (
                    None if self._progress is None else self._progress.snapshot()
                ),
                "host_updater": host_updater,
            }

    def set_preferences(
        self,
        *,
        auto_check_enabled: bool | None = None,
        channel: UpdateChannel | None = None,
    ) -> dict[str, object]:
        with self._lock:
            now = int(self._clock())
            was_enabled = bool(self._state["auto_check_enabled"])
            changed_channel = False
            just_enabled = False
            if auto_check_enabled is not None:
                enabled = bool(auto_check_enabled)
                self._state["auto_check_enabled"] = enabled
                if not enabled:
                    self._state["next_check_at"] = None
                elif not was_enabled:
                    just_enabled = True
            if channel is not None:
                if channel not in {"stable", "preview"}:
                    raise ArchiveError(ErrorCode.QUERY_INVALID)
                if channel != self._state["channel"]:
                    self._state["channel"] = channel
                    self._preference_generation += 1
                    raw_offer = self._state.get("last_offer")
                    if not isinstance(raw_offer, dict) or not self._offer_matches_preference(
                        cast(dict[str, Any], raw_offer), channel
                    ):
                        self._state["last_offer"] = None
                    self._state["manifest_state"] = None
                    self._state["last_error_code"] = None
                    self._last_attempt_at = None
                    changed_channel = True
            if just_enabled:
                self._last_attempt_at = None
                self._state["next_check_at"] = now
            elif self._state["auto_check_enabled"] and (
                self._state["next_check_at"] is None or changed_channel
            ):
                self._state["next_check_at"] = now if changed_channel else now + AUTO_CHECK_INTERVAL_SECONDS
            self._save_state()
            should_wake = bool(self._state["auto_check_enabled"]) and (just_enabled or changed_channel)
            if should_wake:
                self._explicit_wake = True
                self._wake_event.set()
            elif not self._state["auto_check_enabled"]:
                self._wake_event.set()
            return self.status()

    def postpone(self, *, version: str, until: int | None = None) -> dict[str, object]:
        if _VERSION_RE.fullmatch(version) is None:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        with self._lock:
            now_ms = int(self._clock() * 1000)
            max_deadline = now_ms + POSTPONE_MS
            deadline = max_deadline if until is None else min(until, max_deadline)
            if deadline <= now_ms:
                self._state["postponed_version"] = None
                self._state["postponed_until"] = None
            else:
                self._state["postponed_version"] = version
                self._state["postponed_until"] = deadline
            self._save_state()
            return self.status()

    def _ledger_entry_for(self, channel: str) -> VerifiedChannelLedgerEntry | None:
        raw_ledger = cast(dict[str, Any], self._state.get("channel_ledger", {}))
        raw = raw_ledger.get(channel)
        if not isinstance(raw, dict):
            return None
        entry = cast(dict[str, Any], raw)
        try:
            return VerifiedChannelLedgerEntry(
                revision=int(entry["revision"]),
                digest=str(entry["digest"]),
                version=str(entry["version"]),
                published_at=int(entry["published_at"]),
            )
        except (KeyError, ValueError, TypeError):
            return None

    def _next_schedule_timestamp(self, *, failed: bool) -> int:
        now = int(self._clock())
        if failed:
            idx = min(self._consecutive_failures - 1, len(_BACKOFF_SECONDS) - 1)
            return now + _BACKOFF_SECONDS[max(idx, 0)]
        jitter = secrets.randbelow(int(AUTO_CHECK_INTERVAL_SECONDS * 0.2) + 1)
        return now + AUTO_CHECK_INTERVAL_SECONDS + jitter

    def _run_async_auto_check(self) -> None:
        if self._stop_event.is_set():
            return
        try:
            self.check(manual=False)
        except Exception:
            logging.getLogger(__name__).debug("triggered auto update check failed", exc_info=True)

    def request_check(self, *, trigger: CheckTrigger = "manual") -> dict[str, object]:
        if trigger == "manual":
            return self.check(manual=True)
        if trigger not in _AUTO_CHECK_TRIGGERS:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        spawn_oneshot = False
        with self._lock:
            if not self._state.get("auto_check_enabled", True):
                return self.status()
            if not self._runtime.channels:
                return self.status()
            if self._phase != "idle" or self._check_ticket is not None:
                return self.status()
            now = self._clock()
            last_at = self._last_attempt_at
            if last_at is None:
                persisted_checked = self._state.get("checked_at")
                if isinstance(persisted_checked, (int, float)) and not isinstance(persisted_checked, bool):
                    last_at = float(persisted_checked)
            if last_at is not None and 0.0 <= (now - last_at) < RECOVERY_COOLDOWN_SECONDS:
                return self.status()
            self._last_attempt_at = now
            self._state["next_check_at"] = int(now)
            if self._checker_thread is not None and self._checker_thread.is_alive():
                self._explicit_wake = True
                self._wake_event.set()
            else:
                spawn_oneshot = True
            snapshot = self.status()
        if spawn_oneshot:
            threading.Thread(
                target=self._run_async_auto_check,
                name=f"chat-archive-server-update-check-{trigger}",
                daemon=True,
            ).start()
        return snapshot

    def check(self, *, manual: bool = True) -> dict[str, object]:
        while True:
            with self._lock:
                if self._phase not in {"idle", "checking"}:
                    if manual:
                        raise ArchiveError(ErrorCode.UPDATE_IN_PROGRESS)
                    return self.status()
                in_flight = self._check_ticket
                if in_flight is not None:
                    if not manual:
                        return self.status()
                    while not in_flight.done:
                        self._check_cond.wait()
                    if in_flight.generation == self._preference_generation:
                        if in_flight.error is not None:
                            raise in_flight.error
                        if in_flight.status is not None:
                            return in_flight.status
                        return self.status()
                    # Channel changed while the previous check was in flight; re-run for the new channel.
                    continue

                preference = cast(UpdateChannel, self._state["channel"])
                channels_to_check: tuple[UpdateChannel, ...] = (
                    ("stable", "preview") if preference == "preview" else ("stable",)
                )
                targets: list[tuple[UpdateChannel, str, VerifiedChannelLedgerEntry | None]] = []
                for ch in channels_to_check:
                    url = self._runtime.channels.get(ch)
                    if url:
                        targets.append((ch, url, self._ledger_entry_for(ch)))
                if not targets:
                    raise ArchiveError(ErrorCode.UPDATE_NOT_CONFIGURED)

                generation = self._preference_generation
                ticket = _CheckTicket(generation)
                self._check_ticket = ticket
                self._phase = "checking"
                self._last_attempt_at = self._clock()
                break

        now = int(self._clock())
        verified: list[tuple[UpdateChannel, dict[str, Any], VerifiedChannelLedgerEntry]] = []
        failures: list[tuple[UpdateChannel, str, ErrorCode]] = []
        unpublished_count = 0

        try:
            for ch, url, previous_entry in targets:
                try:
                    payload = self._fetch_bytes(url, MAX_SERVER_MANIFEST_BYTES)
                    document, next_entry = verify_server_update_manifest_bytes(
                        payload,
                        public_keys=self._runtime.public_keys,
                        channel=ch,
                        url=url,
                        now=now,
                        previous=previous_entry,
                    )
                    verified.append((ch, document, next_entry))
                except ServerManifestError as exc:
                    reason = str(exc)
                    error_code = (
                        ErrorCode.UPDATE_SIGNATURE_INVALID
                        if reason == "signature_invalid"
                        else ErrorCode.UPDATE_MANIFEST_INVALID
                    )
                    failures.append((ch, reason, error_code))
                except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
                    is_unpublished = (
                        isinstance(exc, urllib.error.HTTPError)
                        and exc.code == 404
                        and previous_entry is None
                    )
                    if is_unpublished:
                        unpublished_count += 1
                    else:
                        failures.append((ch, "network_error", ErrorCode.UPDATE_UNAVAILABLE))

            with self._lock:
                self._phase = "idle"
                # Always persist verified channel ledgers so replay protection never regresses.
                ledger = cast(dict[str, Any], self._state.setdefault("channel_ledger", {}))
                for ch, _doc, next_entry in verified:
                    ledger[ch] = {
                        "revision": next_entry.revision,
                        "digest": next_entry.digest,
                        "version": next_entry.version,
                        "published_at": next_entry.published_at,
                    }

                # Discard stale result if the channel preference changed mid-flight.
                if generation != self._preference_generation or preference != self._state["channel"]:
                    self._save_state()
                    snapshot = self.status()
                    ticket.status = snapshot
                    return snapshot

                self._state["checked_at"] = now

                if verified:
                    raw_failed = self._state.get("failed_versions", [])
                    failed_versions: set[str] = (
                        {item for item in cast(list[object], raw_failed) if isinstance(item, str)}
                        if isinstance(raw_failed, list)
                        else set()
                    )
                    all_docs = [doc for _ch, doc, _entry in verified]
                    eligible_docs = [doc for doc in all_docs if str(doc["version"]) not in failed_versions]
                    higher_docs = [
                        doc
                        for doc in eligible_docs
                        if parse_semver_key(str(doc["version"])) > parse_semver_key(self._current_version)
                    ]
                    pool = higher_docs or eligible_docs or all_docs
                    winner = max(
                        pool,
                        key=lambda d: (parse_semver_key(str(d["version"])), d.get("channel") == "stable"),
                    )
                    if higher_docs:
                        # A verified higher offer remains usable even during a partial single-channel outage.
                        self._state["last_offer"] = winner
                        self._consecutive_failures = 0
                        self._state["last_error_code"] = None
                        self._state["manifest_state"] = "update_available"
                        if self._state["auto_check_enabled"]:
                            self._state["next_check_at"] = self._next_schedule_timestamp(failed=False)
                        self._save_state()
                        snapshot = self.status()
                        ticket.status = snapshot
                        return snapshot

                    if not failures:
                        self._state["last_offer"] = winner
                        self._consecutive_failures = 0
                        self._state["last_error_code"] = None
                        self._state["manifest_state"] = "up_to_date"
                        if self._state["auto_check_enabled"]:
                            self._state["next_check_at"] = self._next_schedule_timestamp(failed=False)
                        self._save_state()
                        snapshot = self.status()
                        ticket.status = snapshot
                        return snapshot

                if not verified and not failures and unpublished_count == len(targets):
                    self._consecutive_failures = 0
                    self._state["last_offer"] = None
                    self._state["manifest_state"] = "channel_unpublished"
                    self._state["last_error_code"] = None
                    if self._state["auto_check_enabled"]:
                        self._state["next_check_at"] = self._next_schedule_timestamp(failed=False)
                    self._save_state()
                    snapshot = self.status()
                    ticket.status = snapshot
                    return snapshot

                # At least one checked channel failed and no higher verified offer is available.
                severity = {
                    ErrorCode.UPDATE_SIGNATURE_INVALID: 3,
                    ErrorCode.UPDATE_MANIFEST_INVALID: 2,
                    ErrorCode.UPDATE_UNAVAILABLE: 1,
                }
                _ch, reason, error_code = max(failures, key=lambda item: severity.get(item[2], 0))
                self._consecutive_failures += 1
                self._state["manifest_state"] = reason
                self._state["last_error_code"] = error_code.value
                if self._state["auto_check_enabled"]:
                    self._state["next_check_at"] = self._next_schedule_timestamp(failed=True)
                self._save_state()
                err = ArchiveError(
                    error_code,
                    retryable=(error_code == ErrorCode.UPDATE_UNAVAILABLE),
                )
                ticket.error = err
                if manual:
                    raise err from None
                snapshot = self.status()
                ticket.status = snapshot
                return snapshot
        finally:
            with self._lock:
                if self._phase == "checking":
                    self._phase = "idle"
                ticket.done = True
                if self._check_ticket is ticket:
                    self._check_ticket = None
                self._check_cond.notify_all()

    def _create_pre_upgrade_snapshot(self, target_version: str) -> int:
        present = [
            name for name in SNAPSHOT_DATABASES if (self._data_dir / name).is_file()
        ]
        now = int(self._clock())
        self._snapshots_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = 0
        for name in present:
            total_bytes += (self._data_dir / name).stat().st_size
            for suffix in ("-wal", "-shm"):
                sidecar = self._data_dir / f"{name}{suffix}"
                if sidecar.is_file():
                    total_bytes += sidecar.stat().st_size
        required_free = total_bytes * 2 + self._snapshot_headroom
        available_free = int(self._disk_usage(self._snapshots_dir).free)
        if available_free < required_free:
            raise ArchiveError(ErrorCode.DISK_SPACE_INSUFFICIENT)

        label = f"{now}-{self._current_version}-to-{target_version}-{secrets.token_hex(3)}"
        staging = self._snapshots_dir / f".staging-{label}"
        final_dir = self._snapshots_dir / label
        staging.mkdir(parents=True, exist_ok=False)
        try:
            copied: dict[str, str] = {}
            schema_versions: dict[str, dict[str, int]] = {}
            for name in present:
                src = self._data_dir / name
                dst = staging / name
                copied[name] = _copy_sqlite_online(src, dst)
                if name in SERVER_SQLITE_MAX_SCHEMA_VERSIONS:
                    schema_versions[name] = read_sqlite_schema_versions(dst)
            meta = {
                "schema": "chat-archive.pre-upgrade-snapshot.v1",
                "created_at": now,
                "from_version": self._current_version,
                "to_version": target_version,
                "files": copied,
                "schema_versions": schema_versions,
            }
            atomic_write_text(
                staging / "snapshot-manifest.json",
                json.dumps(meta, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
                mode=0o600,
            )
            os.replace(staging, final_dir)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        # Prune older snapshots beyond MAX_PRE_UPGRADE_SNAPSHOTS.
        completed = sorted(
            (
                entry
                for entry in self._snapshots_dir.iterdir()
                if entry.is_dir() and not entry.name.startswith(".staging-")
            ),
            key=lambda p: p.name,
        )
        while len(completed) > MAX_PRE_UPGRADE_SNAPSHOTS:
            oldest = completed.pop(0)
            shutil.rmtree(oldest, ignore_errors=True)
        return now

    def _write_restart_request(self, *, target_version: str, reason: Literal["apply", "rollback"]) -> None:
        self._updates_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "chat-archive.server-restart-request.v1",
            "requested_at": int(self._clock()),
            "target_version": target_version,
            "reason": reason,
        }
        atomic_write_text(
            self._restart_request_path,
            json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            mode=0o600,
        )

    def _verify_offer_authenticity(self, offer: Mapping[str, Any]) -> bool:
        """Re-verify Ed25519 signature, schema, version format, and layer download origin before use."""
        version = offer.get("version")
        offer_ch = offer.get("channel")
        if (
            offer.get("schema_version") != SERVER_UPDATE_SCHEMA
            or not isinstance(version, str)
            or _VERSION_RE.fullmatch(version) is None
            or not isinstance(offer_ch, str)
            or offer_ch not in self._runtime.channels
        ):
            return False
        try:
            verify_manifest_signature(offer, self._runtime.public_keys)
            expected_origin = require_https_origin(self._runtime.channels[offer_ch])
            raw_layer = offer.get("layer")
            if not isinstance(raw_layer, dict):
                return False
            layer_origin = require_https_origin(str(cast(dict[str, Any], raw_layer).get("url", "")))
            if layer_origin != expected_origin:
                return False
        except (ServerManifestError, ValueError, TypeError):
            return False
        return True

    def _run_quick_apply(self, manifest: dict[str, Any]) -> None:
        if not self._verify_offer_authenticity(manifest):
            with self._lock:
                self._phase = "idle"
                self._draining = False
                self._progress = None
                self._state["last_error_code"] = ErrorCode.UPDATE_SIGNATURE_INVALID.value
                self._save_state()
            if not self._async_apply:
                raise ArchiveError(ErrorCode.UPDATE_SIGNATURE_INVALID)
            return
        target_version = str(manifest["version"])
        layer_meta = cast(dict[str, Any], manifest["layer"])
        download_url = str(layer_meta["url"])
        expected_size = int(layer_meta["size"])
        runtime_id = self._runtime.runtime_id
        if runtime_id is None:
            raise ArchiveError(ErrorCode.UPDATE_STATE_INVALID)

        temp_zip = self._downloads_dir / f"{target_version}-{secrets.token_hex(4)}.zip.part"
        tracker = _DownloadProgressTracker(target_version, clock=self._monotonic)
        with self._lock:
            self._progress = tracker
            self._phase = "downloading"

        try:
            self._downloads_dir.mkdir(parents=True, exist_ok=True)
            self._stream_download(
                download_url,
                temp_zip,
                min(expected_size, MAX_SERVER_LAYER_PACKAGE_BYTES),
                tracker.update,
            )
            tracker.mark_verifying()
            layer_dir = self._layers_dir / target_version
            self._layers_dir.mkdir(parents=True, exist_ok=True)
            verify_and_extract_server_layer(
                temp_zip,
                layer_dir,
                manifest=manifest,
                expected_runtime_id=runtime_id,
                local_boot_protocol=self._runtime.boot_protocol,
            )

            with self._lock:
                self._phase = "snapshotting"
            snapshot_at = self._create_pre_upgrade_snapshot(target_version)

            with self._lock:
                self._phase = "draining"
                self._draining = True
                self._state["previous_layer"] = (
                    "builtin"
                    if self._current_version == self._runtime.builtin_version
                    else self._current_version
                )
                self._state["active_layer"] = target_version
                self._state["staged_version"] = target_version
                self._state["pre_upgrade_snapshot_at"] = snapshot_at
                self._state["last_error_code"] = None
                schema_map = cast(dict[str, Any], self._state.setdefault("schema_max_by_layer", {}))
                schema_map[target_version] = dict(cast(dict[str, int], layer_meta["schema_max_versions"]))
                self._save_state()
                self._write_restart_request(target_version=target_version, reason="apply")
                self._phase = "restarting"
            self._request_restart()
        except ArchiveError as exc:
            with self._lock:
                self._phase = "idle"
                self._draining = False
                self._progress = None
                self._state["last_error_code"] = exc.code.value
                self._save_state()
            if not self._async_apply:
                raise
        except Exception:
            with self._lock:
                self._phase = "idle"
                self._draining = False
                self._progress = None
                self._state["last_error_code"] = ErrorCode.UPDATE_INSTALL_FAILED.value
                self._save_state()
            if not self._async_apply:
                raise ArchiveError(ErrorCode.UPDATE_INSTALL_FAILED) from None
        finally:
            temp_zip.unlink(missing_ok=True)

    def _trigger_host_upgrade(self, channel: UpdateChannel) -> dict[str, object]:
        if self._ipc_dir.is_symlink() or not self._ipc_dir.is_dir():
            raise ArchiveError(ErrorCode.UPDATE_HOST_HELPER_UNAVAILABLE)
        request_path = self._ipc_dir / "request.json"
        if request_path.is_symlink():
            raise ArchiveError(ErrorCode.UPDATE_HOST_HELPER_UNAVAILABLE)
        # Strict narrow schema: zero URLs, zero image digests, zero CLI args.
        request_doc = {
            "schema": _HOST_REQUEST_SCHEMA,
            "request_id": secrets.token_hex(16),
            "channel": channel,
            "requested_at": int(self._clock()),
        }
        atomic_write_text(
            request_path,
            json.dumps(request_doc, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            mode=0o600,
        )
        self._phase = "host_upgrading"
        self._state["last_error_code"] = None
        self._save_state()
        return self.status()

    def apply(
        self,
        *,
        version: str,
        confirm: bool,
        mode: ApplyMode = "auto",
    ) -> dict[str, object]:
        if not confirm:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        with self._lock:
            if self._phase != "idle":
                raise ArchiveError(ErrorCode.UPDATE_IN_PROGRESS)
            host_updater = self._host_updater_status()
            channel = cast(UpdateChannel, self._state["channel"])
            raw_offer = self._state.get("last_offer")
            offer = cast(dict[str, Any], raw_offer) if isinstance(raw_offer, dict) else None
            now = int(self._clock())
            expires_at = offer.get("expires_at") if offer is not None else None
            needs_refresh = (
                offer is None
                or not self._offer_matches_preference(offer, channel)
                or offer.get("version") != version
                or type(expires_at) is not int
                or expires_at <= now
                or not self._verify_offer_authenticity(offer)
            )

        if needs_refresh:
            self.check(manual=True)
            with self._lock:
                raw_offer = self._state.get("last_offer")
                offer = cast(dict[str, Any], raw_offer) if isinstance(raw_offer, dict) else None
                host_updater = self._host_updater_status()

        with self._lock:
            if self._phase != "idle":
                raise ArchiveError(ErrorCode.UPDATE_IN_PROGRESS)
            channel = cast(UpdateChannel, self._state["channel"])
            if (
                offer is None
                or not self._offer_matches_preference(offer, channel)
                or offer.get("version") != version
            ):
                raise ArchiveError(ErrorCode.UPDATE_VERSION_INVALID)
            if not self._verify_offer_authenticity(offer):
                raise ArchiveError(ErrorCode.UPDATE_SIGNATURE_INVALID)
            if parse_semver_key(version) <= parse_semver_key(self._current_version):
                raise ArchiveError(ErrorCode.UPDATE_VERSION_INVALID)
            _, offer_channel, classified_kind, _, _, _ = self._classify_offer(offer, host_updater)

            chosen: Literal["quick", "host_full"]
            if mode == "quick":
                if self._runtime.immutable_locked:
                    raise ArchiveError(ErrorCode.UPDATE_DISABLED_BY_POLICY)
                if classified_kind != "quick":
                    raise ArchiveError(ErrorCode.UPDATE_STATE_INVALID)
                chosen = "quick"
            elif mode == "host_full":
                if not bool(host_updater.get("available")):
                    raise ArchiveError(ErrorCode.UPDATE_HOST_HELPER_UNAVAILABLE)
                chosen = "host_full"
            else:
                if self._runtime.immutable_locked:
                    raise ArchiveError(ErrorCode.UPDATE_DISABLED_BY_POLICY)
                if classified_kind == "quick":
                    chosen = "quick"
                elif classified_kind == "full_host":
                    chosen = "host_full"
                else:
                    raise ArchiveError(ErrorCode.UPDATE_HOST_HELPER_UNAVAILABLE)

            if chosen == "host_full":
                # Pass the winning offer's actual source channel so preview opt-in seamlessly
                # upgrades to newer stable full-image releases even with older host_updater.py.
                return self._trigger_host_upgrade(offer_channel or channel)

            # Quick pure-code app-layer update.
            manifest_copy = json.loads(json.dumps(offer))
            if not self._async_apply:
                self._phase = "downloading"
            else:
                self._phase = "downloading"
                self._progress = _DownloadProgressTracker(version, clock=self._monotonic)
                thread = threading.Thread(
                    target=self._run_quick_apply,
                    args=(manifest_copy,),
                    name=f"chat-archive-server-update-{version}",
                    daemon=True,
                )
                self._apply_thread = thread
                thread.start()
                return self.status()

        # Synchronous path for deterministic unit tests.
        self._run_quick_apply(manifest_copy)
        return self.status()

    def rollback(self, *, confirm: bool) -> dict[str, object]:
        if not confirm:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        with self._lock:
            if self._phase != "idle":
                raise ArchiveError(ErrorCode.UPDATE_IN_PROGRESS)
            if self._runtime.immutable_locked:
                raise ArchiveError(ErrorCode.UPDATE_DISABLED_BY_POLICY)
            if self._runtime.runtime_mode != "app_layer" or self._runtime.runtime_id is None:
                raise ArchiveError(ErrorCode.UPDATE_ROLLBACK_UNAVAILABLE)
            target_version = self._previous_target_version()
            if target_version is None:
                raise ArchiveError(ErrorCode.UPDATE_ROLLBACK_UNAVAILABLE)
            blocked = self._compute_rollback_blocked_reason(target_version)
            if blocked == "schema_migrated":
                raise ArchiveError(ErrorCode.UPDATE_DISABLED_BY_POLICY)
            if blocked is not None:
                raise ArchiveError(ErrorCode.UPDATE_ROLLBACK_UNAVAILABLE)

            if target_version != self._runtime.builtin_version:
                channel_origins = [
                    require_https_origin(url) for url in self._runtime.channels.values()
                ]
                verify_installed_server_layer_dir(
                    self._layers_dir / target_version,
                    expected_version=target_version,
                    expected_runtime_id=self._runtime.runtime_id,
                    local_boot_protocol=self._runtime.boot_protocol,
                    public_keys=self._runtime.public_keys,
                    expected_channel_origins=channel_origins,
                )

            self._draining = True
            self._phase = "restarting"
            if target_version == self._runtime.builtin_version:
                self._state["active_layer"] = "builtin"
                self._state["last_healthy"] = "builtin"
            else:
                self._state["active_layer"] = target_version
            self._state["previous_layer"] = None
            self._state["staged_version"] = target_version
            self._state["last_error_code"] = None
            self._save_state(merge_supervisor_fields=False)
            self._write_restart_request(target_version=target_version, reason="rollback")
            snapshot = self.status()
        self._request_restart()
        return snapshot

    def wait_for_apply(self, timeout: float = 10.0) -> None:
        thread = self._apply_thread
        if thread is not None:
            thread.join(timeout=timeout)

    def start(self) -> None:
        with self._lock:
            if self._checker_thread is not None and self._checker_thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._explicit_wake = False
            self._checker_thread = threading.Thread(
                target=self._background_loop,
                name="chat-archive-server-update-checker",
                daemon=True,
            )
            self._checker_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thread = self._checker_thread
        if thread is not None:
            thread.join(timeout=2.0)
            self._checker_thread = None

    def _background_loop(self) -> None:
        # Delay first unattended check so cold starts make zero outbound network connections.
        if self._initial_check_delay > 0:
            deadline = self._monotonic() + self._initial_check_delay
            while not self._stop_event.is_set():
                with self._lock:
                    self._wake_event.clear()
                    if self._stop_event.is_set():
                        return
                    if self._explicit_wake:
                        self._explicit_wake = False
                        break
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    break
                self._wake_event.wait(min(remaining, _MAX_WAIT_SLICE_SECONDS))
            if self._stop_event.is_set():
                return

        max_delay = AUTO_CHECK_INTERVAL_SECONDS * 1.2
        while not self._stop_event.is_set():
            wait_seconds = _MAX_WAIT_SLICE_SECONDS
            with self._lock:
                self._wake_event.clear()
                if self._stop_event.is_set():
                    return
                self._explicit_wake = False
                auto_enabled = bool(self._state.get("auto_check_enabled", True))
                configured = bool(self._runtime.channels)
                next_at = self._state.get("next_check_at")
                now = self._clock()
                if auto_enabled and next_at is not None and float(next_at) - now > max_delay:
                    # Guard against backward wall-clock jumps stalling checks for hours.
                    self._state["next_check_at"] = int(now + max_delay)
                    next_at = self._state["next_check_at"]
                time_due = auto_enabled and configured and (next_at is None or now >= float(next_at))
                can_check = self._phase == "idle" and self._check_ticket is None
                due = time_due and can_check
                if time_due and not can_check:
                    # Avoid busy-spinning while a download, apply, or manual check is in flight.
                    wait_seconds = 5.0
                elif auto_enabled and configured and next_at is not None and not time_due:
                    wait_seconds = max(1.0, min(float(next_at) - now, _MAX_WAIT_SLICE_SECONDS))
            if due:
                try:
                    self.check(manual=False)
                except Exception:
                    logging.getLogger(__name__).debug("background update check failed", exc_info=True)
                with self._lock:
                    still_due = (
                        bool(self._state.get("auto_check_enabled", True))
                        and bool(self._runtime.channels)
                        and (
                            self._state.get("next_check_at") is None
                            or self._clock() >= float(self._state["next_check_at"])
                        )
                    )
                    re_woken = self._explicit_wake
                if not still_due or re_woken:
                    continue
                self._wake_event.wait(5.0)
                continue
            self._wake_event.wait(wait_seconds)


__all__ = [
    "AUTO_CHECK_INTERVAL_SECONDS",
    "DAILY_CHECK_INTERVAL_SECONDS",
    "DEFAULT_INITIAL_CHECK_DELAY_SECONDS",
    "DEFAULT_SNAPSHOT_HEADROOM_BYTES",
    "MAX_MANIFEST_LIFETIME_SECONDS",
    "MAX_PRE_UPGRADE_SNAPSHOTS",
    "POSTPONE_MS",
    "RECOVERY_COOLDOWN_SECONDS",
    "RESTART_EXIT_CODE",
    "CheckTrigger",
    "ServerRuntimeInfo",
    "ServerUpdateService",
    "canonical_manifest_bytes",
    "verify_and_extract_server_layer",
    "verify_installed_server_layer_dir",
]
