"""Embedding providers, URL/SSRF validation, and atomic ONNX artifact downloads."""

from __future__ import annotations

import contextlib
import gc
import hashlib
import http.client
import ipaddress
import json
import os
import secrets
import shutil
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from email.message import Message
from functools import partial
from pathlib import Path
from typing import IO, Any, Protocol, cast

from chat_archive.http_utils import RejectRedirectHandler
from chat_archive.server.semantic.canary import build_signature, l2_normalize
from chat_archive.server.semantic.models import (
    BGE_BASE_ZH_DIM,
    BGE_BASE_ZH_MODEL_FAMILY,
    BGE_BASE_ZH_NORM,
    BGE_BASE_ZH_POOLING,
    BGE_BASE_ZH_QUERY_PREFIX,
    BGE_BASE_ZH_VECTOR_SPACE_ID,
    EmbeddingPurpose,
    InferencePriority,
    ModelDownloadProgress,
    SemanticBusyError,
    SemanticConfigInvalidError,
    SemanticModelDownloadError,
    SemanticUnavailableError,
    VectorSpaceSignature,
)
from chat_archive.tls_context import client_context

# Verified against HuggingFace `Xenova/bge-base-zh-v1.5` (FP32 ONNX export of BAAI/bge-base-zh-v1.5).
PINNED_BGE_BASE_ZH_REPO = "Xenova/bge-base-zh-v1.5"
PINNED_BGE_BASE_ZH_MODEL_SHA256 = (
    "5e5619f7cca7380b824d329c157dba10bee7cc00d0c139e82fdb7906051b8e4f"
)
PINNED_BGE_BASE_ZH_MODEL_BYTES = 406_953_171
PINNED_BGE_BASE_ZH_TOKENIZER_SHA256 = (
    "7dfbf1966ebf99d471c3796e9b457329d2b2182b817e144f1e904b957745c839"
)
PINNED_BGE_BASE_ZH_TOKENIZER_BYTES = 439_124

DEFAULT_MODEL_MIRROR_URL = "https://huggingface.co"
DEFAULT_MIN_FREE_DISK_BYTES = 1024 * 1024 * 1024  # 1 GiB
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MiB
_MAX_OPENAI_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB
_MAX_URL_LENGTH = 512
_MAX_REDIRECTS = 5
_CSP_UNSAFE_CHARS = frozenset(';,"\'')
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_CLOUD_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog"})
_AWS_IPV6_METADATA = ipaddress.ip_network("fd00:ec2::254/128")
_LINK_LOCAL_V4 = ipaddress.ip_network("169.254.0.0/16")
_LAN_V4 = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))
_LAN_V6 = ipaddress.IPv6Network("fc00::/7")

_MODEL_DIR_LOCKS_GUARD = threading.Lock()
_MODEL_DIR_LOCKS: dict[Path, threading.Lock] = {}


def _get_model_dir_lock(model_dir: Path) -> threading.Lock:
    resolved = model_dir.resolve()
    with _MODEL_DIR_LOCKS_GUARD:
        lock = _MODEL_DIR_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _MODEL_DIR_LOCKS[resolved] = lock
        return lock


class EmbeddingProvider(Protocol):
    """Protocol implemented by all embedding backends (`builtin_onnx`, `openai_compatible_api`)."""

    @property
    def vector_space_id(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        purpose: EmbeddingPurpose,
        priority: InferencePriority = "interactive",
    ) -> list[list[float]]: ...

    def vector_space_signature(self) -> VectorSpaceSignature: ...

    def unload_if_idle(self, *, max_idle_seconds: float = 300.0) -> bool: ...

    def close(self) -> None: ...


class _DiskUsageResult(Protocol):
    @property
    def free(self) -> int: ...


class _TokenizerEncoding(Protocol):
    @property
    def ids(self) -> Sequence[int]: ...

    @property
    def attention_mask(self) -> Sequence[int]: ...

    @property
    def type_ids(self) -> Sequence[int]: ...


class _TokenizerLike(Protocol):
    def enable_truncation(self, max_length: int) -> None: ...

    def enable_padding(
        self,
        *,
        pad_id: int = 0,
        pad_token: str = "[PAD]",  # noqa: S107
    ) -> None: ...

    def encode_batch(self, inputs: Sequence[str]) -> Sequence[_TokenizerEncoding]: ...


class _NodeArgLike(Protocol):
    @property
    def name(self) -> str: ...


class _InferenceSessionLike(Protocol):
    def get_inputs(self) -> Sequence[_NodeArgLike]: ...

    def run(
        self,
        output_names: Sequence[str] | None,
        input_feed: dict[str, Any],
    ) -> Sequence[Any]: ...


class _SessionOptionsLike(Protocol):
    intra_op_num_threads: int
    inter_op_num_threads: int


class _OnnxRuntimeModule(Protocol):
    def SessionOptions(self) -> _SessionOptionsLike: ...

    def InferenceSession(
        self,
        path_or_bytes: str,
        sess_options: _SessionOptionsLike | None = None,
        providers: Sequence[str] | None = None,
    ) -> _InferenceSessionLike: ...


class _TokenizerClassLike(Protocol):
    def from_file(self, path: str) -> _TokenizerLike: ...


class _TokenizersModule(Protocol):
    @property
    def Tokenizer(self) -> _TokenizerClassLike: ...


