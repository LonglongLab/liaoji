"""Shared pure-stdlib OpenAI-compatible embedding provider and URL/SSRF validation."""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Protocol, cast

from chat_archive.http_utils import RejectRedirectHandler
from chat_archive.semantic.canary import CANARY_PROBE_TEXT, build_signature, l2_normalize
from chat_archive.semantic.models import (
    EmbeddingPurpose,
    InferencePriority,
    SemanticBusyError,
    SemanticConfigInvalidError,
    SemanticUnavailableError,
    VectorSpaceSignature,
)
from chat_archive.tls_context import client_context

_MAX_OPENAI_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB
_MAX_URL_LENGTH = 512
_CSP_UNSAFE_CHARS = frozenset(';,"\'')
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_CLOUD_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog"})
_AWS_IPV6_METADATA = ipaddress.ip_network("fd00:ec2::254/128")
_LINK_LOCAL_V4 = ipaddress.ip_network("169.254.0.0/16")
_CGNAT_V4 = ipaddress.IPv4Network("100.64.0.0/10")  # Includes Alibaba Cloud IMDS 100.100.100.200/32
_NAT64_V6 = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_V6 = ipaddress.IPv6Network("64:ff9b:1::/48")
_LAN_V4 = tuple(
    ipaddress.IPv4Network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_LAN_V6 = ipaddress.IPv6Network("fc00::/7")

SemanticHostAllowEntry = str | ipaddress.IPv4Network | ipaddress.IPv6Network


class EmbeddingProvider(Protocol):
    """Protocol implemented by all embedding backends."""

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


def check_url_characters(raw_url: str, *, context: str) -> str:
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


def is_blocked_metadata_or_reserved_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None and is_blocked_metadata_or_reserved_ip(
            ip_obj.ipv4_mapped
        ):
            return True
        if ip_obj.sixtofour is not None or ip_obj.teredo is not None:
            return True
        if ip_obj in _AWS_IPV6_METADATA or ip_obj in _NAT64_V6 or ip_obj in _NAT64_LOCAL_V6:
            return True
    if ip_obj.is_multicast or ip_obj.is_unspecified or ip_obj.is_link_local or ip_obj.is_reserved:
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address) and (
        ip_obj in _LINK_LOCAL_V4 or ip_obj in _CGNAT_V4
    ):
        return True
    if not is_private_or_loopback_ip(ip_obj) and not ip_obj.is_global:
        return True
    return False


def is_private_or_loopback_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return is_private_or_loopback_ip(ip_obj.ipv4_mapped)
    if ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address):
        return ip_obj in _LAN_V6
    return any(ip_obj in network for network in _LAN_V4)


def is_non_canonical_ipv4_host(host: str) -> bool:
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


