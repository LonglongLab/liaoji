"""Opt-in Linux host systemd updater helper for full Docker image upgrades (PSU-2.307).

Security boundary:
- Triggered on the host by ``liaoji-updater.path`` (or optional ``liaoji-updater.timer``).
- Treats ``updater-ipc/request.json`` from the container as strictly UNTRUSTED input:
  ONLY reads ``channel`` (must be ``"stable"`` or ``"preview"``) and ``request_id``;
  NEVER reads any URL, image reference, path, or CLI argument from the container!
- Independently fetches official signed ``server/deployment/<channel>.json`` over HTTPS
  (no redirects), verifies dual-slot Ed25519 signature + freshness + monotonic high-water,
  executes ``installer.py --upgrade``, verifies HTTPS health, and automatically rolls back
  ``.env.previous`` on failure.
- Enforces exclusive file locking and a 60-second cooldown to prevent IPC spam/DoS.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

COOLDOWN_SECONDS = 60
MAX_REQUEST_BYTES = 4096
MAX_MANIFEST_BYTES = 131_072
MAX_MANIFEST_LIFETIME_SECONDS = 90 * 86_400

REQUEST_SCHEMA = "chat-archive.host-updater-request.v1"
CAPABILITIES_SCHEMA = "chat-archive.host-updater-capabilities.v1"
STATUS_SCHEMA = "chat-archive.host-updater-status.v1"
DEPLOYMENT_SCHEMA = "chat-archive.server-deployment.v1"

OFFICIAL_DEPLOYMENT_CHANNELS: dict[str, str] = {
    "stable": "https://dl.liaoji.gcdev.dev/server/deployment/stable.json",
    "preview": "https://dl.liaoji.gcdev.dev/server/deployment/preview.json",
}
TRUSTED_PUBLIC_KEYS: tuple[str, str] = (
    "kgc+J7yPD7HEWLQOOXD0oRy31ahsEDPGQPM+I9r+9VM=",
    "uxhH4JVI7eoJ6gGJ6dsvXEytuxohm8C6FQnELf4viF8=",
)

_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}\Z")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?\Z")
_SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")


def _parse_semver_key(value: str) -> tuple[tuple[int, int, int], int, tuple[tuple[int, int | str], ...]]:
    match = _SEMVER_RE.fullmatch(value)
    if match is None:
        raise HostUpdaterError("MANIFEST_INVALID", "manifest version invalid")
    prerelease = match[4]
    identifiers: list[tuple[int, int | str]] = []
    if prerelease:
        for identifier in prerelease.split("."):
            if identifier.isdigit():
                identifiers.append((0, int(identifier)))
            else:
                identifiers.append((1, identifier))
    return (int(match[1]), int(match[2]), int(match[3])), int(prerelease is None), tuple(identifiers)

# Pure-stdlib RFC 8032 Ed25519 verifier.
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


class HostUpdaterError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise HostUpdaterError("REDIRECT_REJECTED", "official manifest download redirected")


def _default_fetch(url: str, max_bytes: int) -> bytes:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise HostUpdaterError("URL_INVALID", "HTTPS URL required")
    opener = urllib.request.build_opener(_NoRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "Liaoji-Host-Updater/1"})
    try:
        with opener.open(req, timeout=30) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise HostUpdaterError("NOT_FOUND", "official deployment manifest not published") from None
        raise HostUpdaterError("NETWORK_ERROR", "failed to fetch official deployment manifest") from None
    except (urllib.error.URLError, OSError):
        raise HostUpdaterError("NETWORK_ERROR", "failed to fetch official deployment manifest") from None
    if len(data) > max_bytes:
        raise HostUpdaterError("MANIFEST_TOO_LARGE", "manifest exceeds maximum size")
    return data


def _atomic_write_json(path: Path, doc: Mapping[str, Any], *, mode: int = 0o644) -> None:
    if path.is_symlink():
        raise HostUpdaterError("SYMLINK_REJECTED", f"refusing to write symlink: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dict(doc), ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            tmp = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
            fchmod = getattr(os, "fchmod", None)
            if callable(fchmod):
                try:
                    fchmod(handle.fileno(), mode)
                except OSError:
                    pass
        os.replace(tmp, path)
    except BaseException:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def parse_ipc_request(raw: bytes) -> tuple[str, str, int]:
    """Parse strict IPC request; reject any injected URL/image/CLI keys."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise HostUpdaterError("IPC_REQUEST_INVALID", "request exceeds size limit")
    try:
        parsed: object = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise HostUpdaterError("IPC_REQUEST_INVALID", "request is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise HostUpdaterError("IPC_REQUEST_INVALID", "request must be a JSON object")
    doc = cast(dict[str, Any], parsed)
    allowed_keys = {"schema", "request_id", "channel", "requested_at"}
    if set(doc) != allowed_keys:
        raise HostUpdaterError("IPC_REQUEST_INVALID", "unexpected or missing keys in IPC request")
    if doc["schema"] != REQUEST_SCHEMA:
        raise HostUpdaterError("IPC_REQUEST_INVALID", "unexpected IPC request schema")
    request_id = doc["request_id"]
    channel = doc["channel"]
    requested_at = doc["requested_at"]
    if (
        not isinstance(request_id, str)
        or _REQUEST_ID_RE.fullmatch(request_id) is None
        or channel not in OFFICIAL_DEPLOYMENT_CHANNELS
        or type(requested_at) is not int
        or requested_at <= 0
    ):
        raise HostUpdaterError("IPC_REQUEST_INVALID", "invalid IPC request fields")
    return request_id, str(channel), requested_at


def _read_bounded_ipc_request(req_path: Path) -> bytes | None:
    """Safely open and read request.json without following symlinks, FIFOs, or unbounded files."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(req_path), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if req_path.is_symlink() or exc.errno == errno.ELOOP:
            raise HostUpdaterError("SYMLINK_REJECTED", "request.json cannot be a symlink") from None
        raise HostUpdaterError("IPC_REQUEST_INVALID", "failed to open IPC request") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise HostUpdaterError("IPC_REQUEST_INVALID", "request.json must be a regular file")
        if st.st_size > MAX_REQUEST_BYTES:
            raise HostUpdaterError("IPC_REQUEST_INVALID", "request exceeds size limit")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, MAX_REQUEST_BYTES + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_REQUEST_BYTES:
                raise HostUpdaterError("IPC_REQUEST_INVALID", "request exceeds size limit")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _inferred_channel_from_url(url: str) -> str | None:
    path = urlsplit(url).path.rstrip("/")
    if path.endswith("/stable.json"):
        return "stable"
    if path.endswith("/preview.json"):
        return "preview"
    return None


def verify_signed_deployment_manifest(
    raw: bytes,
    *,
    expected_url: str,
    public_keys: Sequence[str],
    now: int,
    expected_channel: str | None = None,
    previous_revision: int | None = None,
    previous_published_at: int | None = None,
    previous_digest: str | None = None,
    previous_version: str | None = None,
) -> dict[str, Any]:
    try:
        parsed: object = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise HostUpdaterError("MANIFEST_INVALID", "manifest is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise HostUpdaterError("MANIFEST_INVALID", "manifest root must be an object")
    doc = cast(dict[str, Any], parsed)
    if doc.get("schema") != DEPLOYMENT_SCHEMA or doc.get("platform") != "linux/amd64":
        raise HostUpdaterError("MANIFEST_INVALID", "manifest schema or platform mismatch")
    resolved_channel = expected_channel or _inferred_channel_from_url(expected_url)
    raw_channel = doc.get("channel")
    if raw_channel is not None:
        if not isinstance(raw_channel, str) or raw_channel not in OFFICIAL_DEPLOYMENT_CHANNELS:
            raise HostUpdaterError("MANIFEST_INVALID", "manifest channel invalid")
        if resolved_channel is not None and raw_channel != resolved_channel:
            raise HostUpdaterError("MANIFEST_INVALID", "manifest channel mismatch")
    version = doc.get("version")
    if not isinstance(version, str) or _VERSION_RE.fullmatch(version) is None:
        raise HostUpdaterError("MANIFEST_INVALID", "manifest version invalid")
    images = doc.get("images")
    if (
        not isinstance(images, dict)
        or set(cast(dict[str, Any], images)) != {"runtime", "data-init", "caddy"}
        or not all(
            isinstance(ref, str) and _IMAGE_RE.fullmatch(ref) is not None
            for ref in cast(dict[str, Any], images).values()
        )
    ):
        raise HostUpdaterError("MANIFEST_INVALID", "manifest image digests invalid")
    bundle = doc.get("bundle")
    if not isinstance(bundle, dict):
        raise HostUpdaterError("MANIFEST_INVALID", "manifest bundle missing")
    bundle_dict = cast(dict[str, Any], bundle)
    src = urlsplit(expected_url)
    dst = urlsplit(str(bundle_dict.get("url", "")))
    if (
        dst.scheme != "https"
        or dst.username is not None
        or dst.password is not None
        or dst.query
        or dst.fragment
        or (src.hostname, src.port) != (dst.hostname, dst.port)
        or type(bundle_dict.get("size")) is not int
        or not 1 <= int(bundle_dict["size"]) <= 2 * 1024 * 1024
        or not isinstance(bundle_dict.get("sha256"), str)
        or _SHA256_RE.fullmatch(bundle_dict["sha256"]) is None
    ):
        raise HostUpdaterError("MANIFEST_INVALID", "manifest bundle metadata invalid")

    sig_raw = doc.get("signature")
    revision = doc.get("manifest_revision")
    published_at = doc.get("published_at")
    expires_at = doc.get("expires_at")
    if (
        not isinstance(sig_raw, str)
        or type(revision) is not int
        or revision < 1
        or type(published_at) is not int
        or published_at < 1
        or type(expires_at) is not int
        or not published_at < expires_at <= published_at + MAX_MANIFEST_LIFETIME_SECONDS
    ):
        raise HostUpdaterError("SIGNATURE_MISSING", "deployment manifest lacks valid signature metadata")

    try:
        signature = base64.b64decode(sig_raw.encode("ascii"), validate=True)
        decoded_keys = [base64.b64decode(k.encode("ascii"), validate=True) for k in public_keys]
    except (UnicodeError, binascii.Error):
        raise HostUpdaterError("SIGNATURE_INVALID", "malformed signature or public key") from None
    if len(signature) != 64 or not decoded_keys:
        raise HostUpdaterError("SIGNATURE_INVALID", "invalid signature length")

    canonical = json.dumps(
        {k: v for k, v in doc.items() if k != "signature"},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")
    if not any(verify_ed25519_stdlib(key, canonical, signature) for key in decoded_keys):
        raise HostUpdaterError("SIGNATURE_INVALID", "Ed25519 signature verification failed")

    floor = previous_published_at or 0
    if now < max(floor, published_at):
        raise HostUpdaterError("CLOCK_SKEW", "manifest published_at is in the future")
    if now >= expires_at:
        raise HostUpdaterError("MANIFEST_STALE", "manifest has expired")
    if previous_revision is not None and revision < previous_revision:
        raise HostUpdaterError("MANIFEST_REPLAY", "manifest revision rolled back")
    manifest_digest = hashlib.sha256(canonical).hexdigest()
    if (
        previous_revision is not None
        and revision == previous_revision
        and previous_digest is not None
        and manifest_digest != previous_digest
    ):
        raise HostUpdaterError("MANIFEST_REPLAY", "manifest revision digest collision")
    if (
        previous_version is not None
        and _SEMVER_RE.fullmatch(previous_version) is not None
        and _parse_semver_key(version) < _parse_semver_key(previous_version)
    ):
        raise HostUpdaterError("MANIFEST_REPLAY", "manifest version rolled back")

    return doc


def _default_run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=600)


class HostUpdater:
    """Host-side privileged executor isolated from the container."""

    def __init__(
        self,
        install_dir: Path,
        *,
        channels: Mapping[str, str] | None = None,
        public_keys: Sequence[str] | None = None,
        fetch_fn: Callable[[str, int], bytes] = _default_fetch,
        run_fn: Callable[[list[str], Path], subprocess.CompletedProcess[str]] = _default_run,
        clock_fn: Callable[[], float] = time.time,
        cooldown_seconds: int = COOLDOWN_SECONDS,
    ) -> None:
        self.install_dir = install_dir.absolute()
        if self.install_dir.is_symlink():
            raise HostUpdaterError("SYMLINK_REJECTED", "install_dir cannot be a symlink")
        self.ipc_dir = self.install_dir / "updater-ipc"
        self.state_path = self.install_dir / ".host-updater-state.json"
        self.lock_path = self.install_dir / ".host-updater.lock"
        self.channels = dict(OFFICIAL_DEPLOYMENT_CHANNELS if channels is None else channels)
        self.public_keys = tuple(TRUSTED_PUBLIC_KEYS if public_keys is None else public_keys)
        self._fetch = fetch_fn
        self._run = run_fn
        self._clock = clock_fn
        self._cooldown = cooldown_seconds

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file() or self.state_path.is_symlink():
            return {}
        try:
            raw: object = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {}
        return cast(dict[str, Any], raw) if isinstance(raw, dict) else {}

    def _save_state(self, state: Mapping[str, Any]) -> None:
        _atomic_write_json(self.state_path, state, mode=0o600)

    def _write_status(
        self,
        state: str,
        *,
        target_version: str | None = None,
        last_error_code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        doc: dict[str, object] = {
            "schema": STATUS_SCHEMA,
            "state": state,
            "target_version": target_version,
            "last_error_code": last_error_code,
            "request_id": request_id,
            "updated_at": int(self._clock()),
        }
        _atomic_write_json(self.ipc_dir / "status.json", doc, mode=0o644)

    _ROLLBACK_FILES = (
        "compose.yaml",
        "Caddyfile",
        ".env.example",
        "README.md",
        "initialize-api-data.sh",
        "install.sh",
        "liaoji-install.sh",
        "images.json",
        "host_updater.py",
        "liaoji-updater.path",
        "liaoji-updater.service",
        "liaoji-updater.timer",
        "deployment-release.json",
    )

    @staticmethod
    def _atomic_write_bytes(path: Path, payload: bytes, *, mode: int) -> None:
        if path.is_symlink():
            raise HostUpdaterError("SYMLINK_REJECTED", f"refusing to write symlink: {path.name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=path.parent,
                prefix=f".{path.name}.",
                delete=False,
            ) as handle:
                tmp = Path(handle.name)
                fchmod = getattr(os, "fchmod", None)
                if callable(fchmod):
                    try:
                        fchmod(handle.fileno(), mode)
                    except OSError:
                        pass
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def _snapshot_upgrade_files(self) -> dict[str, bytes | None]:
        snapshot: dict[str, bytes | None] = {}
        for name in self._ROLLBACK_FILES:
            path = self.install_dir / name
            if path.is_symlink():
                continue
            if path.is_file():
                try:
                    snapshot[name] = path.read_bytes()
                except OSError:
                    pass
            else:
                snapshot[name] = None
        return snapshot

    def _restore_upgrade_files(self, file_snapshot: Mapping[str, bytes | None] | None) -> bool:
        if not file_snapshot:
            return False
        runtime_files_restored = False
        for name, payload in file_snapshot.items():
            path = self.install_dir / name
            if path.is_symlink():
                continue
            try:
                if payload is None:
                    if path.exists():
                        path.unlink(missing_ok=True)
                        if name in {"compose.yaml", "Caddyfile"}:
                            runtime_files_restored = True
                elif not path.is_file() or path.read_bytes() != payload:
                    mode = 0o755 if name.endswith(".sh") else 0o644
                    self._atomic_write_bytes(path, payload, mode=mode)
                    if name in {"compose.yaml", "Caddyfile"}:
                        runtime_files_restored = True
            except (OSError, HostUpdaterError):
                pass
        return runtime_files_restored

    def _rollback_env(
        self,
        file_snapshot: Mapping[str, bytes | None] | None = None,
        *,
        env_before: bytes | None = None,
    ) -> None:
        runtime_files_restored = self._restore_upgrade_files(file_snapshot)
        env_file = self.install_dir / ".env"
        backup_file = self.install_dir / ".env.previous"
        env_restored = False
        try:
            if backup_file.is_file() and not backup_file.is_symlink() and not env_file.is_symlink():
                backup_bytes = backup_file.read_bytes()
                if not env_file.is_file() or env_file.read_bytes() != backup_bytes:
                    self._atomic_write_bytes(env_file, backup_bytes, mode=0o600)
                    env_restored = True
            elif (
                env_before is not None
                and not env_file.is_symlink()
                and (not env_file.is_file() or env_file.read_bytes() != env_before)
            ):
                self._atomic_write_bytes(env_file, env_before, mode=0o600)
                env_restored = True
        except (OSError, HostUpdaterError):
            pass
        if env_restored or runtime_files_restored:
            try:
                self._run(
                    [
                        "docker",
                        "compose",
                        "-f",
                        str(self.install_dir / "compose.yaml"),
                        "--env-file",
                        str(env_file),
                        "up",
                        "-d",
                        "--wait",
                        "api",
                        "caddy",
                    ],
                    self.install_dir,
                )
            except (subprocess.TimeoutExpired, OSError):
                pass

    def _acquire_lock(self) -> Any:
        if self.lock_path.is_symlink():
            raise HostUpdaterError("SYMLINK_REJECTED", "lock file cannot be a symlink")
        handle = self.lock_path.open("a", encoding="utf-8")
        try:
            import fcntl

            fcntl_mod: Any = fcntl
            fcntl_mod.flock(handle, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        except ImportError:
            pass
        except OSError:
            handle.close()
            raise HostUpdaterError("LOCKED", "another host updater run is already active") from None
        return handle

    def process_once(self, *, timer_channel: str | None = None) -> int:
        if self.ipc_dir.is_symlink():
            raise HostUpdaterError("SYMLINK_REJECTED", "updater-ipc cannot be a symlink")
        self.ipc_dir.mkdir(parents=True, exist_ok=True)
        lock = self._acquire_lock()
        request_id: str | None = None
        target_version: str | None = None
        try:
            now = int(self._clock())
            state = self._load_state()
            last_run_at = int(state.get("last_run_at", 0) or 0)

            if timer_channel is not None:
                if timer_channel not in self.channels:
                    raise HostUpdaterError("CHANNEL_INVALID", "invalid timer channel")
                channel = timer_channel
                request_id = f"timer-{now}"
            else:
                req_path = self.ipc_dir / "request.json"
                if req_path.is_symlink():
                    raise HostUpdaterError("SYMLINK_REJECTED", "request.json cannot be a symlink")
                raw_request = _read_bounded_ipc_request(req_path)
                if raw_request is None:
                    return 0
                # Always remove consumed request file immediately to avoid re-trigger loops.
                req_path.unlink(missing_ok=True)
                request_id, channel, _requested_at = parse_ipc_request(raw_request)

            if last_run_at and (now - last_run_at) < self._cooldown:
                self._write_status(
                    "failed",
                    last_error_code="COOLDOWN_ACTIVE",
                    request_id=request_id,
                )
                return 2

            state["last_run_at"] = now
            self._save_state(state)
            self._write_status("checking", request_id=request_id)

            ledger = cast(dict[str, Any], state.setdefault("channel_ledger", {}))
            channels_to_check = (
                ("stable", "preview")
                if channel == "preview" and "stable" in self.channels
                else (channel,)
            )
            verified_candidates: list[tuple[str, str, dict[str, Any]]] = []
            fetch_errors: list[HostUpdaterError] = []
            for ch in channels_to_check:
                candidate_url = self.channels[ch]
                prev = cast(dict[str, Any], ledger.get(ch, {}))
                prev_rev = prev.get("revision") if type(prev.get("revision")) is int else None
                prev_pub = prev.get("published_at") if type(prev.get("published_at")) is int else None
                prev_digest = prev.get("digest") if isinstance(prev.get("digest"), str) else None
                prev_ver = prev.get("version") if isinstance(prev.get("version"), str) else None
                try:
                    raw_manifest = self._fetch(candidate_url, MAX_MANIFEST_BYTES)
                    candidate_manifest = verify_signed_deployment_manifest(
                        raw_manifest,
                        expected_url=candidate_url,
                        public_keys=self.public_keys,
                        now=now,
                        expected_channel=ch,
                        previous_revision=prev_rev,
                        previous_published_at=prev_pub,
                        previous_digest=prev_digest,
                        previous_version=prev_ver,
                    )
                    verified_candidates.append((ch, candidate_url, candidate_manifest))
                except urllib.error.HTTPError as exc:
                    if exc.code == 404 and prev_rev is None:
                        continue
                    fetch_errors.append(
                        HostUpdaterError("NETWORK_ERROR", "failed to fetch official deployment manifest")
                    )
                except (urllib.error.URLError, OSError):
                    fetch_errors.append(
                        HostUpdaterError("NETWORK_ERROR", "failed to fetch official deployment manifest")
                    )
                except HostUpdaterError as exc:
                    if exc.code == "NOT_FOUND" and prev_rev is None:
                        continue
                    fetch_errors.append(exc)

            error_severity = {
                "SIGNATURE_INVALID": 6,
                "SIGNATURE_MISSING": 5,
                "MANIFEST_REPLAY": 5,
                "MANIFEST_INVALID": 4,
                "CLOCK_SKEW": 3,
                "MANIFEST_STALE": 2,
                "NETWORK_ERROR": 1,
            }

            if not verified_candidates:
                if fetch_errors:
                    raise max(fetch_errors, key=lambda err: error_severity.get(err.code, 0))
                raise HostUpdaterError("CHANNEL_UNPUBLISHED", "official deployment manifest not published")

            _winning_channel, manifest_url, manifest = max(
                verified_candidates,
                key=lambda item: (_parse_semver_key(str(item[2]["version"])), item[0] == "stable"),
            )
            target_version = str(manifest["version"])
            last_succeeded = state.get("last_succeeded_version")
            if isinstance(last_succeeded, str) and _SEMVER_RE.fullmatch(last_succeeded) is not None:
                target_key = _parse_semver_key(target_version)
                last_key = _parse_semver_key(last_succeeded)
                if fetch_errors and target_key <= last_key:
                    raise max(fetch_errors, key=lambda err: error_severity.get(err.code, 0))
                if target_key < last_key:
                    self._write_status("idle", target_version=last_succeeded, request_id=request_id)
                    return 0
            self._write_status("pulling", target_version=target_version, request_id=request_id)

            installer_script = self.install_dir / "install.sh"
            installer_py = self.install_dir / "installer.py"
            if installer_py.is_file() and not installer_py.is_symlink():
                cmd = [
                    sys.executable,
                    str(installer_py),
                    "--install-dir",
                    str(self.install_dir),
                    "--upgrade",
                    "--manifest-url",
                    manifest_url,
                ]
            elif installer_script.is_file() and not installer_script.is_symlink():
                cmd = [
                    "sh",
                    str(installer_script),
                    "--install-dir",
                    str(self.install_dir),
                    "--upgrade",
                    "--manifest-url",
                    manifest_url,
                ]
            else:
                raise HostUpdaterError("INSTALLER_MISSING", "installer entry missing in install_dir")

            env_before = (
                (self.install_dir / ".env").read_bytes()
                if (self.install_dir / ".env").is_file()
                else None
            )
            file_snapshot = self._snapshot_upgrade_files()
            self._write_status("restarting", target_version=target_version, request_id=request_id)
            try:
                result = self._run(cmd, self.install_dir)
            except subprocess.TimeoutExpired:
                self._rollback_env(file_snapshot, env_before=env_before)
                self._write_status(
                    "failed",
                    target_version=target_version,
                    last_error_code="UPGRADE_COMMAND_TIMEOUT",
                    request_id=request_id,
                )
                return 2
            except OSError:
                self._rollback_env(file_snapshot, env_before=env_before)
                self._write_status(
                    "failed",
                    target_version=target_version,
                    last_error_code="UPGRADE_COMMAND_FAILED",
                    request_id=request_id,
                )
                return 2
            if result.returncode != 0:
                self._rollback_env(file_snapshot, env_before=env_before)
                self._write_status(
                    "failed",
                    target_version=target_version,
                    last_error_code="UPGRADE_COMMAND_FAILED",
                    request_id=request_id,
                )
                return 2

            for verified_ch, _verified_url, verified_manifest in verified_candidates:
                canonical_bytes = json.dumps(
                    {k: v for k, v in verified_manifest.items() if k != "signature"},
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("ascii")
                ledger[verified_ch] = {
                    "revision": int(verified_manifest["manifest_revision"]),
                    "published_at": int(verified_manifest["published_at"]),
                    "version": str(verified_manifest["version"]),
                    "digest": hashlib.sha256(canonical_bytes).hexdigest(),
                }
            state["last_succeeded_version"] = target_version
            self._save_state(state)
            self._write_status("succeeded", target_version=target_version, request_id=request_id)
            return 0
        except HostUpdaterError as exc:
            self._write_status(
                "failed",
                target_version=target_version,
                last_error_code=exc.code,
                request_id=request_id,
            )
            return 2
        finally:
            lock.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="聊记宿主机受限镜像升级助手（PSU-2.307）")
    parser.add_argument("--install-dir", type=Path, default=Path("/opt/liaoji-server"))
    parser.add_argument(
        "--timer-channel",
        choices=("stable", "preview"),
        default=None,
        help="定时无人值守模式：直接检查并应用指定官方渠道（默认关闭）",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    updater = HostUpdater(args.install_dir)
    return updater.process_once(timer_channel=args.timer_channel)


if __name__ == "__main__":
    raise SystemExit(main())