def _load_onnxruntime() -> _OnnxRuntimeModule:
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SemanticUnavailableError(
            "onnxruntime is not installed in this environment"
        ) from exc
    return cast(_OnnxRuntimeModule, ort)


def _load_tokenizers() -> _TokenizersModule:
    try:
        import tokenizers  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SemanticUnavailableError(
            "tokenizers is not installed in this environment"
        ) from exc
    return cast(_TokenizersModule, tokenizers)


def _maybe_numpy_int64_matrix(rows: list[list[int]]) -> object:
    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError:
        return rows
    np_mod = cast(Any, np)
    return np_mod.asarray(rows, dtype=np_mod.int64)


def _extract_cls_rows(raw_output: object) -> list[list[float]]:
    """Extract `[CLS]` vector per batch element from ndarray or nested Python sequence."""
    tolist = getattr(raw_output, "tolist", None)
    as_list_obj: object = tolist() if callable(tolist) else raw_output
    if not isinstance(as_list_obj, list) or not as_list_obj:
        raise SemanticUnavailableError("embedding session returned unexpected output structure")
    items = cast(list[object], as_list_obj)
    rows: list[list[float]] = []
    for item in items:
        if not isinstance(item, list) or not item:
            raise SemanticUnavailableError("embedding output item has unexpected shape")
        seq = cast(list[object], item)
        first = seq[0]
        if isinstance(first, list):
            # Shape [batch, seq_len, hidden_dim] -> take CLS token at index 0.
            vec_raw = cast(list[object], first)
        else:
            # Shape [batch, hidden_dim] already pooled.
            vec_raw = seq
        vec_floats: list[float] = []
        for elem in vec_raw:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise SemanticUnavailableError("embedding output contains non-numeric element")
            vec_floats.append(float(elem))
        rows.append(vec_floats)
    return rows


def _check_url_characters(raw_url: str, *, context: str) -> str:
    for ch in raw_url:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise SemanticConfigInvalidError(f"{context} contains forbidden control characters")
    stripped = raw_url.strip()
    if not stripped:
        raise SemanticConfigInvalidError(f"{context} must not be empty")
    if len(stripped) > _MAX_URL_LENGTH:
        raise SemanticConfigInvalidError(f"{context} exceeds maximum length")
    for ch in stripped:
        if ord(ch) <= 0x20 or ord(ch) == 0x7F or ch in _CSP_UNSAFE_CHARS:
            raise SemanticConfigInvalidError(f"{context} contains forbidden characters")
    return stripped


def _is_blocked_metadata_or_reserved_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        if _is_blocked_metadata_or_reserved_ip(ip_obj.ipv4_mapped):
            return True
    if ip_obj.is_multicast or ip_obj.is_unspecified or ip_obj.is_link_local:
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _LINK_LOCAL_V4:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _AWS_IPV6_METADATA:
        return True
    return False


def _is_private_or_loopback_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_private_or_loopback_ip(ip_obj.ipv4_mapped)
    if ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address):
        return ip_obj in _LAN_V6
    return any(ip_obj in network for network in _LAN_V4)


def _is_non_canonical_ipv4_host(host: str) -> bool:
    """Return True if `host` is a non-canonical IPv4 literal accepted by `socket.inet_aton`."""
    for candidate in (host, host.rstrip(".")):
        if not candidate:
            continue
        try:
            ipaddress.ip_address(candidate)
            if candidate != host:
                return True
            continue
        except ValueError:
            pass
        try:
            socket.inet_aton(candidate)
            return True
        except OSError:
            continue
    return False