def is_lan_hostname(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    if lowered in _LOOPBACK_HOSTS or lowered.endswith(".localhost"):
        return True
    if lowered.endswith(".local") or lowered.endswith(".internal") or lowered.endswith(".lan"):
        return lowered not in _CLOUD_METADATA_HOSTS
    return "." not in lowered


def _is_private_target_allowed(
    hostname: str,
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
    allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None,
) -> bool:
    if allowed_private_hosts is None:
        return True
    lowered = hostname.lower().rstrip(".")
    for entry in allowed_private_hosts:
        if isinstance(entry, str) and entry == lowered:
            return True
    if ip_obj is not None:
        target: ipaddress.IPv4Address | ipaddress.IPv6Address = ip_obj
        if isinstance(target, ipaddress.IPv6Address) and target.ipv4_mapped is not None:
            target = target.ipv4_mapped
        for entry in allowed_private_hosts:
            if (
                isinstance(entry, (ipaddress.IPv4Network, ipaddress.IPv6Network))
                and target.version == entry.version
                and target in entry
            ):
                return True
    return False


def validate_openai_endpoint_url(
    base_url: str,
    *,
    allow_private_http: bool = True,
    allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None = None,
) -> str:
    """Validate an OpenAI-compatible embedding base URL.

    Allows HTTPS for non-metadata hosts, and HTTP only for loopback or private LAN hosts
    (when `allow_private_http=True`). When `allowed_private_hosts` is provided (not None),
    loopback/private/LAN hosts must match that allowlist. Rejects credentials, query,
    fragment, control chars, cloud metadata/CGNAT/NAT64 IPs, non-canonical IPv4 literals,
    and plaintext HTTP to public hosts.
    """
    cleaned = check_url_characters(base_url, context="embedding endpoint URL")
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
        if is_blocked_metadata_or_reserved_ip(ip_obj):
            raise SemanticConfigInvalidError("embedding endpoint IP is blocked")
        if is_private_or_loopback_ip(ip_obj) and not _is_private_target_allowed(
            lowered_host, ip_obj, allowed_private_hosts
        ):
            raise SemanticConfigInvalidError("embedding endpoint private host is not allowlisted")
        if scheme == "http":
            if ip_obj.is_loopback:
                pass
            elif allow_private_http and is_private_or_loopback_ip(ip_obj):
                pass
            else:
                raise SemanticConfigInvalidError(
                    "plaintext http embedding endpoint is allowed only for loopback or private LAN"
                )
    else:
        if is_non_canonical_ipv4_host(hostname):
            raise SemanticConfigInvalidError("embedding endpoint non-canonical IP is blocked")
        if is_lan_hostname(lowered_host) and not _is_private_target_allowed(
            lowered_host, None, allowed_private_hosts
        ):
            raise SemanticConfigInvalidError("embedding endpoint private host is not allowlisted")
        if scheme == "http":
            if lowered_host in _LOOPBACK_HOSTS:
                pass
            elif allow_private_http and is_lan_hostname(lowered_host):
                pass
            else:
                raise SemanticConfigInvalidError(
                    "plaintext http embedding endpoint is allowed only for loopback or private LAN"
                )

    return cleaned.rstrip("/")


def dial_endpoint(
    host: str,
    port: int,
    timeout: float | None,
    *,
    plaintext: bool,
    public_only: bool,
    source_address: tuple[str, int] | None = None,
    allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None = None,
) -> socket.socket:
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    for _, _, _, _, sockaddr in answers:
        address = ipaddress.ip_address(str(sockaddr[0]))
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if (
            is_blocked_metadata_or_reserved_ip(address)
            or (public_only and not address.is_global)
            or (plaintext and not is_private_or_loopback_ip(address))
            or (
                is_private_or_loopback_ip(address)
                and not _is_private_target_allowed(host, address, allowed_private_hosts)
            )
        ):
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


class EndpointHTTPConnection(http.client.HTTPConnection):
    source_address: tuple[str, int] | None

    def __init__(
        self,
        host: str,
        port: int | None = None,
        timeout: float | None = None,
        source_address: tuple[str, int] | None = None,
        blocksize: int = 8192,
        *,
        allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None = None,
    ) -> None:
        self._allowed_private_hosts = allowed_private_hosts
        if timeout is None:
            super().__init__(host, port=port, source_address=source_address, blocksize=blocksize)
        else:
            super().__init__(
                host,
                port=port,
                timeout=timeout,
                source_address=source_address,
                blocksize=blocksize,
            )

    def connect(self) -> None:
        self.sock = dial_endpoint(
            self.host,
            self.port,
            self.timeout,
            plaintext=True,
            public_only=False,
            source_address=self.source_address,
            allowed_private_hosts=self._allowed_private_hosts,
        )


class EndpointHTTPSConnection(http.client.HTTPSConnection):
    source_address: tuple[str, int] | None

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        timeout: float = 30.0,
        source_address: tuple[str, int] | None = None,
        blocksize: int = 8192,
        public_only: bool,
        allowed_private_hosts: Sequence[SemanticHostAllowEntry] | None = None,
    ) -> None:
        self._tls: ssl.SSLContext = client_context()
        self._public_only = public_only
        self._allowed_private_hosts = allowed_private_hosts
        super().__init__(
            host,
            port=port,
            timeout=timeout,
            context=self._tls,
            source_address=source_address,
            blocksize=blocksize,
        )

    def connect(self) -> None:
        raw = dial_endpoint(
            self.host,
            self.port,
            self.timeout,
            plaintext=False,
            public_only=self._public_only,
            source_address=self.source_address,
            allowed_private_hosts=self._allowed_private_hosts,
        )
        try:
            self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class PublicRedirectRequest(urllib.request.Request):
    """A model download redirect must resolve exclusively to public addresses."""


