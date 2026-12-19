"""One kept-alive HTTP connection, shared by the outbound remote transports.

Both outbound transports talk to the same host, many times, in a loop: sync
posts a hundred batches per run, attachment upload spends four-plus requests on
every file. Opening a socket per request throws away a TCP and a TLS handshake
every time — measured at 166 ms + 194 ms against the real deployment — and
makes every payload climb out of TCP slow start again.

They share this client rather than each growing their own pooling, so there is
one place where "is this connection still good", "may I re-send that", and
"which proxy would urllib have used" are answered.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import queue
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import IO, cast

from chat_archive.domain.client_info import SYNC_CLIENT_HEADER, SyncClientInfo
from chat_archive.tls_context import client_context

ConnectionFactory = Callable[[], http.client.HTTPConnection]
ErrorFactory = Callable[[str], Exception]

# Statuses the caller may sensibly try again. Both transports have always used
# this same set; only the place it is read from moved.
_RETRYABLE_STATUSES = frozenset({408, 409, 425, 429})

# 建连与读应答是两件事，所以是两个超时（PSU-2.98）。
#
# 一个数同时管两件事，就只能取两者里更宽的那个：2026-09-07 的写瘫里客户端每次
# 都干等 31 秒才放弃，而那 31 秒里 30 秒是在等一个**已经连上**的服务端说话。
# 跨境 TCP+TLS 实测 166 ms + 194 ms——建连 10 秒是 25 倍冗余，真连不上时 10 秒
# 就该认输；批次的服务端 duration 中位数 0.94 s，读 90 秒是 95 倍。
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_READ_TIMEOUT_SECONDS = 90.0

# 503 的两种意思，客户端要分得开（PSU-2.98）。
#
# 「远程忙，稍后再来」和「远程不可用」对用户是两句话、两种处置，而传输层此前
# 把 5xx 一律压成 `REMOTE_RETRYABLE`，于是那句区分在到达界面之前就没了。响应体
# 本来就已经读完了，多认一个错误码不多花一次往返。
_BUSY_ERROR_CODE = "REMOTE_BUSY"

# 409 里有一种**重放多少次都不会好**（PSU-2.164）：服务端说这一批的本地序号与它
# 记的游标接不上。2026-09-20 一份带着同一设备令牌的档案拷贝抢先推了 8 条，本机那
# 一批从此每轮 4 次撞同一个 409，界面上却是「远程不可用」。以本名抛、不算可重试；
# 其余 409 照旧——附件那几条路对任何错误都是记下代号下一轮再来，不按代号分支。
_SYNC_CONFLICT_ERROR_CODE = "SYNC_CONFLICT"


def _body_error_code(payload: bytes) -> object:
    """响应体里 `error.code` 那个值，读不出来就是 None。"""
    try:
        decoded = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(decoded, Mapping):
        return None
    error = cast(Mapping[str, object], decoded).get("error")
    if not isinstance(error, Mapping):
        return None
    return cast(Mapping[str, object], error).get("code")


def classify_http_error_origin(
    status: int | None,
    content_type: str | None,
    payload: bytes | None,
    *,
    is_object_storage: bool = False,
) -> tuple[str, str]:
    """Classify a remote HTTP failure without reading PII or payload text (PSU-2.337).

    Returns `(origin_layer, content_kind)`:
    - `remote_app`: JSON response matching Liaoji's own error contract;
    - `reverse_proxy`: non-contract HTML or gateway/WAF status (403/413/502/503/504);
    - `object_storage`: direct object-storage upload/download failure;
    - `transport`: connection, DNS, timeout, or TLS failure before HTTP response.
    """
    if status is None:
        return ("transport", "empty")
    raw = payload or b""
    ctype = (content_type or "").lower()
    if not raw:
        content_kind = "empty"
    elif _body_error_code(raw) is not None:
        content_kind = "json_contract"
    else:
        head = raw[:64].lstrip().lower()
        if "html" in ctype or head.startswith((b"<!doctype html", b"<html")):
            content_kind = "html_page"
        elif "json" in ctype:
            content_kind = "json_other"
        elif ctype.startswith("text/") or "xml" in ctype:
            content_kind = "plain_text"
        else:
            content_kind = "binary"
    if is_object_storage:
        origin_layer = "object_storage"
    elif content_kind == "json_contract":
        origin_layer = "remote_app"
    elif content_kind == "html_page" or status in {403, 413, 502, 503, 504}:
        origin_layer = "reverse_proxy"
    else:
        origin_layer = "unknown"
    return (origin_layer, content_kind)


def _attach_origin(
    exc: Exception,
    *,
    origin_layer: str,
    content_kind: str,
    http_status: int | None = None,
) -> Exception:
    meta: dict[str, str | int] = {
        "origin_layer": origin_layer,
        "content_kind": content_kind,
    }
    if http_status is not None:
        meta["http_status"] = int(http_status)
    with contextlib.suppress(AttributeError, TypeError):
        setattr(exc, "diagnostic_origin", meta)
    return exc


def _retryable_code(status: int, payload: bytes) -> str:
    """一个可重试的失败该叫什么。

    只对 503 去读响应体：别的可重试状态（408/409/425/429）没有这层区分，而
    为它们解析一次 JSON 只是白花钱。解析不出来就退回 `REMOTE_RETRYABLE`——
    错误码是给人读的一条线索，不是协议的一部分，猜不出来就别猜。
    """
    if status != 503:
        return "REMOTE_RETRYABLE"
    code = _body_error_code(payload)
    return _BUSY_ERROR_CODE if code == _BUSY_ERROR_CODE else "REMOTE_RETRYABLE"


class PooledHttpClient:
    """Requests to one origin over a connection held open between them.

    Not thread-safe: one connection cannot serve two callers at once. Both
    owners serialise their runs behind a lock already; this makes that a
    property of the object rather than an accident.
    """

    def __init__(
        self,
        base_url: str,
        *,
        device_token: str,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        read_timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS,
        error: ErrorFactory,
        connection_factory: ConnectionFactory | None = None,
        client_info: SyncClientInfo | None = None,
        is_object_storage: bool = False,
    ) -> None:
        if connect_timeout_seconds <= 0 or read_timeout_seconds <= 0:
            raise ValueError("both timeouts must be positive")
        self._device_token = device_token
        self._client_headers = {} if client_info is None else {SYNC_CLIENT_HEADER: client_info.header_value()}
        self._connect_timeout_seconds = connect_timeout_seconds
        self._read_timeout_seconds = read_timeout_seconds
        self._error = error
        self._is_object_storage = is_object_storage
        parsed = urllib.parse.urlparse(base_url)
        # Callers validate the base URL first (`validate_remote_base_url`), so
        # credentials, query and fragment are already refused; a path prefix
        # may still be there and belongs in front of every path.
        self._secure = parsed.scheme == "https"
        self._host = parsed.hostname or ""
        self._port = parsed.port
        self.path_prefix = parsed.path
        self._connection_factory = connection_factory or self._open_connection
        self._connection: http.client.HTTPConnection | None = None

    def _proxy(self) -> tuple[str, int] | None:
        """The proxy urllib would have used for this host, or None.

        Read through ``urllib.request`` on purpose. Dropping urllib for a
        pooled connection must not quietly move token-bearing traffic onto a
        different network path: the machine that runs the real drains has an
        ``HTTPS_PROXY`` set, and a build that silently connected direct instead
        would work right up until it met a network where direct is the blocked
        route. ``getproxies`` and ``proxy_bypass`` are the same two functions
        urllib consulted, so ``NO_PROXY`` keeps meaning what it meant.
        """
        configured = urllib.request.getproxies().get("https" if self._secure else "http")
        if not configured or urllib.request.proxy_bypass(self._host):
            return None
        parsed = urllib.parse.urlparse(configured)
        host = parsed.hostname
        if host is None:
            return None
        return host, parsed.port or (443 if parsed.scheme == "https" else 80)

    def _open_connection(self) -> http.client.HTTPConnection:
        proxy = self._proxy()
        default_port = 443 if self._secure else 80
        host, port = proxy if proxy is not None else (self._host, self._port or default_port)
        if not self._secure:
            connection: http.client.HTTPConnection = http.client.HTTPConnection(
                host, port, timeout=self._connect_timeout_seconds
            )
        else:
            connection = http.client.HTTPSConnection(
                host,
                port,
                # 共用的那一份（PSU-2.148），不再每条连接重读证书库。
                context=client_context(),
                timeout=self._connect_timeout_seconds,
            )
        if proxy is not None:
            # CONNECT first, then TLS to the real host inside the tunnel:
            # `HTTPSConnection.connect` wraps the socket with the tunnel host as
            # `server_hostname`, so the certificate is still checked against the
            # peer we meant to reach, not the proxy. The tunnel is what is kept
            # alive.
            connection.set_tunnel(self._host, self._port or default_port)
        return connection

    def close(self) -> None:
        """Release the pooled connection. Safe to call more than once."""
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                # Already broken; the point of closing was to stop using it.
                pass

    def default_headers(self, *, has_body: bool) -> dict[str, str]:
        headers = {
            **self._client_headers,
            "Accept": "application/json",
            "Authorization": f"Bearer {self._device_token}",
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        return headers

    def send(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        *,
        replay_safe: bool = True,
    ) -> bytes:
        """One request with at most one safe reconnect within its time budget.

        Both fresh and reused connections can fail transiently. Only declared
        replay-safe operations retry, and certificate failures never do. The
        second attempt shares the original connect/read budget.

        **``replay_safe=False`` is for requests the peer may not be asked
        twice**, and it is not a theoretical category. A part upload spends a
        one-shot capability: the real run that proved this out had one part
        answered 200 on the pooled connection and then lose the response, and
        the re-send came back 401 — a *succeeded* upload reported as a failure,
        because the capability it replayed had already been spent. Those calls
        get the network error instead, and the transfer client recovers the way
        it already knows how, by re-reading the session and seeing the part
        landed.

        The replay-safe callers are sync's batch (idempotent on
        ``(client_batch_id, payload_sha256)``), the manifest PUT, the session
        create (keyed by ``client_upload_id``) and complete (names a finished
        session).
        """
        sent = dict(self.default_headers(has_body=body is not None) if headers is None else headers)
        deadline = time.monotonic() + self._connect_timeout_seconds + self._read_timeout_seconds
        for attempt in (0, 1):
            connection = self._connection
            inherited = connection is not None
            if connection is None:
                connection = self._connection = self._connection_factory()
            try:
                if not inherited:
                    self._widen_to_read_timeout(connection, deadline if replay_safe else None)
                else:
                    # A short second-attempt timeout must not leak into the
                    # next independent request on this pooled socket.
                    sock = getattr(connection, "sock", None)
                    if sock is not None:
                        sock.settimeout(min(self._read_timeout_seconds, max(0.001, deadline - time.monotonic())))
                connection.request(method, path, body=body, headers=sent)
                response = connection.getresponse()
                payload = response.read()
            except (http.client.HTTPException, OSError) as error:
                self.close()
                if isinstance(error, ssl.SSLCertVerificationError):
                    raise _attach_origin(
                        self._error("TLS_CERTIFICATE_INVALID"),
                        origin_layer="transport",
                        content_kind="empty",
                    ) from error
                if isinstance(error, ssl.SSLError) and not isinstance(error, (ssl.SSLEOFError, ssl.SSLZeroReturnError)):
                    raise _attach_origin(
                        self._error("TLS_PROTOCOL_ERROR"),
                        origin_layer="transport",
                        content_kind="empty",
                    ) from error
                if attempt == 0 and replay_safe and time.monotonic() < deadline:
                    continue
                raise _attach_origin(
                    self._error("NETWORK_UNAVAILABLE"),
                    origin_layer="transport",
                    content_kind="empty",
                ) from error
            if response.will_close:
                # `Connection: close` is the peer's answer, not a suggestion.
                # Reusing the socket anyway would send the next request into a
                # closed pipe and turn a normal keep-alive timeout into a
                # spurious failure.
                self.close()
            if response.status < 200 or response.status >= 300:
                # 3xx included on purpose: these requests carry a device token
                # or an upload capability, and the contract has no redirects.
                # Following one would be guessing about where that is safe to
                # send.
                content_type = response.getheader("Content-Type") if hasattr(response, "getheader") else None
                origin_layer, content_kind = classify_http_error_origin(
                    response.status,
                    content_type,
                    payload,
                    is_object_storage=self._is_object_storage,
                )
                if (
                    response.status == 409
                    and _body_error_code(payload) in {_SYNC_CONFLICT_ERROR_CODE, "BLOB_SOURCE_CHANGED"}
                ):
                    raise _attach_origin(
                        self._error(str(_body_error_code(payload))),
                        origin_layer=origin_layer,
                        content_kind=content_kind,
                        http_status=response.status,
                    )
                if response.status in _RETRYABLE_STATUSES or response.status >= 500:
                    raise _attach_origin(
                        self._error(_retryable_code(response.status, payload)),
                        origin_layer=origin_layer,
                        content_kind=content_kind,
                        http_status=response.status,
                    )
                raise _attach_origin(
                    self._error(f"REMOTE_HTTP_{response.status}"),
                    origin_layer=origin_layer,
                    content_kind=content_kind,
                    http_status=response.status,
                )
            return payload
        raise AssertionError("unreachable: the loop either returns or raises")

    def _widen_to_read_timeout(self, connection: http.client.HTTPConnection, deadline: float | None = None) -> None:
        """连上，然后把这条 socket 的超时从「建连」换成「读」（PSU-2.98）。

        `http.client` 是懒连接的，构造时那个 `timeout=` 会一路当成读超时用下去。
        要让两个数真的是两个数，就得自己先 `connect()`，再改 socket 上的值。

        **不用 try/except 兜。** 假连接（`tests/unit/test_record_model_negotiation.py`
        的 `_FakeConnection` 只有 `request` / `getresponse` / `close`）靠「有没有
        这个方法」来判，而真实的连接错误必须原样抛给外面那层——把它吞掉会让
        「连不上」变成一次静默的重试。
        """
        connect = getattr(connection, "connect", None)
        if connect is None:
            return
        timeout = getattr(connection, "timeout", None)
        if deadline is not None and isinstance(timeout, (int, float)):
            connection.timeout = min(timeout, max(0.001, deadline - time.monotonic()))
        connect()
        sock = getattr(connection, "sock", None)
        if sock is not None:
            remaining = self._read_timeout_seconds if deadline is None else max(0.001, deadline - time.monotonic())
            sock.settimeout(min(self._read_timeout_seconds, remaining))

    def send_json(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        *,
        replay_safe: bool = True,
    ) -> Mapping[str, object]:
        payload = self.send(method, path, body, headers, replay_safe=replay_safe)
        try:
            decoded = json.loads(payload)
        except ValueError as error:
            raise self._error("REMOTE_INVALID_RESPONSE") from error
        if not isinstance(decoded, Mapping):
            raise self._error("REMOTE_INVALID_RESPONSE")
        return cast(Mapping[str, object], decoded)


_MAX_ERROR_BODY_BYTES = 64 * 1024


class _DeadlineRawIO(io.RawIOBase):
    """RawIOBase over a socket enforcing a monotonic deadline before every recv."""

    def __init__(self, sock: object, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, b: object) -> int:
        if self.closed:
            return 0
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("pooled HTTP request deadline exceeded")
        settimeout = getattr(self._sock, "settimeout", None)
        if callable(settimeout):
            settimeout(remaining)
        recv_into = getattr(self._sock, "recv_into", None)
        if not callable(recv_into):
            raise OSError("socket does not support recv_into")
        return int(cast(int, recv_into(b)))

    def close(self) -> None:
        # Mirrors socket.SocketIO.close(): closing response.fp must not close
        # the underlying keep-alive socket owned by HTTPConnection.
        super().close()


class _DeadlineSocket:
    """Socket proxy enforcing a monotonic absolute deadline across send and recv."""

    def __init__(self, sock: object, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("pooled HTTP request deadline exceeded")
        return remaining

    def settimeout(self, timeout: float | None) -> None:
        remaining = self._remaining()
        effective = remaining if timeout is None else min(timeout, remaining)
        settimeout = getattr(self._sock, "settimeout", None)
        if callable(settimeout):
            settimeout(effective)

    def sendall(self, data: bytes | bytearray | memoryview) -> None:
        view = memoryview(data).cast("B")
        total = len(view)
        sent = 0
        send_fn = getattr(self._sock, "send", None)
        if not callable(send_fn):
            self.settimeout(None)
            sendall_fn = getattr(self._sock, "sendall", None)
            if callable(sendall_fn):
                sendall_fn(data)
            return
        while sent < total:
            self.settimeout(None)
            written = int(cast(int, send_fn(view[sent:])))
            if written <= 0:
                raise OSError("socket connection broken during sendall")
            sent += written

    def recv_into(self, buffer: object, nbytes: int = 0, flags: int = 0) -> int:
        self.settimeout(None)
        recv_into_fn = getattr(self._sock, "recv_into", None)
        if not callable(recv_into_fn):
            raise OSError("socket does not support recv_into")
        return int(cast(int, recv_into_fn(buffer, nbytes, flags)))

    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        self.settimeout(None)
        recv_fn = getattr(self._sock, "recv", None)
        if not callable(recv_fn):
            raise OSError("socket does not support recv")
        return bytes(cast(bytes, recv_fn(bufsize, flags)))

    def makefile(
        self,
        mode: str = "r",
        buffering: int | None = None,
        *,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> object:
        if mode == "rb" and callable(getattr(self._sock, "recv_into", None)):
            bufsize = (
                io.DEFAULT_BUFFER_SIZE
                if buffering is None or buffering < 0
                else buffering
            )
            raw = _DeadlineRawIO(self._sock, self._deadline)
            if bufsize == 0:
                return raw
            return io.BufferedReader(raw, buffer_size=bufsize)
        makefile_fn = getattr(self._sock, "makefile", None)
        if not callable(makefile_fn):
            raise OSError("socket does not support makefile")
        return makefile_fn(
            mode,
            buffering,
            encoding=encoding,
            errors=errors,
            newline=newline,
        )

    def close(self) -> None:
        close_fn = getattr(self._sock, "close", None)
        if callable(close_fn):
            close_fn()

    def __getattr__(self, name: str) -> object:
        return getattr(self._sock, name)


class _PooledResponseStream(io.RawIOBase):
    """Streaming response wrapper that returns its HTTPConnection to the pool on close."""

    def __init__(
        self,
        release: Callable[[http.client.HTTPConnection, bool], None],
        connection: http.client.HTTPConnection,
        response: http.client.HTTPResponse,
        *,
        deadline: float | None = None,
    ) -> None:
        self._release = release
        self._connection: http.client.HTTPConnection | None = connection
        self._response = response
        self._deadline = deadline
        self._eof = False
        self._failed = False

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            return b""
        if self._deadline is not None:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                self._failed = True
                raise TimeoutError("pooled HTTP response read deadline exceeded")
            if self._connection is not None:
                sock = getattr(self._connection, "sock", None)
                if sock is not None:
                    sock.settimeout(remaining)
        try:
            data = self._response.read() if size < 0 else self._response.read(size)
        except BaseException:
            self._failed = True
            raise
        if self._deadline is not None and time.monotonic() > self._deadline:
            self._failed = True
            raise TimeoutError("pooled HTTP response read deadline exceeded")
        if not data or size < 0:
            self._eof = True
        return data

    def readinto(self, b: object) -> int:
        buf = memoryview(b)  # type: ignore[arg-type]
        data = self.read(len(buf))
        count = len(data)
        buf[:count] = data
        return count

    def close(self) -> None:
        if self.closed:
            return
        try:
            super().close()
        finally:
            connection, self._connection = self._connection, None
            if connection is not None:
                reusable = (
                    not self._failed
                    and self._eof
                    and self._response.isclosed()
                    and not self._response.will_close
                )
                if not reusable:
                    try:
                        self._response.close()
                    except OSError:
                        pass
                self._release(connection, reusable)


class HttpConnectionPool:
    """Thread-safe bounded Keep-Alive pool for urllib.request.Request callers (PSU-2.287).

    Shares the same proxy resolution (`HTTPS_PROXY` / `NO_PROXY`), shared TLS
    `client_context()`, and no-redirect contract as :class:`PooledHttpClient`,
    while exposing the `Opener` callable shape expected by `HttpRemoteArchiveClient`.
    """

    def __init__(
        self,
        base_url: str,
        *,
        max_connections: int = 8,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        connection_factory: Callable[[float], http.client.HTTPConnection] | None = None,
    ) -> None:
        if max_connections <= 0:
            raise ValueError("max_connections must be positive")
        parsed = urllib.parse.urlparse(base_url)
        self._scheme = parsed.scheme.lower()
        self._secure = self._scheme == "https"
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if self._secure else 80)
        self._connect_timeout_seconds = connect_timeout_seconds
        self._connection_factory = connection_factory
        self._idle: queue.LifoQueue[http.client.HTTPConnection] = queue.LifoQueue(
            maxsize=max_connections
        )
        self._lock = threading.Lock()
        self._closed = False

    def _proxy(self) -> tuple[str, int] | None:
        configured = urllib.request.getproxies().get("https" if self._secure else "http")
        if not configured or urllib.request.proxy_bypass(self._host):
            return None
        parsed = urllib.parse.urlparse(configured)
        host = parsed.hostname
        if host is None:
            return None
        return host, parsed.port or (443 if parsed.scheme == "https" else 80)

    def _open_connection(self, connect_timeout: float) -> http.client.HTTPConnection:
        if self._connection_factory is not None:
            return self._connection_factory(connect_timeout)
        proxy = self._proxy()
        host, port = proxy if proxy is not None else (self._host, self._port)
        if not self._secure:
            connection: http.client.HTTPConnection = http.client.HTTPConnection(
                host, port, timeout=connect_timeout
            )
        else:
            connection = http.client.HTTPSConnection(
                host,
                port,
                context=client_context(),
                timeout=connect_timeout,
            )
        if proxy is not None:
            connection.set_tunnel(self._host, self._port)
        return connection

    def _acquire(self, connect_timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        with self._lock:
            if not self._closed:
                try:
                    return self._idle.get_nowait(), True
                except queue.Empty:
                    pass
        return self._open_connection(connect_timeout), False

    def _release(self, connection: http.client.HTTPConnection, *, reusable: bool) -> None:
        if reusable:
            with self._lock:
                if not self._closed:
                    try:
                        self._idle.put_nowait(connection)
                        return
                    except queue.Full:
                        pass
        try:
            connection.close()
        except OSError:
            pass

    def close(self) -> None:
        """Close all currently idle pooled connections. Safe to call repeatedly."""
        with self._lock:
            self._closed = True
            drained: list[http.client.HTTPConnection] = []
            while True:
                try:
                    drained.append(self._idle.get_nowait())
                except queue.Empty:
                    break
        for connection in drained:
            try:
                connection.close()
            except OSError:
                pass

    def __call__(self, request: urllib.request.Request, timeout: float) -> IO[bytes]:
        parsed = urllib.parse.urlparse(request.full_url)
        req_scheme = parsed.scheme.lower()
        req_host = parsed.hostname or ""
        req_port = parsed.port or (443 if req_scheme == "https" else 80)
        if (req_scheme, req_host, req_port) != (self._scheme, self._host, self._port):
            raise urllib.error.URLError("pooled client refused cross-origin request")
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        method = request.get_method()
        body = request.data
        raw_body = body if isinstance(body, bytes) else (None if body is None else bytes(body))  # type: ignore[arg-type]
        headers = {k: v for k, v in request.header_items()}
        raw_deadline = getattr(request, "_chat_archive_total_deadline", None)
        deadline: float | None = (
            float(raw_deadline)
            if isinstance(raw_deadline, (int, float)) and not isinstance(raw_deadline, bool)
            else None
        )
        replay_safe = method in ("GET", "HEAD") or (
            getattr(request, "_chat_archive_replay_safe", False) is True
        )

        for attempt in (0, 1):
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("pooled HTTP request deadline exceeded")
                connect_timeout = min(remaining, self._connect_timeout_seconds)
            else:
                connect_timeout = min(timeout, self._connect_timeout_seconds)

            connection, inherited = self._acquire(connect_timeout)
            raw_sock: object | None = None
            wrapped_sock = False
            try:
                if not inherited:
                    connect = getattr(connection, "connect", None)
                    if connect is not None:
                        if deadline is not None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise TimeoutError("pooled HTTP request deadline exceeded")
                            connection.timeout = min(remaining, self._connect_timeout_seconds)
                        else:
                            connection.timeout = connect_timeout
                        connect()
                sock = getattr(connection, "sock", None)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("pooled HTTP request deadline exceeded")
                    if sock is not None:
                        raw_sock = sock
                        deadline_sock = _DeadlineSocket(sock, deadline)
                        connection.sock = deadline_sock  # type: ignore[assignment]
                        wrapped_sock = True
                        deadline_sock.settimeout(remaining)
                elif sock is not None:
                    sock.settimeout(timeout)
                connection.request(method, target, body=raw_body, headers=headers)
                response = connection.getresponse()
            except (http.client.HTTPException, OSError) as error:
                if wrapped_sock:
                    connection.sock = raw_sock  # type: ignore[assignment]
                    wrapped_sock = False
                self._release(connection, reusable=False)
                if isinstance(error, ssl.SSLError) and not isinstance(
                    error, (ssl.SSLEOFError, ssl.SSLZeroReturnError)
                ):
                    raise
                if (
                    attempt == 0
                    and inherited
                    and replay_safe
                    and (deadline is None or time.monotonic() < deadline)
                ):
                    continue
                raise
            finally:
                if wrapped_sock:
                    connection.sock = raw_sock  # type: ignore[assignment]

            if response.status < 200 or response.status >= 300:
                try:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("pooled HTTP error body deadline exceeded")
                        sock = getattr(connection, "sock", None)
                        if sock is not None:
                            sock.settimeout(remaining)
                    error_body = response.read(_MAX_ERROR_BODY_BYTES + 1)
                    if deadline is not None and time.monotonic() > deadline:
                        raise TimeoutError("pooled HTTP error body deadline exceeded")
                    reusable = (
                        len(error_body) <= _MAX_ERROR_BODY_BYTES
                        and response.isclosed()
                        and not response.will_close
                    )
                except TimeoutError:
                    if deadline is not None:
                        try:
                            response.close()
                        except OSError:
                            pass
                        self._release(connection, reusable=False)
                        raise
                    error_body = b""
                    reusable = False
                except OSError:
                    error_body = b""
                    reusable = False
                if not reusable:
                    try:
                        response.close()
                    except OSError:
                        pass
                self._release(connection, reusable=reusable)
                raise urllib.error.HTTPError(
                    request.full_url,
                    response.status,
                    response.reason,
                    response.msg,
                    io.BytesIO(error_body[:_MAX_ERROR_BODY_BYTES]),
                )
            return cast(
                IO[bytes],
                _PooledResponseStream(
                    lambda conn, ok: self._release(conn, reusable=ok),
                    connection,
                    response,
                    deadline=deadline,
                ),
            )
        raise AssertionError("unreachable")
