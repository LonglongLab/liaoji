"""Shared client-source normalization, proxy trust checks, sliding-window rate limits, and bounded concurrency gates."""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager

from starlette.requests import Request

from chat_archive.source_bucket import normalize_source_bucket
from chat_archive.source_bucket import parse_ip_address as _parse_ip

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

DEFAULT_TRUSTED_PROXY_NETWORKS: tuple[IPNetwork, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


class ConcurrencyLimitExceeded(Exception):
    """Raised when bounded concurrent execution slots and waiter queue are saturated."""


def parse_trusted_proxies(raw: str | None) -> tuple[IPNetwork, ...] | None:
    """Parse a comma-separated list of IP addresses or CIDR networks."""
    if raw is None or not raw.strip():
        return None
    networks: list[IPNetwork] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        networks.append(ipaddress.ip_network(token, strict=False))
    return tuple(networks) if networks else None


def _ip_in_networks(peer: str, networks: Sequence[IPNetwork]) -> bool:
    addr = _parse_ip(peer)
    if addr is None:
        return False
    return any(addr in network for network in networks)


def extract_client_source(
    request: Request,
    trusted_proxies: Sequence[IPNetwork] | None = None,
) -> str:
    """Return the client source address, trusting X-Forwarded-For only from trusted proxies."""
    client = request.client
    peer = client.host.strip() if client is not None and client.host else ""
    trust_xff = (
        (peer == "testclient" or _ip_in_networks(peer, DEFAULT_TRUSTED_PROXY_NETWORKS))
        if trusted_proxies is None
        else _ip_in_networks(peer, trusted_proxies)
    )
    if trust_xff:
        hops = [
            hop.strip()
            for header in request.headers.getlist("X-Forwarded-For")
            for hop in header.split(",")
            if hop.strip()
        ]
        if hops:
            return hops[-1]
    return peer or "unknown"


class SlidingWindowLimiter:
    """Thread-safe in-memory sliding-window rate limiter with bounded key cardinality."""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: int,
        now: Callable[[], float] | None = None,
        max_keys: int = 4096,
    ) -> None:
        if limit <= 0 or window_seconds <= 0 or max_keys <= 0:
            raise ValueError("rate limiter limits must be positive")
        self._limit = limit
        self._window = float(window_seconds)
        self._now = now if now is not None else time.monotonic
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._events: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune_locked(self, key: str, current: float) -> deque[float] | None:
        bucket = self._events.get(key)
        if bucket is None:
            return None
        cutoff = current - self._window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            del self._events[key]
            return None
        return bucket

    def _retry_after_for_bucket(self, bucket: deque[float], current: float) -> int:
        remaining = (bucket[0] + self._window) - current
        return max(1, int(remaining) + (1 if remaining > int(remaining) else 0))

    def _evict_if_full_locked(self, current: float) -> bool:
        if len(self._events) < self._max_keys:
            return True
        cutoff = current - self._window
        for key in list(self._events):
            bucket = self._events[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                del self._events[key]
        if len(self._events) < self._max_keys:
            return True
        # Evict oldest non-throttled keys in LRU order; never evict actively
        # rate-limited buckets so random-key floods cannot reset throttled IPs.
        for key in list(self._events):
            if len(self._events[key]) < self._limit:
                del self._events[key]
                if len(self._events) < self._max_keys:
                    return True
        return False

    def _saturated_retry_after_locked(self, current: float) -> int:
        non_empty = [bucket[0] for bucket in self._events.values() if bucket]
        if not non_empty:
            return 1
        remaining = (min(non_empty) + self._window) - current
        return max(1, int(remaining) + (1 if remaining > int(remaining) else 0))

    def retry_after(self, key: str) -> int | None:
        """Return seconds until next allowed attempt, or None when currently below limit."""
        current = float(self._now())
        with self._lock:
            bucket = self._prune_locked(key, current)
            if bucket is None:
                if len(self._events) >= self._max_keys and not self._evict_if_full_locked(current):
                    return self._saturated_retry_after_locked(current)
                return None
            if len(bucket) < self._limit:
                return None
            return self._retry_after_for_bucket(bucket, current)

    def record(self, key: str) -> None:
        """Record one event in the sliding window for key."""
        current = float(self._now())
        with self._lock:
            bucket = self._prune_locked(key, current)
            if bucket is None:
                if not self._evict_if_full_locked(current):
                    return
                bucket = deque[float]()
                self._events[key] = bucket
            else:
                self._events.move_to_end(key)
            bucket.append(current)

    def hit(self, key: str) -> int | None:
        """Check and record atomically: returns retry_after if throttled, else None."""
        current = float(self._now())
        with self._lock:
            bucket = self._prune_locked(key, current)
            if bucket is not None and len(bucket) >= self._limit:
                self._events.move_to_end(key)
                return self._retry_after_for_bucket(bucket, current)
            if bucket is None:
                if not self._evict_if_full_locked(current):
                    return self._saturated_retry_after_locked(current)
                bucket = deque[float]()
                self._events[key] = bucket
            else:
                self._events.move_to_end(key)
            bucket.append(current)
            return None


class DualSlidingWindowLimiter:
    """Atomically enforces a per-source limiter before consuming global quota."""

    def __init__(
        self,
        *,
        source_limit: int,
        global_limit: int,
        window_seconds: int,
        now: Callable[[], float] | None = None,
        max_keys: int = 4096,
    ) -> None:
        self._lock = threading.Lock()
        self._source = SlidingWindowLimiter(
            limit=source_limit,
            window_seconds=window_seconds,
            now=now,
            max_keys=max_keys,
        )
        self._global = SlidingWindowLimiter(
            limit=global_limit,
            window_seconds=window_seconds,
            now=now,
            max_keys=4,
        )

    def hit(self, source_key: str, global_key: str = "__global__") -> int | None:
        """Check source quota first, then global quota; record in both only if allowed."""
        with self._lock:
            source_retry = self._source.retry_after(source_key)
            if source_retry is not None:
                return source_retry
            global_retry = self._global.retry_after(global_key)
            if global_retry is not None:
                return global_retry
            self._source.record(source_key)
            self._global.record(global_key)
            return None


class BoundedConcurrencyGate:
    """Caps simultaneous CPU/memory-heavy operations and bounds queued waiters."""

    def __init__(
        self,
        *,
        max_concurrent: int = 2,
        max_waiters: int = 8,
        acquire_timeout: float = 2.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_concurrent <= 0 or max_waiters < 0 or acquire_timeout <= 0:
            raise ValueError("concurrency gate bounds are invalid")
        self._max_concurrent = max_concurrent
        self._max_waiters = max_waiters
        self._acquire_timeout = acquire_timeout
        self._monotonic = monotonic
        self._cond = threading.Condition()
        self._active = 0
        self._waiters = 0

    @contextmanager
    def acquire(self) -> Generator[None]:
        deadline = self._monotonic() + self._acquire_timeout
        with self._cond:
            if self._active >= self._max_concurrent:
                if self._waiters >= self._max_waiters:
                    raise ConcurrencyLimitExceeded()
                self._waiters += 1
                try:
                    while self._active >= self._max_concurrent:
                        remaining = deadline - self._monotonic()
                        if remaining <= 0:
                            raise ConcurrencyLimitExceeded()
                        self._cond.wait(timeout=remaining)
                finally:
                    self._waiters -= 1
            self._active += 1
        try:
            yield
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify()


__all__ = [
    "DEFAULT_TRUSTED_PROXY_NETWORKS",
    "BoundedConcurrencyGate",
    "ConcurrencyLimitExceeded",
    "DualSlidingWindowLimiter",
    "IPNetwork",
    "SlidingWindowLimiter",
    "extract_client_source",
    "normalize_source_bucket",
    "parse_trusted_proxies",
]