class _EndpointHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(EndpointHTTPConnection, req)


class _EndpointHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        connection = partial(
            EndpointHTTPSConnection,
            public_only=isinstance(req, PublicRedirectRequest),
        )
        return self.do_open(connection, req)


def endpoint_opener(redirects: urllib.request.HTTPRedirectHandler) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _EndpointHTTPHandler(),
        _EndpointHTTPSHandler(),
        redirects,
    )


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
    allowed_private_hosts: tuple[SemanticHostAllowEntry, ...] | None = None
    opener: urllib.request.OpenerDirector | None = field(default=None, repr=False)
    _semaphore: threading.BoundedSemaphore = field(init=False, repr=False)
    _lock: threading.Lock = field(init=False, repr=False)
    _pool_lock: threading.Lock = field(init=False, repr=False)
    _idle_conns: list[http.client.HTTPConnection] = field(init=False, repr=False)
    _parsed_scheme: str = field(init=False, repr=False)
    _parsed_host: str = field(init=False, repr=False)
    _parsed_port: int = field(init=False, repr=False)
    _parsed_path: str = field(init=False, repr=False)
    _cached_dim: int | None = field(init=False, default=None, repr=False)
    _cached_signature: VectorSpaceSignature | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        self.base_url = validate_openai_endpoint_url(
            self.base_url,
            allow_private_http=self.allow_private_http,
            allowed_private_hosts=self.allowed_private_hosts,
        )
        if not self.model.strip():
            raise SemanticConfigInvalidError("embedding model name must not be empty")
        if self.timeout_seconds <= 0:
            raise SemanticConfigInvalidError("timeout_seconds must be positive")
        if self.max_batch_size <= 0:
            raise SemanticConfigInvalidError("max_batch_size must be positive")
        if self.max_concurrency <= 0:
            raise SemanticConfigInvalidError("max_concurrency must be positive")
        parsed = urllib.parse.urlsplit(self.endpoint_url)
        self._parsed_scheme = parsed.scheme.lower()
        self._parsed_host = parsed.hostname or ""
        self._parsed_port = (
            parsed.port if parsed.port is not None else (443 if self._parsed_scheme == "https" else 80)
        )
        self._parsed_path = parsed.path or "/v1/embeddings"
        self._semaphore = threading.BoundedSemaphore(self.max_concurrency)
        self._lock = threading.Lock()
        self._pool_lock = threading.Lock()
        self._idle_conns = []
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
        return endpoint_opener(RejectRedirectHandler())

    def _new_keepalive_conn(self) -> http.client.HTTPConnection:
        if self._parsed_scheme == "https":
            return EndpointHTTPSConnection(
                self._parsed_host,
                self._parsed_port,
                timeout=self.timeout_seconds,
                public_only=False,
                allowed_private_hosts=self.allowed_private_hosts,
            )
        return EndpointHTTPConnection(
            self._parsed_host,
            self._parsed_port,
            timeout=self.timeout_seconds,
            allowed_private_hosts=self.allowed_private_hosts,
        )

    def _acquire_conn(self) -> tuple[http.client.HTTPConnection, bool]:
        with self._pool_lock:
            while self._idle_conns:
                conn = self._idle_conns.pop()
                if conn.sock is not None:
                    return conn, True
                conn.close()
        return self._new_keepalive_conn(), False

    def _release_conn(self, conn: http.client.HTTPConnection) -> None:
        with self._pool_lock:
            if conn.sock is not None and len(self._idle_conns) < self.max_concurrency:
                self._idle_conns.append(conn)
                return
        conn.close()

    def _send_via_keepalive(
        self,
        payload: bytes,
        headers: dict[str, str],
    ) -> tuple[int, bytes, str | None]:
        req_headers = dict(headers)
        req_headers["Connection"] = "keep-alive"
        for attempt in range(2):
            conn, reused = self._acquire_conn()
            keep_conn = False
            try:
                conn.request("POST", self._parsed_path, body=payload, headers=req_headers)
                resp = conn.getresponse()
                status = int(resp.status)
                retry_raw = resp.getheader("Retry-After")
                raw_body = resp.read(_MAX_OPENAI_RESPONSE_BYTES + 1)
                if len(raw_body) > _MAX_OPENAI_RESPONSE_BYTES:
                    raise SemanticUnavailableError(
                        "external embedding API response exceeded size limit"
                    )
                if 200 <= status < 300 and not resp.will_close:
                    keep_conn = True
                return status, raw_body, retry_raw
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                ConnectionResetError,
                BrokenPipeError,
            ) as exc:
                if reused and attempt == 0:
                    continue
                raise SemanticUnavailableError(
                    f"external embedding API transport failure ({type(exc).__name__})"
                ) from exc
            except (http.client.HTTPException, TimeoutError, OSError) as exc:
                raise SemanticUnavailableError(
                    f"external embedding API transport failure ({type(exc).__name__})"
                ) from exc
            finally:
                if keep_conn:
                    self._release_conn(conn)
                else:
                    conn.close()
        raise SemanticUnavailableError("external embedding API transport failure")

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

        if self.opener is None:
            with self._semaphore:
                status, raw_body, retry_raw = self._send_via_keepalive(payload, headers)
            if status == 429:
                retry_after = int(retry_raw) if retry_raw and retry_raw.isdigit() else 2
                raise SemanticBusyError(
                    "external embedding API rate limited",
                    retry_after=retry_after,
                )
            if status in (400, 401, 403, 404, 422):
                raise SemanticConfigInvalidError(
                    f"external embedding API rejected request (HTTP {status})"
                )
            if status < 200 or status >= 300:
                raise SemanticUnavailableError(
                    f"external embedding API failed (HTTP {status})"
                )
        else:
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

        if len(prepared) <= self.max_batch_size:
            return self._post_batch(prepared)

        # Sort by text length across multi-batch calls to minimize GPU padding waste,
        # while restoring exact caller input order on return.
        indexed = sorted(enumerate(prepared), key=lambda pair: len(pair[1]))
        batches: list[list[tuple[int, str]]] = [
            indexed[start : start + self.max_batch_size]
            for start in range(0, len(indexed), self.max_batch_size)
        ]
        results: list[list[float] | None] = [None] * len(prepared)

        if self.max_concurrency > 1 and len(batches) > 1:
            worker_count = min(self.max_concurrency, len(batches))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                futures = [
                    (batch, pool.submit(self._post_batch, [text for _, text in batch]))
                    for batch in batches
                ]
                for batch, fut in futures:
                    vecs = fut.result()
                    for (orig_idx, _), vec in zip(batch, vecs, strict=True):
                        results[orig_idx] = vec
        else:
            for batch in batches:
                vecs = self._post_batch([text for _, text in batch])
                for (orig_idx, _), vec in zip(batch, vecs, strict=True):
                    results[orig_idx] = vec

        final: list[list[float]] = []
        for vec in results:
            if vec is None:
                raise SemanticUnavailableError("external embedding API returned incomplete batch")
            final.append(vec)
        return final

    def vector_space_signature(self) -> VectorSpaceSignature:
        with self._lock:
            if self._cached_signature is not None:
                return self._cached_signature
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
        with self._pool_lock:
            conns = list(self._idle_conns)
            self._idle_conns.clear()
        for conn in conns:
            conn.close()


__all__ = [
    "EmbeddingProvider",
    "EndpointHTTPConnection",
    "EndpointHTTPSConnection",
    "OpenAICompatibleApiProvider",
    "PublicRedirectRequest",
    "SemanticHostAllowEntry",
    "check_url_characters",
    "dial_endpoint",
    "endpoint_opener",
    "is_blocked_metadata_or_reserved_ip",
    "is_lan_hostname",
    "is_non_canonical_ipv4_host",
    "is_private_or_loopback_ip",
    "validate_openai_endpoint_url",
]