def _is_lan_hostname(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    if lowered in _LOOPBACK_HOSTS:
        return True
    if lowered.endswith(".local") or lowered.endswith(".internal") or lowered.endswith(".lan"):
        return lowered not in _CLOUD_METADATA_HOSTS
    return "." not in lowered


def validate_openai_endpoint_url(base_url: str, *, allow_private_http: bool = True) -> str:
    """Validate an OpenAI-compatible embedding base URL.

    Allows HTTPS for non-metadata hosts, and HTTP only for loopback or private LAN hosts
    (when `allow_private_http=True`). Rejects credentials, query, fragment, control chars,
    cloud metadata IPs, non-canonical IPv4 literals, and plaintext HTTP to public hosts.
    """
    cleaned = _check_url_characters(base_url, context="embedding endpoint URL")
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SemanticConfigInvalidError("embedding endpoint URL must use http or https")
    if parsed.username is not None or parsed.password is not None:
        raise SemanticConfigInvalidError("embedding endpoint URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise SemanticConfigInvalidError("embedding endpoint URL must not include query or fragment")

    hostname = parsed.hostname
    if not hostname:
        raise SemanticConfigInvalidError("embedding endpoint URL is missing host")
    lowered_host = hostname.lower().rstrip(".")
    if lowered_host in _CLOUD_METADATA_HOSTS:
        raise SemanticConfigInvalidError("embedding endpoint host is blocked")

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_blocked_metadata_or_reserved_ip(ip_obj):
            raise SemanticConfigInvalidError("embedding endpoint IP is blocked")
        if scheme == "http":
            if ip_obj.is_loopback:
                pass
            elif allow_private_http and _is_private_or_loopback_ip(ip_obj):
                pass
            else:
                raise SemanticConfigInvalidError(
                    "plaintext http embedding endpoint is allowed only for loopback or private LAN"
                )
    else:
        if _is_non_canonical_ipv4_host(hostname):
            raise SemanticConfigInvalidError("embedding endpoint non-canonical IP is blocked")
        if scheme == "http":
            if lowered_host in _LOOPBACK_HOSTS:
                pass
            elif allow_private_http and _is_lan_hostname(lowered_host):
                pass
            else:
                raise SemanticConfigInvalidError(
                    "plaintext http embedding endpoint is allowed only for loopback or private LAN"
                )

    normalized = cleaned.rstrip("/")
    return normalized


def _validate_download_url(
    url: str,
    *,
    allow_insecure_test_urls: bool = False,
    reject_private_hosts: bool = False,
) -> str:
    cleaned = _check_url_characters(url, context="model download URL")
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        pass
    elif scheme == "http" and allow_insecure_test_urls:
        pass
    else:
        raise SemanticModelDownloadError("model download URL must use https")
    if parsed.username is not None or parsed.password is not None:
        raise SemanticModelDownloadError("model download URL must not contain credentials")
    if parsed.fragment:
        raise SemanticModelDownloadError("model download URL must not contain fragments")
    hostname = parsed.hostname
    if not hostname:
        raise SemanticModelDownloadError("model download URL is missing host")
    lowered = hostname.lower().rstrip(".")
    if lowered in _CLOUD_METADATA_HOSTS:
        raise SemanticModelDownloadError("model download host is blocked")
    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _is_blocked_metadata_or_reserved_ip(ip_obj):
            raise SemanticModelDownloadError("model download IP is blocked")
        if reject_private_hosts and _is_private_or_loopback_ip(ip_obj):
            raise SemanticModelDownloadError("model download redirect to private IP is blocked")
    else:
        if _is_non_canonical_ipv4_host(hostname):
            raise SemanticModelDownloadError("model download non-canonical IP is blocked")
        if reject_private_hosts and lowered in _LOOPBACK_HOSTS:
            raise SemanticModelDownloadError("model download redirect to loopback host is blocked")
    return cleaned


def _dial_endpoint(
    host: str, port: int, timeout: float | None, *, plaintext: bool, public_only: bool,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    for _, _, _, _, sockaddr in answers:
        address = ipaddress.ip_address(str(sockaddr[0]))
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if (_is_blocked_metadata_or_reserved_ip(address)
                or (public_only and not address.is_global)
                or (plaintext and not _is_private_or_loopback_ip(address))):
            raise SemanticConfigInvalidError("resolved endpoint destination is not permitted")
    last_error = OSError("endpoint has no suitable address")
    for family, kind, proto, _, sockaddr in answers:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            if source_address is not None:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
    raise last_error


class _EndpointHTTPConnection(http.client.HTTPConnection):
    source_address: tuple[str, int] | None

    def connect(self) -> None:
        self.sock = _dial_endpoint(self.host, self.port, self.timeout,
                                   plaintext=True, public_only=False, source_address=self.source_address)


class _EndpointHTTPSConnection(http.client.HTTPSConnection):
    source_address: tuple[str, int] | None

    def __init__(
        self, host: str, port: int | None = None, *, timeout: float = 30.0,
        source_address: tuple[str, int] | None = None, blocksize: int = 8192, public_only: bool,
    ) -> None:
        self._tls: ssl.SSLContext = client_context()
        self._public_only = public_only
        super().__init__(host, port=port, timeout=timeout, context=self._tls,
                         source_address=source_address, blocksize=blocksize)

    def connect(self) -> None:
        raw = _dial_endpoint(self.host, self.port, self.timeout,
                             plaintext=False, public_only=self._public_only, source_address=self.source_address)
        try:
            self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class _PublicRedirectRequest(urllib.request.Request):
    """A model download redirect must resolve exclusively to public addresses."""


class _EndpointHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_EndpointHTTPConnection, req)


class _EndpointHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        connection = partial(_EndpointHTTPSConnection, public_only=isinstance(req, _PublicRedirectRequest))
        return self.do_open(connection, req)


def _endpoint_opener(redirects: urllib.request.HTTPRedirectHandler) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _EndpointHTTPHandler(), _EndpointHTTPSHandler(), redirects,
    )


class _SafeHttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler allowing validated HTTPS redirects (or test-only local redirects)."""

    def __init__(self, *, allow_insecure_test_urls: bool = False) -> None:
        self._allow_insecure_test_urls = allow_insecure_test_urls
        self._redirect_count = 0

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        del fp, msg, headers
        if code not in (301, 302, 303, 307, 308):
            return None
        self._redirect_count += 1
        if self._redirect_count > _MAX_REDIRECTS:
            raise SemanticModelDownloadError("model download exceeded maximum redirect hops")
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        orig_scheme = urllib.parse.urlsplit(req.full_url).scheme.lower()
        next_scheme = urllib.parse.urlsplit(resolved).scheme.lower()
        if orig_scheme == "https" and next_scheme != "https" and not self._allow_insecure_test_urls:
            raise SemanticModelDownloadError("refusing https-to-http downgrade on model redirect")
        validated = _validate_download_url(
            resolved,
            allow_insecure_test_urls=self._allow_insecure_test_urls,
            reject_private_hosts=not self._allow_insecure_test_urls,
        )
        new_headers = {
            k: v for k, v in req.header_items() if k.lower() != "authorization"
        }
        # Scheme validated above (`https://`, or explicit test-only `http://`).
        request_type = urllib.request.Request if self._allow_insecure_test_urls else _PublicRedirectRequest
        return request_type(validated, headers=new_headers, method="GET")


@dataclass(frozen=True, slots=True)
class OnnxModelSpec:
    """Artifact coordinates, pinned SHA-256 digests, and download constraints."""

    repo_id: str = PINNED_BGE_BASE_ZH_REPO
    model_family: str = BGE_BASE_ZH_MODEL_FAMILY
    dim: int = BGE_BASE_ZH_DIM
    pooling: str = BGE_BASE_ZH_POOLING
    norm: str = BGE_BASE_ZH_NORM
    query_prefix: str = BGE_BASE_ZH_QUERY_PREFIX
    model_filename: str = "model.onnx"
    model_remote_path: str = "onnx/model.onnx"
    model_sha256: str = PINNED_BGE_BASE_ZH_MODEL_SHA256
    model_max_bytes: int = 600 * 1024 * 1024
    tokenizer_filename: str = "tokenizer.json"
    tokenizer_remote_path: str = "tokenizer.json"
    tokenizer_sha256: str = PINNED_BGE_BASE_ZH_TOKENIZER_SHA256
    tokenizer_max_bytes: int = 32 * 1024 * 1024
    mirror_base_url: str = DEFAULT_MODEL_MIRROR_URL
    min_free_bytes: int = DEFAULT_MIN_FREE_DISK_BYTES
    allow_redirects: bool = True
    allow_insecure_test_urls: bool = False
    model_url_override: str | None = None
    tokenizer_url_override: str | None = None

    @property
    def vector_space_id(self) -> str:
        return f"{self.model_family}@{self.dim}:{self.pooling}:{self.norm}"

    def resolve_model_url(self) -> str:
        if self.model_url_override is not None:
            return self.model_url_override
        base = self.mirror_base_url.rstrip("/")
        return f"{base}/{self.repo_id}/resolve/main/{self.model_remote_path}"

    def resolve_tokenizer_url(self) -> str:
        if self.tokenizer_url_override is not None:
            return self.tokenizer_url_override
        base = self.mirror_base_url.rstrip("/")
        return f"{base}/{self.repo_id}/resolve/main/{self.tokenizer_remote_path}"


def _nearest_existing_dir(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_DOWNLOAD_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class ModelArtifactManager:
    """Manages atomic SHA-256-verified model downloads inside `${CHAT_ARCHIVE_DATA_DIR}/models`."""

    def __init__(
        self,
        models_dir: Path,
        *,
        spec: OnnxModelSpec | None = None,
        opener: urllib.request.OpenerDirector | None = None,
        disk_usage_fn: Callable[[Path], _DiskUsageResult] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.spec = spec or OnnxModelSpec()
        self.models_dir = models_dir
        self.model_dir = models_dir / self.spec.model_family
        self._custom_opener = opener
        self._disk_usage_fn: Callable[[Path], _DiskUsageResult] = (
            disk_usage_fn if disk_usage_fn is not None else shutil.disk_usage
        )
        self._timeout_seconds = timeout_seconds
        self._lock = _get_model_dir_lock(self.model_dir)

    @property
    def model_path(self) -> Path:
        return self.model_dir / self.spec.model_filename

    @property
    def tokenizer_path(self) -> Path:
        return self.model_dir / self.spec.tokenizer_filename

    def cleanup_stale_parts(self) -> int:
        """Delete leftover `*.part` staging files from interrupted downloads."""
        if not self.model_dir.exists():
            return 0
        removed = 0
        for part in self.model_dir.glob("*.part"):
            if part.is_file():
                try:
                    part.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    # Best-effort cleanup of stale staging artifact.
                    removed = removed
        return removed

    def is_ready(self, *, verify_sha256: bool = True) -> bool:
        """Return True if both model and tokenizer exist and pass SHA-256 verification."""
        if not self.model_path.is_file() or not self.tokenizer_path.is_file():
            return False
        if self.model_path.stat().st_size <= 0 or self.tokenizer_path.stat().st_size <= 0:
            return False
        if not verify_sha256:
            return True
        return (
            _sha256_file(self.model_path).lower() == self.spec.model_sha256.lower()
            and _sha256_file(self.tokenizer_path).lower() == self.spec.tokenizer_sha256.lower()
        )

    def _build_opener(self) -> urllib.request.OpenerDirector:
        if self._custom_opener is not None:
            return self._custom_opener
        if self.spec.allow_redirects:
            return _endpoint_opener(
                _SafeHttpsRedirectHandler(
                    allow_insecure_test_urls=self.spec.allow_insecure_test_urls
                )
            )
        return _endpoint_opener(RejectRedirectHandler())

    def _check_disk_space(self) -> None:
        probe_dir = _nearest_existing_dir(self.model_dir)
        usage = self._disk_usage_fn(probe_dir)
        if usage.free < self.spec.min_free_bytes:
            raise SemanticModelDownloadError(
                f"insufficient disk space for model download: need at least "
                f"{self.spec.min_free_bytes} bytes free"
            )

    def _download_one(
        self,
        *,
        url: str,
        target_path: Path,
        expected_sha256: str,
        max_bytes: int,
        progress_callback: Callable[[ModelDownloadProgress], None] | None,
    ) -> None:
        validated_url = _validate_download_url(
            url,
            allow_insecure_test_urls=self.spec.allow_insecure_test_urls,
        )
        self.model_dir.mkdir(parents=True, exist_ok=True)
        part_path = self.model_dir / f".{target_path.name}.{secrets.token_hex(6)}.part"
        opener = self._build_opener()
        # Scheme validated above (`https://` or explicit test-only `http://`).
        req = urllib.request.Request(validated_url, method="GET")  # noqa: S310

        downloaded = 0
        total_bytes: int | None = None
        digest = hashlib.sha256()

        try:
            with opener.open(req, timeout=self._timeout_seconds) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise SemanticModelDownloadError(
                        f"model artifact download failed with HTTP {status}"
                    )
                raw_len = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
                if raw_len is not None and raw_len.isdigit():
                    parsed_len = int(raw_len)
                    if parsed_len > max_bytes:
                        raise SemanticModelDownloadError(
                            f"model artifact exceeds maximum allowed size ({max_bytes} bytes)"
                        )
                    total_bytes = parsed_len

                with part_path.open("wb") as handle:
                    while True:
                        chunk = resp.read(_DOWNLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > max_bytes:
                            raise SemanticModelDownloadError(
                                f"model artifact exceeded maximum allowed size ({max_bytes} bytes)"
                            )
                        handle.write(chunk)
                        digest.update(chunk)
                        if progress_callback is not None:
                            progress_callback(
                                ModelDownloadProgress(
                                    state="downloading",
                                    downloaded_bytes=downloaded,
                                    total_bytes=total_bytes,
                                    current_file=target_path.name,
                                )
                            )
                    handle.flush()
                    os.fsync(handle.fileno())

            if progress_callback is not None:
                progress_callback(
                    ModelDownloadProgress(
                        state="verifying",
                        downloaded_bytes=downloaded,
                        total_bytes=total_bytes,
                        current_file=target_path.name,
                    )
                )

            actual_sha256 = digest.hexdigest().lower()
            if actual_sha256 != expected_sha256.lower():
                raise SemanticModelDownloadError(
                    f"SHA-256 verification failed for {target_path.name}"
                )
            os.replace(part_path, target_path)
        except SemanticModelDownloadError:
            raise
        except SemanticConfigInvalidError as exc:
            raise SemanticModelDownloadError("model destination is not permitted") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise SemanticModelDownloadError(
                f"failed to download {target_path.name}: {type(exc).__name__}"
            ) from exc
        finally:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                # Best-effort staging cleanup; primary exception takes precedence.
                part_path = part_path

    def ensure_downloaded(
        self,
        *,
        progress_callback: Callable[[ModelDownloadProgress], None] | None = None,
    ) -> tuple[Path, Path]:
        """Ensure model.onnx and tokenizer.json exist locally and match pinned SHA-256."""
        with self._lock:
            self.cleanup_stale_parts()
            need_tokenizer = not (
                self.tokenizer_path.is_file()
                and _sha256_file(self.tokenizer_path).lower()
                == self.spec.tokenizer_sha256.lower()
            )
            need_model = not (
                self.model_path.is_file()
                and _sha256_file(self.model_path).lower() == self.spec.model_sha256.lower()
            )
            if not need_tokenizer and not need_model:
                if progress_callback is not None:
                    progress_callback(
                        ModelDownloadProgress(
                            state="ready",
                            downloaded_bytes=self.model_path.stat().st_size
                            + self.tokenizer_path.stat().st_size,
                            total_bytes=self.model_path.stat().st_size
                            + self.tokenizer_path.stat().st_size,
                        )
                    )
                return self.model_path, self.tokenizer_path

            try:
                self._check_disk_space()

                if need_tokenizer:
                    self._download_one(
                        url=self.spec.resolve_tokenizer_url(),
                        target_path=self.tokenizer_path,
                        expected_sha256=self.spec.tokenizer_sha256,
                        max_bytes=self.spec.tokenizer_max_bytes,
                        progress_callback=progress_callback,
                    )
                if need_model:
                    self._download_one(
                        url=self.spec.resolve_model_url(),
                        target_path=self.model_path,
                        expected_sha256=self.spec.model_sha256,
                        max_bytes=self.spec.model_max_bytes,
                        progress_callback=progress_callback,
                    )
            except Exception:
                if progress_callback is not None:
                    with contextlib.suppress(Exception):
                        progress_callback(
                            ModelDownloadProgress(
                                state="failed",
                                downloaded_bytes=0,
                                total_bytes=None,
                                error_code="SEMANTIC_MODEL_DOWNLOAD_FAILED",
                            )
                        )
                raise
            if progress_callback is not None:
                total_size = self.model_path.stat().st_size + self.tokenizer_path.stat().st_size
                progress_callback(
                    ModelDownloadProgress(
                        state="ready",
                        downloaded_bytes=total_size,
                        total_bytes=total_size,
                    )
                )
            return self.model_path, self.tokenizer_path


class OnnxBgeBaseProvider:
    """Lazy-loaded FP32 ONNX Runtime provider for `bge-base-zh-v1.5` with idle unload."""

    def __init__(
        self,
        models_dir: Path,
        *,
        spec: OnnxModelSpec | None = None,
        intra_op_threads: int = 2,
        inter_op_threads: int = 1,
        min_batch_size: int = 8,
        max_batch_size: int = 16,
        max_length: int = 512,
        monotonic: Callable[[], float] = time.monotonic,
        session_factory: Callable[[Path], _InferenceSessionLike] | None = None,
        tokenizer_factory: Callable[[Path], _TokenizerLike] | None = None,
        opener: urllib.request.OpenerDirector | None = None,
        disk_usage_fn: Callable[[Path], _DiskUsageResult] | None = None,
        progress_callback: Callable[[ModelDownloadProgress], None] | None = None,
    ) -> None:
        if min_batch_size <= 0 or max_batch_size < min_batch_size:
            raise SemanticConfigInvalidError("invalid ONNX batch size bounds")
        if max_length <= 0 or max_length > 512:
            raise SemanticConfigInvalidError("ONNX max_length must be in 1..512")

        self.spec = spec or OnnxModelSpec()
        self.artifact_manager = ModelArtifactManager(
            models_dir,
            spec=self.spec,
            opener=opener,
            disk_usage_fn=disk_usage_fn,
        )
        self._intra_op_threads = max(1, int(intra_op_threads))
        self._inter_op_threads = max(1, int(inter_op_threads))
        self._max_batch_size = max_batch_size
        self._max_length = max_length
        self._monotonic = monotonic
        self._session_factory = session_factory
        self._tokenizer_factory = tokenizer_factory
        self._progress_callback = progress_callback

        self._lock = threading.RLock()
        self._loaded = threading.Event()
        self._session: _InferenceSessionLike | None = None
        self._tokenizer: _TokenizerLike | None = None
        self._input_names: frozenset[str] = frozenset()
        self._last_used_at: float | None = None
        self._cached_signature: VectorSpaceSignature | None = None

    @property
    def vector_space_id(self) -> str:
        if self.spec.model_family == BGE_BASE_ZH_MODEL_FAMILY and self.spec.dim == BGE_BASE_ZH_DIM:
            return BGE_BASE_ZH_VECTOR_SPACE_ID
        return self.spec.vector_space_id

    @property
    def dim(self) -> int:
        return self.spec.dim

    @property
    def is_loaded(self) -> bool:
        return self._loaded.is_set()

    def _ensure_loaded(self) -> tuple[_InferenceSessionLike, _TokenizerLike]:
        with self._lock:
            if self._session is not None and self._tokenizer is not None:
                return self._session, self._tokenizer

            model_path, tokenizer_path = self.artifact_manager.ensure_downloaded(
                progress_callback=self._progress_callback
            )

            if self._tokenizer_factory is not None:
                tokenizer = self._tokenizer_factory(tokenizer_path)
            else:
                tk_mod = _load_tokenizers()
                tokenizer = tk_mod.Tokenizer.from_file(str(tokenizer_path))

            tokenizer.enable_truncation(self._max_length)
            tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")  # noqa: S106

            if self._session_factory is not None:
                session = self._session_factory(model_path)
            else:
                ort = _load_onnxruntime()
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self._intra_op_threads
                opts.inter_op_num_threads = self._inter_op_threads
                session = ort.InferenceSession(
                    str(model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )

            self._input_names = frozenset(inp.name for inp in session.get_inputs())
            self._tokenizer = tokenizer
            self._session = session
            self._loaded.set()
            self._last_used_at = self._monotonic()
            return session, tokenizer

    def _prepare_texts(self, texts: Sequence[str], *, purpose: EmbeddingPurpose) -> list[str]:
        if purpose == "query" and self.spec.query_prefix:
            return [f"{self.spec.query_prefix}{text}" for text in texts]
        return list(texts)

    def _run_batch(
        self,
        session: _InferenceSessionLike,
        tokenizer: _TokenizerLike,
        batch_texts: Sequence[str],
    ) -> list[list[float]]:
        encodings = tokenizer.encode_batch(batch_texts)
        input_ids = [list(enc.ids) for enc in encodings]
        attention_mask = [list(enc.attention_mask) for enc in encodings]
        feed: dict[str, Any] = {
            "input_ids": _maybe_numpy_int64_matrix(input_ids),
            "attention_mask": _maybe_numpy_int64_matrix(attention_mask),
        }
        if "token_type_ids" in self._input_names:
            token_type_ids = [list(enc.type_ids) for enc in encodings]
            feed["token_type_ids"] = _maybe_numpy_int64_matrix(token_type_ids)

        outputs = session.run(None, feed)
        if not outputs:
            raise SemanticUnavailableError("ONNX session produced no outputs")
        raw_vectors = _extract_cls_rows(outputs[0])
        if len(raw_vectors) != len(batch_texts):
            raise SemanticUnavailableError("ONNX output batch size mismatch")
        normalized: list[list[float]] = []
        for vec in raw_vectors:
            if len(vec) != self.spec.dim:
                raise SemanticUnavailableError(
                    f"ONNX output dimension {len(vec)} != expected {self.spec.dim}"
                )
            normalized.append(list(l2_normalize(vec)))
        return normalized

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        purpose: EmbeddingPurpose,
        priority: InferencePriority = "interactive",
    ) -> list[list[float]]:
        del priority
        if not texts:
            return []
        prepared = self._prepare_texts(texts, purpose=purpose)

        # Length-sorted dynamic batching minimizes padding waste on variable-length chats.
        indexed = sorted(enumerate(prepared), key=lambda pair: len(pair[1]))
        batch_size = self._max_batch_size
        results: list[list[float] | None] = [None] * len(prepared)

        with self._lock:
            session, tokenizer = self._ensure_loaded()
            for start in range(0, len(indexed), batch_size):
                chunk = indexed[start : start + batch_size]
                batch_texts = [item[1] for item in chunk]
                batch_vecs = self._run_batch(session, tokenizer, batch_texts)
                for (orig_idx, _), vec in zip(chunk, batch_vecs, strict=True):
                    results[orig_idx] = vec
            self._last_used_at = self._monotonic()

        final: list[list[float]] = []
        for vec in results:
            if vec is None:
                raise SemanticUnavailableError("missing vector in dynamic batch output")
            final.append(vec)
        return final

    def vector_space_signature(self) -> VectorSpaceSignature:
        with self._lock:
            if self._cached_signature is not None:
                return self._cached_signature
        from chat_archive.server.semantic.canary import CANARY_PROBE_TEXT

        vectors = self.embed_texts([CANARY_PROBE_TEXT], purpose="passage", priority="interactive")
        sig = build_signature(
            model_family=self.spec.model_family,
            dim=self.spec.dim,
            pooling=self.spec.pooling,
            norm=self.spec.norm,
            canary_vector=vectors[0],
        )
        with self._lock:
            self._cached_signature = sig
        return sig

    def unload_if_idle(self, *, max_idle_seconds: float = 300.0) -> bool:
        """Unload ORT session & tokenizer if idle for at least `max_idle_seconds`."""
        with self._lock:
            if self._session is None and self._tokenizer is None:
                return False
            if self._last_used_at is None:
                return False
            elapsed = self._monotonic() - self._last_used_at
            if elapsed < max_idle_seconds:
                return False
            self._loaded.clear()
            self._session = None
            self._tokenizer = None
            self._input_names = frozenset()
            gc.collect()
            return True

    def close(self) -> None:
        with self._lock:
            self._loaded.clear()
            self._session = None
            self._tokenizer = None
            self._input_names = frozenset()
            gc.collect()


@dataclass(slots=True)
class OpenAICompatibleApiProvider:
    """OpenAI-compatible `/v1/embeddings` provider for GPU relay or external APIs."""

    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    model_family: str | None = None
    pooling: str = "cls"
    norm: str = "l2"
    query_prefix: str = ""
    timeout_seconds: float = 15.0
    max_batch_size: int = 16
    max_concurrency: int = 2
    allow_private_http: bool = True
    opener: urllib.request.OpenerDirector | None = field(default=None, repr=False)
    _semaphore: threading.BoundedSemaphore = field(init=False, repr=False)
    _lock: threading.Lock = field(init=False, repr=False)
    _cached_dim: int | None = field(init=False, default=None, repr=False)
    _cached_signature: VectorSpaceSignature | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        self.base_url = validate_openai_endpoint_url(
            self.base_url,
            allow_private_http=self.allow_private_http,
        )
        if not self.model.strip():
            raise SemanticConfigInvalidError("embedding model name must not be empty")
        if self.timeout_seconds <= 0:
            raise SemanticConfigInvalidError("timeout_seconds must be positive")
        if self.max_batch_size <= 0:
            raise SemanticConfigInvalidError("max_batch_size must be positive")
        if self.max_concurrency <= 0:
            raise SemanticConfigInvalidError("max_concurrency must be positive")
        self._semaphore = threading.BoundedSemaphore(self.max_concurrency)
        self._lock = threading.Lock()
        self._cached_dim = None
        self._cached_signature = None

    @property
    def endpoint_url(self) -> str:
        if self.base_url.endswith("/embeddings"):
            return self.base_url
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/embeddings"
        return f"{self.base_url}/v1/embeddings"

    @property
    def effective_model_family(self) -> str:
        return (self.model_family or self.model).strip()

    @property
    def dim(self) -> int:
        with self._lock:
            if self._cached_dim is not None:
                return self._cached_dim
        sig = self.vector_space_signature()
        return sig.dim

    @property
    def vector_space_id(self) -> str:
        d = self.dim
        return f"{self.effective_model_family}@{d}:{self.pooling}:{self.norm}"

    def _get_opener(self) -> urllib.request.OpenerDirector:
        if self.opener is not None:
            return self.opener
        return _endpoint_opener(RejectRedirectHandler())

    def _post_batch(self, batch_texts: Sequence[str]) -> list[list[float]]:
        payload = json.dumps(
            {"model": self.model, "input": list(batch_texts)},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        # `self.endpoint_url` is derived from validated http/https `self.base_url`.
        req = urllib.request.Request(  # noqa: S310
            self.endpoint_url,
            data=payload,
            headers=headers,
            method="POST",
        )
        opener = self._get_opener()
        try:
            with self._semaphore:
                with opener.open(req, timeout=self.timeout_seconds) as resp:
                    status = getattr(resp, "status", 200)
                    raw_body = resp.read(_MAX_OPENAI_RESPONSE_BYTES + 1)
                    if len(raw_body) > _MAX_OPENAI_RESPONSE_BYTES:
                        raise SemanticUnavailableError(
                            "external embedding API response exceeded size limit"
                        )
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry_raw = exc.headers.get("Retry-After") if exc.headers else None
                retry_after = int(retry_raw) if retry_raw and retry_raw.isdigit() else 2
                raise SemanticBusyError(
                    "external embedding API rate limited",
                    retry_after=retry_after,
                ) from exc
            if exc.code in (400, 401, 403, 404, 422):
                raise SemanticConfigInvalidError(
                    f"external embedding API rejected request (HTTP {exc.code})"
                ) from exc
            raise SemanticUnavailableError(
                f"external embedding API failed (HTTP {exc.code})"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SemanticUnavailableError(
                f"external embedding API transport failure ({type(exc).__name__})"
            ) from exc

        if status < 200 or status >= 300:
            raise SemanticUnavailableError(f"external embedding API returned HTTP {status}")

        try:
            parsed_obj: object = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SemanticUnavailableError("external embedding API returned invalid JSON") from exc

        if not isinstance(parsed_obj, dict):
            raise SemanticUnavailableError("external embedding API response missing data list")
        parsed = cast(dict[str, object], parsed_obj)
        raw_items = parsed.get("data")
        if not isinstance(raw_items, list):
            raise SemanticUnavailableError("external embedding API response missing data list")

        items = cast(list[object], raw_items)
        if len(items) != len(batch_texts):
            raise SemanticUnavailableError("external embedding API returned mismatched count")

        expected_count = len(batch_texts)
        ordered_items: list[tuple[int, list[float]]] = []
        seen_indices: set[int] = set()
        for pos, item_obj in enumerate(items):
            if not isinstance(item_obj, dict):
                raise SemanticUnavailableError("external embedding API returned malformed item")
            item = cast(dict[str, object], item_obj)
            raw_vec_obj = item.get("embedding")
            if not isinstance(raw_vec_obj, list):
                raise SemanticUnavailableError("external embedding API returned malformed item")
            idx_val = item.get("index", pos)
            if isinstance(idx_val, bool) or not isinstance(idx_val, int):
                raise SemanticUnavailableError("external embedding API returned invalid index")
            if idx_val < 0 or idx_val >= expected_count or idx_val in seen_indices:
                raise SemanticUnavailableError("external embedding API returned invalid index")
            seen_indices.add(idx_val)
            raw_vec = cast(list[object], raw_vec_obj)
            try:
                float_vec: list[float] = []
                for elem in raw_vec:
                    if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                        raise TypeError("non-numeric embedding component")
                    float_vec.append(float(elem))
                norm_vec = list(l2_normalize(float_vec))
            except (TypeError, ValueError) as exc:
                raise SemanticUnavailableError(
                    "external embedding API returned invalid vector"
                ) from exc
            ordered_items.append((idx_val, norm_vec))

        if len(seen_indices) != expected_count:
            raise SemanticUnavailableError("external embedding API returned invalid index")

        ordered_items.sort(key=lambda pair: pair[0])
        vectors = [vec for _, vec in ordered_items]
        dims = {len(v) for v in vectors}
        if len(dims) != 1:
            raise SemanticUnavailableError("external embedding API returned inconsistent dims")
        dim_val = next(iter(dims))
        with self._lock:
            if self._cached_dim is not None and self._cached_dim != dim_val:
                raise SemanticUnavailableError("external embedding API changed output dimension")
            self._cached_dim = dim_val
        return vectors

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        purpose: EmbeddingPurpose,
        priority: InferencePriority = "interactive",
    ) -> list[list[float]]:
        del priority
        if not texts:
            return []
        if purpose == "query" and self.query_prefix:
            prepared = [f"{self.query_prefix}{t}" for t in texts]
        else:
            prepared = list(texts)

        all_vectors: list[list[float]] = []
        for start in range(0, len(prepared), self.max_batch_size):
            batch = prepared[start : start + self.max_batch_size]
            all_vectors.extend(self._post_batch(batch))
        return all_vectors

    def vector_space_signature(self) -> VectorSpaceSignature:
        with self._lock:
            if self._cached_signature is not None:
                return self._cached_signature
        from chat_archive.server.semantic.canary import CANARY_PROBE_TEXT

        vectors = self.embed_texts([CANARY_PROBE_TEXT], purpose="passage", priority="interactive")
        sig = build_signature(
            model_family=self.effective_model_family,
            dim=len(vectors[0]),
            pooling=self.pooling,
            norm=self.norm,
            canary_vector=vectors[0],
        )
        with self._lock:
            self._cached_dim = sig.dim
            self._cached_signature = sig
        return sig

    def unload_if_idle(self, *, max_idle_seconds: float = 300.0) -> bool:
        del max_idle_seconds
        return False

    def close(self) -> None:
        return None


__all__ = [
    "DEFAULT_MIN_FREE_DISK_BYTES",
    "DEFAULT_MODEL_MIRROR_URL",
    "EmbeddingProvider",
    "ModelArtifactManager",
    "OnnxModelSpec",
    "OnnxBgeBaseProvider",
    "OpenAICompatibleApiProvider",
    "PINNED_BGE_BASE_ZH_MODEL_BYTES",
    "PINNED_BGE_BASE_ZH_MODEL_SHA256",
    "PINNED_BGE_BASE_ZH_REPO",
    "PINNED_BGE_BASE_ZH_TOKENIZER_BYTES",
    "PINNED_BGE_BASE_ZH_TOKENIZER_SHA256",
    "validate_openai_endpoint_url",
]
