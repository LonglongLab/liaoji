"""Shared pure-Python server update manifest verification and RFC 8032 Ed25519 verifier (PSU-2.307).

This module has zero imports from ``chat_archive.local`` or ``chat_archive.server``
so both desktop (checking remote server version drift) and self-hosted server
(verifying signed manifests and layers) share one authoritative implementation
without altering the desktop ``chat_archive_boot`` runtime fingerprint.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast
from urllib.parse import urlsplit

SERVER_UPDATE_SCHEMA: Final = "chat-archive.server-update.v2"
SERVER_DEPLOYMENT_SCHEMA: Final = "chat-archive.server-deployment.v1"
SERVER_PLATFORM: Final = "linux-amd64-server"
SERVER_BOOT_PROTOCOL: Final = 1
MAX_SERVER_MANIFEST_BYTES: Final = 64 * 1024
MAX_SERVER_LAYER_PACKAGE_BYTES: Final = 128 * 1024 * 1024
MAX_SERVER_LAYER_UNPACKED_BYTES: Final = 256 * 1024 * 1024
MAX_SERVER_LAYER_FILES: Final = 10_000
MAX_MANIFEST_LIFETIME_SECONDS: Final = 90 * 86400
DEFAULT_UPGRADE_COMMAND: Final = "cd /opt/liaoji-server && sudo sh ./install.sh --upgrade"

# Dual-slot Ed25519 trust root (reuses the project's existing offline key pair slots,
# supporting seamless future key rotation or splitting to a dedicated server key).
DEFAULT_SERVER_UPDATE_PUBLIC_KEYS: Final[tuple[str, str]] = (
    "kgc+J7yPD7HEWLQOOXD0oRy31ahsEDPGQPM+I9r+9VM=",
    "uxhH4JVI7eoJ6gGJ6dsvXEytuxohm8C6FQnELf4viF8=",
)
DEFAULT_SERVER_UPDATE_CHANNELS: Final[dict[str, str]] = {
    "stable": "https://dl.liaoji.gcdev.dev/server/v2/stable.json",
    "preview": "https://dl.liaoji.gcdev.dev/server/v2/preview.json",
}
DEFAULT_SERVER_DEPLOYMENT_CHANNELS: Final[dict[str, str]] = {
    "stable": "https://dl.liaoji.gcdev.dev/server/deployment/stable.json",
    "preview": "https://dl.liaoji.gcdev.dev/server/deployment/preview.json",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_IMAGE_DIGEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}\Z")
_SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)

# RFC 8032 Ed25519 constants for zero-dependency verification (shared by bare-host installer).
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
    """RFC 8032 Ed25519 signature verification using Python stdlib only."""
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


class ServerManifestError(ValueError):
    """Structured failure code for server update manifest verification."""


def canonical_manifest_bytes(document: Mapping[str, Any]) -> bytes:
    return json.dumps(
        {k: v for k, v in document.items() if k != "signature"},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")


def parse_semver_key(value: str) -> tuple[tuple[int, int, int], int, tuple[tuple[int, int | str], ...]]:
    match = _SEMVER_RE.fullmatch(value)
    if match is None:
        raise ValueError("version_invalid")
    prerelease = match[4]
    identifiers: list[tuple[int, int | str]] = []
    if prerelease:
        for identifier in prerelease.split("."):
            if identifier.isdigit():
                if len(identifier) > 1 and identifier.startswith("0"):
                    raise ValueError("version_invalid")
                identifiers.append((0, int(identifier)))
            else:
                identifiers.append((1, identifier))
    return (int(match[1]), int(match[2]), int(match[3])), int(prerelease is None), tuple(identifiers)


def require_release_version(value: Any) -> str:
    if not isinstance(value, str) or "-" in value or "+" in value:
        raise ValueError("release_version_invalid")
    parse_semver_key(value)
    return value


def require_https_origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("url_invalid") from None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
        or parts.query
        or any(ord(char) <= 32 or char == "\\" for char in url)
    ):
        raise ValueError("url_invalid")
    return parts.scheme, parts.hostname.lower(), port or 443


def decode_public_keys(encoded_keys: Sequence[object]) -> list[bytes]:
    keys: list[bytes] = []
    for raw in encoded_keys:
        if not isinstance(raw, str):
            raise ValueError("public_key_invalid")
        try:
            decoded = base64.b64decode(raw.encode("ascii"), validate=True)
        except (UnicodeError, binascii.Error):
            raise ValueError("public_key_invalid") from None
        if len(decoded) != 32:
            raise ValueError("public_key_invalid")
        keys.append(decoded)
    if not keys:
        raise ValueError("public_key_invalid")
    return keys


def verify_manifest_signature(document: Mapping[str, Any], public_keys: Sequence[bytes]) -> None:
    sig_raw = document.get("signature")
    if not isinstance(sig_raw, str) or not public_keys:
        raise ServerManifestError("signature_invalid")
    try:
        signature = base64.b64decode(sig_raw.encode("ascii"), validate=True)
    except (UnicodeError, binascii.Error):
        raise ServerManifestError("signature_invalid") from None
    if len(signature) != 64:
        raise ServerManifestError("signature_invalid")
    payload = canonical_manifest_bytes(document)
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        for key in public_keys:
            if verify_ed25519_stdlib(key, payload, signature):
                return
        raise ServerManifestError("signature_invalid") from None
    for key in public_keys:
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(signature, payload)
            return
        except (InvalidSignature, ValueError):
            continue
    raise ServerManifestError("signature_invalid")


def _require_int(value: Any, minimum: int, maximum: int = 2**63 - 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("integer_invalid")
    return value


def _require_sha256(value: Any) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError("digest_invalid")
    return value


def _require_schema_map(value: Any) -> dict[str, int]:
    if not isinstance(value, dict) or not value:
        raise ValueError("schema_map_invalid")
    raw = cast(dict[object, object], value)
    result: dict[str, int] = {}
    for key, ver in raw.items():
        if not isinstance(key, str) or not key or len(key) > 64:
            raise ValueError("schema_map_invalid")
        result[key] = _require_int(ver, 1, 65535)
    return result


def check_manifest_freshness(
    document: Mapping[str, Any],
    *,
    now: int,
    published_floor: int = 0,
) -> None:
    published_at = _require_int(document.get("published_at"), 1)
    expires_at = _require_int(document.get("expires_at"), published_at + 1)
    if now < max(published_floor, published_at):
        raise ServerManifestError("clock_skew")
    if now >= expires_at:
        raise ServerManifestError("stale")


def validate_server_update_manifest(
    document: Mapping[str, Any],
    *,
    channel: str,
    url: str,
) -> dict[str, Any]:
    required_keys = {
        "schema_version",
        "channel",
        "manifest_revision",
        "version",
        "published_at",
        "expires_at",
        "layer",
        "deployment",
        "signature",
    }
    optional_keys = {"release_notes_summary", "source_url"}
    keys = set(document)
    if not required_keys <= keys or not keys <= (required_keys | optional_keys):
        raise ValueError("fields_invalid")
    if document["schema_version"] != SERVER_UPDATE_SCHEMA:
        raise ValueError("schema_invalid")
    if channel not in {"stable", "preview"} or document["channel"] != channel:
        raise ValueError("channel_invalid")
    _require_int(document["manifest_revision"], 1)
    require_release_version(document["version"])
    published = _require_int(document["published_at"], 1)
    _require_int(document["expires_at"], published + 1, published + MAX_MANIFEST_LIFETIME_SECONDS)
    expected_origin = require_https_origin(url)

    def _same_source(candidate: Any) -> str:
        if not isinstance(candidate, str) or require_https_origin(candidate) != expected_origin:
            raise ValueError("origin_invalid")
        return candidate

    summary = document.get("release_notes_summary")
    if summary is not None and (not isinstance(summary, str) or len(summary) > 500):
        raise ValueError("summary_invalid")
    source_url = document.get("source_url")
    if source_url is not None:
        if not isinstance(source_url, str) or len(source_url) > 512:
            raise ValueError("source_url_invalid")
        require_https_origin(source_url)

    raw_layer = document["layer"]
    if not isinstance(raw_layer, dict):
        raise ValueError("layer_invalid")
    layer = cast(dict[str, Any], raw_layer)
    if set(layer) != {
        "url",
        "sha256",
        "size",
        "unpacked_size",
        "file_count",
        "runtime_ids",
        "min_boot_protocol",
        "schema_max_versions",
    }:
        raise ValueError("layer_fields_invalid")
    _same_source(layer["url"])
    _require_sha256(layer["sha256"])
    _require_int(layer["size"], 1, MAX_SERVER_LAYER_PACKAGE_BYTES)
    _require_int(layer["unpacked_size"], 1, MAX_SERVER_LAYER_UNPACKED_BYTES)
    _require_int(layer["file_count"], 1, MAX_SERVER_LAYER_FILES)
    _require_int(layer["min_boot_protocol"], 1)
    _require_schema_map(layer["schema_max_versions"])
    raw_runtimes = layer["runtime_ids"]
    if not isinstance(raw_runtimes, dict):
        raise ValueError("runtime_ids_invalid")
    runtimes = cast(dict[object, object], raw_runtimes)
    if set(runtimes) != {SERVER_PLATFORM}:
        raise ValueError("runtime_ids_invalid")
    _require_sha256(runtimes[SERVER_PLATFORM])

    raw_deployment = document["deployment"]
    if not isinstance(raw_deployment, dict):
        raise ValueError("deployment_invalid")
    deployment = cast(dict[str, Any], raw_deployment)
    if set(deployment) != {"url", "sha256", "size", "images"}:
        raise ValueError("deployment_fields_invalid")
    _same_source(deployment["url"])
    _require_sha256(deployment["sha256"])
    _require_int(deployment["size"], 1, 2 * 1024 * 1024)
    raw_images = deployment["images"]
    if not isinstance(raw_images, dict):
        raise ValueError("images_invalid")
    images = cast(dict[object, object], raw_images)
    if set(images) != {"runtime", "data-init", "caddy"}:
        raise ValueError("images_invalid")
    for ref in images.values():
        if not isinstance(ref, str) or _IMAGE_DIGEST_RE.fullmatch(ref) is None:
            raise ValueError("images_invalid")
    return dict(document)


@dataclass(frozen=True)
class VerifiedChannelLedgerEntry:
    revision: int
    digest: str
    version: str
    published_at: int


def verify_server_update_manifest_bytes(
    payload: bytes,
    *,
    public_keys: Sequence[bytes],
    channel: str,
    url: str,
    now: int,
    previous: VerifiedChannelLedgerEntry | None = None,
    published_floor: int = 0,
) -> tuple[dict[str, Any], VerifiedChannelLedgerEntry]:
    if len(payload) > MAX_SERVER_MANIFEST_BYTES:
        raise ServerManifestError("manifest_size")
    try:
        raw: object = json.loads(payload.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("manifest_root")
        document = validate_server_update_manifest(cast(dict[str, Any], raw), channel=channel, url=url)
    except ServerManifestError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, KeyError, TypeError):
        raise ServerManifestError("manifest_invalid") from None

    verify_manifest_signature(document, public_keys)
    identity = hashlib.sha256(canonical_manifest_bytes(document)).hexdigest()
    floor = max(published_floor, previous.published_at if previous is not None else 0)
    check_manifest_freshness(document, now=now, published_floor=floor)

    revision = cast(int, document["manifest_revision"])
    version = cast(str, document["version"])
    if previous is not None:
        if revision < previous.revision:
            raise ServerManifestError("replay")
        if revision == previous.revision and identity != previous.digest:
            raise ServerManifestError("revision_collision")
        if parse_semver_key(version) < parse_semver_key(previous.version):
            raise ServerManifestError("downgrade")

    next_entry = VerifiedChannelLedgerEntry(
        revision=revision,
        digest=identity,
        version=version,
        published_at=max(floor, cast(int, document["published_at"])),
    )
    return document, next_entry


def validate_signed_deployment_manifest(
    document: Mapping[str, Any],
    *,
    url: str,
    public_keys: Sequence[bytes],
    now: int,
    require_signature: bool = True,
    previous: VerifiedChannelLedgerEntry | None = None,
) -> tuple[dict[str, Any], VerifiedChannelLedgerEntry | None]:
    """Validate ``chat-archive.server-deployment.v1`` with Ed25519 signing support."""
    if document.get("schema") != SERVER_DEPLOYMENT_SCHEMA:
        raise ServerManifestError("schema_invalid")
    if document.get("platform") != "linux/amd64":
        raise ServerManifestError("platform_invalid")
    try:
        version = require_release_version(document.get("version"))
        raw_images = document["images"]
        if not isinstance(raw_images, dict):
            raise ValueError("images_invalid")
        images = cast(dict[object, object], raw_images)
        if set(images) != {"runtime", "data-init", "caddy"}:
            raise ValueError("images_invalid")
        if not all(isinstance(v, str) and _IMAGE_DIGEST_RE.fullmatch(v) for v in images.values()):
            raise ValueError("images_invalid")
        raw_bundle = document["bundle"]
        if not isinstance(raw_bundle, dict):
            raise ValueError("bundle_invalid")
        bundle = cast(dict[str, Any], raw_bundle)
        if require_https_origin(str(bundle["url"])) != require_https_origin(url):
            raise ValueError("origin_invalid")
        _require_int(bundle["size"], 1, 2 * 1024 * 1024)
        _require_sha256(bundle["sha256"])
    except (KeyError, ValueError, TypeError):
        raise ServerManifestError("manifest_invalid") from None

    has_signature = "signature" in document
    if not has_signature:
        if require_signature:
            raise ServerManifestError("signature_missing")
        return dict(document), None

    try:
        revision = _require_int(document.get("manifest_revision"), 1)
        published_at = _require_int(document.get("published_at"), 1)
        _require_int(
            document.get("expires_at"),
            published_at + 1,
            published_at + MAX_MANIFEST_LIFETIME_SECONDS,
        )
    except ValueError:
        raise ServerManifestError("manifest_invalid") from None

    verify_manifest_signature(document, public_keys)
    identity = hashlib.sha256(canonical_manifest_bytes(document)).hexdigest()
    floor = previous.published_at if previous is not None else 0
    check_manifest_freshness(document, now=now, published_floor=floor)
    if previous is not None:
        if revision < previous.revision:
            raise ServerManifestError("replay")
        if revision == previous.revision and identity != previous.digest:
            raise ServerManifestError("revision_collision")
        if parse_semver_key(version) < parse_semver_key(previous.version):
            raise ServerManifestError("downgrade")

    return dict(document), VerifiedChannelLedgerEntry(
        revision=revision,
        digest=identity,
        version=version,
        published_at=max(floor, published_at),
    )
