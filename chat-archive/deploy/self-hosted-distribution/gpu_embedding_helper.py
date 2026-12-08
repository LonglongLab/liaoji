"""Standalone OpenAI-compatible GPU embedding relay for 聊册 (Liaoji) self-hosted server.

Run this single-file script on a host with a GPU (CUDA / MPS) or dedicated CPU
and point the self-hosted server's external embedding configuration at it
(e.g. ``http://<gpu-host>:8000``).

Example usage::

    pip install torch transformers
    export GPU_EMBEDDING_API_KEY="<your-bearer-token>"
    python gpu_embedding_helper.py --host 0.0.0.0 --port 8000 --model BAAI/bge-base-zh-v1.5

Design notes:
- Zero imports from ``chat_archive`` (fully standalone).
- Encodes incoming texts verbatim without prepending a query prefix, because
  ``OpenAICompatibleApiProvider`` prepends ``BGE_BASE_ZH_QUERY_PREFIX`` on query
  requests before calling ``/v1/embeddings``.
- Uses ``[CLS]`` pooling and L2 normalization by default to remain vector-space
  compatible (canary cosine >= 0.99) with the built-in ``BAAI/bge-base-zh-v1.5``
  ONNX provider.
- Never logs input texts, prompts, or Bearer tokens.
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal, Protocol, cast

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_MODEL = "BAAI/bge-base-zh-v1.5"
DEFAULT_API_KEY_ENV = "GPU_EMBEDDING_API_KEY"
DEFAULT_BATCH_SIZE = 64
DEFAULT_MAX_LENGTH = 512
MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024

PoolingMode = Literal["cls", "mean"]
DeviceChoice = Literal["auto", "cuda", "mps", "cpu"]
DtypeChoice = Literal["auto", "fp16", "fp32"]

LOGGER = logging.getLogger("gpu_embedding_helper")

EmbedFn = Callable[[Sequence[str]], Sequence[Sequence[float]]]


class _NoGradContext(Protocol):
    def __enter__(self) -> object: ...
    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> object: ...


class _TensorLike(Protocol):
    def to(self, device: object) -> _TensorLike: ...
    def detach(self) -> _TensorLike: ...
    def cpu(self) -> _TensorLike: ...
    def float(self) -> _TensorLike: ...
    def tolist(self) -> list[Any]: ...
    def sum(self, dim: int | None = None, keepdim: bool = False) -> _TensorLike: ...
    def unsqueeze(self, dim: int) -> _TensorLike: ...
    def clamp(self, min: float | None = None) -> _TensorLike: ...
    def __getitem__(self, key: object) -> _TensorLike: ...
    def __mul__(self, other: object) -> _TensorLike: ...
    def __truediv__(self, other: object) -> _TensorLike: ...


class _ModelOutputLike(Protocol):
    @property
    def last_hidden_state(self) -> _TensorLike: ...


class _TorchCudaLike(Protocol):
    def is_available(self) -> bool: ...


class _TorchBackendsMpsLike(Protocol):
    def is_available(self) -> bool: ...


class _TorchBackendsLike(Protocol):
    @property
    def mps(self) -> _TorchBackendsMpsLike: ...


class _TorchNnFunctionalLike(Protocol):
    def normalize(self, input: _TensorLike, p: float = 2.0, dim: int = 1) -> _TensorLike: ...


class _TorchNnLike(Protocol):
    @property
    def functional(self) -> _TorchNnFunctionalLike: ...


class _TorchModuleLike(Protocol):
    @property
    def float16(self) -> object: ...

    @property
    def float32(self) -> object: ...

    @property
    def cuda(self) -> _TorchCudaLike: ...

    @property
    def backends(self) -> _TorchBackendsLike: ...

    @property
    def nn(self) -> _TorchNnLike: ...

    def inference_mode(self) -> _NoGradContext: ...


class _HfTokenizerLike(Protocol):
    def __call__(
        self,
        texts: list[str],
        *,
        padding: bool,
        truncation: bool,
        max_length: int,
        return_tensors: str,
    ) -> dict[str, _TensorLike]: ...


class _HfModelLike(Protocol):
    def to(self, device: object) -> _HfModelLike: ...
    def eval(self) -> _HfModelLike: ...
    def __call__(self, **kwargs: _TensorLike) -> _ModelOutputLike: ...


class _AutoTokenizerClassLike(Protocol):
    def from_pretrained(self, model_name_or_path: str) -> _HfTokenizerLike: ...


class _AutoModelClassLike(Protocol):
    def from_pretrained(
        self,
        model_name_or_path: str,
        *,
        torch_dtype: object = None,
    ) -> _HfModelLike: ...


class _TransformersModuleLike(Protocol):
    @property
    def AutoTokenizer(self) -> _AutoTokenizerClassLike: ...

    @property
    def AutoModel(self) -> _AutoModelClassLike: ...


@dataclass(frozen=True, slots=True)
class HelperConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    model: str = DEFAULT_MODEL
    device: DeviceChoice = "auto"
    dtype: DtypeChoice = "auto"
    api_key: str | None = None
    batch_size: int = DEFAULT_BATCH_SIZE
    max_length: int = DEFAULT_MAX_LENGTH
    normalize: bool = True
    pooling: PoolingMode = "cls"


def _load_torch_and_transformers() -> tuple[_TorchModuleLike, _TransformersModuleLike]:
    try:
        import torch  # type: ignore[import-not-found]
        import transformers  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "PyTorch and HuggingFace Transformers are required for GPU embedding inference. "
            "Install them with: pip install torch transformers"
        ) from exc
    return cast(_TorchModuleLike, torch), cast(_TransformersModuleLike, transformers)


def _resolve_device(torch_mod: _TorchModuleLike, requested: DeviceChoice) -> str:
    if requested != "auto":
        return requested
    if torch_mod.cuda.is_available():
        return "cuda"
    mps_backend = getattr(getattr(torch_mod, "backends", None), "mps", None)
    if mps_backend is not None and mps_backend.is_available():
        return "mps"
    return "cpu"


def _resolve_dtype_name(device: str, requested: DtypeChoice) -> Literal["fp16", "fp32"]:
    if requested != "auto":
        return requested
    return "fp16" if device == "cuda" else "fp32"


def l2_normalize_vector(values: Sequence[float]) -> list[float]:
    """L2-normalize a numeric vector, rejecting non-finite or zero-norm vectors."""
    floats = [float(v) for v in values]
    if not floats:
        raise ValueError("embedding vector must not be empty")
    if any(not math.isfinite(v) for v in floats):
        raise ValueError("embedding vector contains non-finite values")
    norm_sq = sum(v * v for v in floats)
    if norm_sq <= 0.0:
        raise ValueError("embedding vector has zero norm")
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return [v * inv_norm for v in floats]


class TransformersEmbedder:
    """Thread-safe lazy Transformers/PyTorch embedding runner."""

    def __init__(self, config: HelperConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._tokenizer: _HfTokenizerLike | None = None
        self._model: _HfModelLike | None = None
        self._resolved_device: str | None = None
        self._resolved_dtype: str | None = None

    @property
    def device_label(self) -> str:
        return self._resolved_device or self._config.device

    @property
    def dtype_label(self) -> str:
        return self._resolved_dtype or self._config.dtype

    def _ensure_loaded(
        self,
    ) -> tuple[_TorchModuleLike, _HfTokenizerLike, _HfModelLike, str]:
        with self._lock:
            torch_mod, transformers_mod = _load_torch_and_transformers()
            if self._tokenizer is not None and self._model is not None and self._resolved_device:
                return torch_mod, self._tokenizer, self._model, self._resolved_device

            device = _resolve_device(torch_mod, self._config.device)
            dtype_name = _resolve_dtype_name(device, self._config.dtype)
            torch_dtype = torch_mod.float16 if dtype_name == "fp16" else torch_mod.float32

            tokenizer = transformers_mod.AutoTokenizer.from_pretrained(self._config.model)
            model = transformers_mod.AutoModel.from_pretrained(
                self._config.model,
                torch_dtype=torch_dtype,
            )
            model = model.to(device).eval()

            self._tokenizer = tokenizer
            self._model = model
            self._resolved_device = device
            self._resolved_dtype = dtype_name
            LOGGER.info(
                "loaded embedding model=%s device=%s dtype=%s pooling=%s",
                self._config.model,
                device,
                dtype_name,
                self._config.pooling,
            )
            return torch_mod, tokenizer, model, device

    def __call__(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        torch_mod, tokenizer, model, device = self._ensure_loaded()
        batch_size = max(1, self._config.batch_size)
        indexed = sorted(enumerate(texts), key=lambda pair: len(pair[1]))
        ordered: list[list[float] | None] = [None] * len(texts)

        with self._lock, torch_mod.inference_mode():
            for start in range(0, len(indexed), batch_size):
                chunk_pairs = indexed[start : start + batch_size]
                batch = [text for _, text in chunk_pairs]
                encoded = tokenizer(
                    batch,
                    padding=True,
                    truncation=True,
                    max_length=self._config.max_length,
                    return_tensors="pt",
                )
                model_inputs = {name: tensor.to(device) for name, tensor in encoded.items()}
                outputs = model(**model_inputs)
                hidden = outputs.last_hidden_state

                if self._config.pooling == "cls":
                    pooled = hidden[:, 0]
                else:
                    mask = model_inputs["attention_mask"].unsqueeze(-1).float()
                    summed = (hidden.float() * mask).sum(dim=1)
                    counts = mask.sum(dim=1).clamp(min=1e-9)
                    pooled = summed / counts

                if self._config.normalize:
                    pooled = torch_mod.nn.functional.normalize(pooled, p=2.0, dim=1)

                rows = pooled.detach().cpu().float().tolist()
                for (orig_idx, _), row in zip(chunk_pairs, rows, strict=True):
                    ordered[orig_idx] = [float(x) for x in cast(list[float], row)]

        all_vectors: list[list[float]] = []
        for vec in ordered:
            if vec is None:
                raise RuntimeError("missing vector in dynamic batch output")
            all_vectors.append(vec)
        return all_vectors


class EmbeddingService:
    """Request validation, auth verification, and embedding dispatch."""

    def __init__(
        self,
        config: HelperConfig,
        *,
        embed_fn: EmbedFn | None = None,
    ) -> None:
        self.config = config
        self._owned_embedder: TransformersEmbedder | None = None
        if embed_fn is None:
            self._owned_embedder = TransformersEmbedder(config)
            self._embed_fn: EmbedFn = self._owned_embedder
        else:
            self._embed_fn = embed_fn

    def health_payload(self) -> dict[str, object]:
        device = (
            self._owned_embedder.device_label
            if self._owned_embedder is not None
            else self.config.device
        )
        dtype = (
            self._owned_embedder.dtype_label
            if self._owned_embedder is not None
            else self.config.dtype
        )
        return {
            "status": "ok",
            "model": self.config.model,
            "device": device,
            "dtype": dtype,
            "pooling": self.config.pooling,
            "normalize": self.config.normalize,
        }

    def check_authorization(self, auth_header: str | None) -> bool:
        expected = self.config.api_key
        if not expected:
            return True
        if not auth_header:
            return False
        scheme, sep, token = auth_header.partition(" ")
        if sep != " " or scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(token.strip(), expected)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raw_vectors = self._embed_fn(texts)
        if len(raw_vectors) != len(texts):
            raise RuntimeError(
                f"embedder returned {len(raw_vectors)} vectors for {len(texts)} inputs"
            )
        result: list[list[float]] = []
        for vec in raw_vectors:
            if self.config.normalize:
                result.append(l2_normalize_vector(vec))
            else:
                result.append([float(v) for v in vec])
        return result


class _ValidationError(ValueError):
    """Raised when an incoming HTTP payload violates the embeddings contract."""


def _parse_embedding_request(body: bytes) -> tuple[list[str], str | None]:
    try:
        parsed_obj: object = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _ValidationError("request body must be valid UTF-8 JSON") from exc

    if not isinstance(parsed_obj, dict):
        raise _ValidationError("request body must be a JSON object")
    payload = cast(dict[str, object], parsed_obj)

    encoding_format = payload.get("encoding_format")
    if encoding_format is not None and encoding_format != "float":
        raise _ValidationError("encoding_format must be 'float' when provided")

    model_obj = payload.get("model")
    requested_model: str | None = None
    if model_obj is not None:
        if not isinstance(model_obj, str) or not model_obj.strip():
            raise _ValidationError("model must be a non-empty string when provided")
        requested_model = model_obj.strip()

    raw_input = payload.get("input")
    if isinstance(raw_input, str):
        if not raw_input:
            raise _ValidationError("input string must not be empty")
        return [raw_input], requested_model

    if isinstance(raw_input, list):
        items = cast(list[object], raw_input)
        if not items:
            raise _ValidationError("input list must not be empty")
        texts: list[str] = []
        for item in items:
            if not isinstance(item, str):
                raise _ValidationError("input list must contain only strings")
            texts.append(item)
        return texts, requested_model

    raise _ValidationError("input must be a non-empty string or non-empty list of strings")


def make_handler_class(service: EmbeddingService) -> type[BaseHTTPRequestHandler]:
    """Create a request handler bound to `service`."""

    class _EmbeddingHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            # Suppress default BaseHTTPRequestHandler stderr logging so paths/headers never leak.
            del format, args

        def _send_json(
            self,
            status: HTTPStatus,
            payload: dict[str, object],
            *,
            extra_headers: dict[str, str] | None = None,
            force_close: bool = False,
        ) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req_conn = (self.headers.get("Connection") or "").lower()
            keep_alive = (
                not force_close
                and self.request_version == "HTTP/1.1"
                and "close" not in req_conn
            )
            self.close_connection = not keep_alive
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "keep-alive" if keep_alive else "close")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for name, value in extra_headers.items():
                    self.send_header(name, value)
            self.end_headers()
            self.wfile.write(raw)

        def _send_error_json(
            self,
            status: HTTPStatus,
            message: str,
            *,
            error_type: str = "invalid_request_error",
            extra_headers: dict[str, str] | None = None,
            force_close: bool = False,
        ) -> None:
            self._send_json(
                status,
                {"error": {"message": message, "type": error_type}},
                extra_headers=extra_headers,
                force_close=force_close,
            )

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send_json(HTTPStatus.OK, service.health_payload())
                LOGGER.info("GET /health status=%d", int(HTTPStatus.OK))
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self) -> None:
            started = time.monotonic()
            path = self.path.split("?", 1)[0]
            if path not in ("/v1/embeddings", "/embeddings"):
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found", force_close=True)
                return

            if not service.check_authorization(self.headers.get("Authorization")):
                raw_len = self.headers.get("Content-Length")
                if raw_len is not None and raw_len.isdigit():
                    pending_bytes = int(raw_len)
                    if 0 < pending_bytes <= 65536:
                        _ = self.rfile.read(pending_bytes)
                elapsed_ms = int((time.monotonic() - started) * 1000)
                LOGGER.warning(
                    "POST %s status=%d elapsed_ms=%d",
                    path,
                    int(HTTPStatus.UNAUTHORIZED),
                    elapsed_ms,
                )
                self._send_error_json(
                    HTTPStatus.UNAUTHORIZED,
                    "unauthorized",
                    error_type="authentication_error",
                    extra_headers={"WWW-Authenticate": "Bearer"},
                    force_close=True,
                )
                return

            raw_length = self.headers.get("Content-Length")
            if raw_length is None or not raw_length.isdigit():
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    "valid Content-Length is required",
                    force_close=True,
                )
                return
            content_length = int(raw_length)
            if content_length <= 0 or content_length > MAX_REQUEST_BODY_BYTES:
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    f"Content-Length must be between 1 and {MAX_REQUEST_BODY_BYTES} bytes",
                    force_close=True,
                )
                return

            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    "incomplete request body",
                    force_close=True,
                )
                return

            try:
                texts, requested_model = _parse_embedding_request(body)
            except _ValidationError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                LOGGER.info(
                    "POST %s count=0 status=%d elapsed_ms=%d",
                    path,
                    int(HTTPStatus.BAD_REQUEST),
                    elapsed_ms,
                )
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                return

            try:
                vectors = service.embed(texts)
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                LOGGER.error(
                    "POST %s count=%d status=%d elapsed_ms=%d error_type=%s",
                    path,
                    len(texts),
                    int(HTTPStatus.INTERNAL_SERVER_ERROR),
                    elapsed_ms,
                    type(exc).__name__,
                )
                self._send_error_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "embedding inference failed",
                    error_type="server_error",
                )
                return

            dim = len(vectors[0]) if vectors else 0
            elapsed_ms = int((time.monotonic() - started) * 1000)
            LOGGER.info(
                "POST %s count=%d dim=%d status=%d elapsed_ms=%d",
                path,
                len(texts),
                dim,
                int(HTTPStatus.OK),
                elapsed_ms,
            )
            response_model = requested_model or service.config.model
            self._send_json(
                HTTPStatus.OK,
                {
                    "object": "list",
                    "data": [
                        {"object": "embedding", "index": idx, "embedding": vec}
                        for idx, vec in enumerate(vectors)
                    ],
                    "model": response_model,
                    "usage": {"prompt_tokens": 0, "total_tokens": 0},
                },
            )

    return _EmbeddingHandler


def create_server(
    config: HelperConfig,
    *,
    embed_fn: EmbedFn | None = None,
) -> ThreadingHTTPServer:
    """Construct a bound `ThreadingHTTPServer` for the GPU embedding relay."""
    service = EmbeddingService(config, embed_fn=embed_fn)
    handler_cls = make_handler_class(service)
    return ThreadingHTTPServer((config.host, config.port), handler_cls)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Standalone OpenAI-compatible /v1/embeddings GPU relay for 聊册 (Liaoji). "
            "Pass --host 0.0.0.0 when exposing to a trusted LAN."
        ),
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST}; pass 0.0.0.0 for LAN access).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Listen port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"HuggingFace model ID or local path (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--device",
        choices=("auto", "cuda", "mps", "cpu"),
        default="auto",
        help="Execution device (default: auto).",
    )
    parser.add_argument(
        "--dtype",
        choices=("auto", "fp16", "fp32"),
        default="auto",
        help="Model precision (default: auto -> fp16 on CUDA, fp32 otherwise).",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Optional Bearer token required on /v1/embeddings (overrides --api-key-env).",
    )
    parser.add_argument(
        "--api-key-env",
        default=DEFAULT_API_KEY_ENV,
        help=f"Environment variable name for optional Bearer token (default: {DEFAULT_API_KEY_ENV}).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Inference batch size (default: {DEFAULT_BATCH_SIZE}).",
    )
    parser.add_argument(
        "--max-length",
        type=int,
        default=DEFAULT_MAX_LENGTH,
        help=f"Maximum tokenizer sequence length (default: {DEFAULT_MAX_LENGTH}).",
    )
    parser.add_argument(
        "--normalize",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="L2-normalize output embeddings (default: enabled).",
    )
    parser.add_argument(
        "--pooling",
        choices=("cls", "mean"),
        default="cls",
        help="Token pooling strategy (default: cls, matching BGE models).",
    )
    return parser


def parse_config(argv: Sequence[str] | None = None) -> HelperConfig:
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    api_key = args.api_key if args.api_key is not None else (os.environ.get(args.api_key_env) or None)
    if args.batch_size <= 0:
        raise ValueError("--batch-size must be positive")
    if args.max_length <= 0:
        raise ValueError("--max-length must be positive")
    if args.port < 0 or args.port > 65535:
        raise ValueError("--port must be between 0 and 65535")
    return HelperConfig(
        host=str(args.host),
        port=int(args.port),
        model=str(args.model),
        device=cast(DeviceChoice, args.device),
        dtype=cast(DtypeChoice, args.dtype),
        api_key=api_key,
        batch_size=int(args.batch_size),
        max_length=int(args.max_length),
        normalize=bool(args.normalize),
        pooling=cast(PoolingMode, args.pooling),
    )


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = parse_config(argv)
    server = create_server(config)
    bound_host, bound_port = server.server_address[:2]
    LOGGER.info(
        "gpu_embedding_helper listening on %s:%s model=%s auth=%s",
        bound_host,
        bound_port,
        config.model,
        "bearer" if config.api_key else "disabled",
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("shutting down gpu_embedding_helper")
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
