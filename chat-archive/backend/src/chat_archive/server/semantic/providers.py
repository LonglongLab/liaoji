"""Embedding providers, URL/SSRF validation, and atomic ONNX artifact downloads."""

from __future__ import annotations

import contextlib
import gc
import hashlib
import ipaddress
import os
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import IO, Any, Protocol, cast

from chat_archive.http_utils import RejectRedirectHandler
from chat_archive.semantic.canary import CANARY_PROBE_TEXT, build_signature, l2_normalize
from chat_archive.semantic.models import (
    BGE_BASE_ZH_DIM,
    BGE_BASE_ZH_MODEL_FAMILY,
    BGE_BASE_ZH_NORM,
    BGE_BASE_ZH_POOLING,
    BGE_BASE_ZH_QUERY_PREFIX,
    BGE_BASE_ZH_VECTOR_SPACE_ID,
    EmbeddingPurpose,
    InferencePriority,
    ModelDownloadProgress,
    SemanticConfigInvalidError,
    SemanticModelDownloadError,
    SemanticUnavailableError,
    VectorSpaceSignature,
)
from chat_archive.semantic.openai_provider import (
    EmbeddingProvider,
    OpenAICompatibleApiProvider,
    validate_openai_endpoint_url,
)
from chat_archive.semantic.openai_provider import (
    PublicRedirectRequest as _PublicRedirectRequest,
)
from chat_archive.semantic.openai_provider import (
    check_url_characters as _check_url_characters,
)
from chat_archive.semantic.openai_provider import (
    dial_endpoint as _dial_endpoint,  # noqa: F401 # pyright: ignore[reportUnusedImport]
)
from chat_archive.semantic.openai_provider import (
    endpoint_opener as _endpoint_opener,
)
from chat_archive.semantic.openai_provider import (
    is_blocked_metadata_or_reserved_ip as _is_blocked_metadata_or_reserved_ip,
)
from chat_archive.semantic.openai_provider import (
    is_lan_hostname as _is_lan_hostname,
)
from chat_archive.semantic.openai_provider import (
    is_non_canonical_ipv4_host as _is_non_canonical_ipv4_host,
)
from chat_archive.semantic.openai_provider import (
    is_private_or_loopback_ip as _is_private_or_loopback_ip,
)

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
_MAX_REDIRECTS = 5
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_CLOUD_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog"})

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


def _validate_download_url(
    url: str,
    *,
    allow_insecure_test_urls: bool = False,
    reject_private_hosts: bool | None = None,
) -> str:
    effective_reject_private = (
        (not allow_insecure_test_urls) if reject_private_hosts is None else reject_private_hosts
    )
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
        if effective_reject_private and _is_private_or_loopback_ip(ip_obj):
            raise SemanticModelDownloadError("model download redirect to private IP is blocked")
    else:
        if _is_non_canonical_ipv4_host(hostname):
            raise SemanticModelDownloadError("model download non-canonical IP is blocked")
        if effective_reject_private and (lowered in _LOOPBACK_HOSTS or _is_lan_hostname(lowered)):
            raise SemanticModelDownloadError("model download to private or loopback host is blocked")
    return cleaned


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
            reject_private_hosts=not self.spec.allow_insecure_test_urls,
        )
        self.model_dir.mkdir(parents=True, exist_ok=True)
        part_path = self.model_dir / f".{target_path.name}.{secrets.token_hex(6)}.part"
        opener = self._build_opener()
        # Scheme validated above (`https://` or explicit test-only `http://`).
        request_type = (
            urllib.request.Request
            if self.spec.allow_insecure_test_urls
            else _PublicRedirectRequest
        )
        req = request_type(validated_url, method="GET")  # noqa: S310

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
