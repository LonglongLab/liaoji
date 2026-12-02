"""Priority inference scheduler (`interactive` preempts `backfill`) & idle unload coordination."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager

from chat_archive.server.semantic.models import (
    EmbeddingPurpose,
    InferencePriority,
    SchedulerStats,
    SemanticBusyError,
)
from chat_archive.server.semantic.providers import EmbeddingProvider

_LOGGER = logging.getLogger(__name__)


class InferenceScheduler:
    """Bounded priority gate ensuring interactive queries preempt background backfill."""

    def __init__(
        self,
        *,
        max_interactive_concurrency: int = 1,
        max_interactive_waiters: int = 8,
        interactive_timeout_seconds: float = 5.0,
        max_backfill_concurrency: int = 1,
        max_backfill_waiters: int = 2,
        backfill_timeout_seconds: float = 0.5,
        retry_after_seconds: int = 2,
        idle_unload_seconds: float = 300.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_interactive_concurrency <= 0 or max_backfill_concurrency <= 0:
            raise ValueError("concurrency limits must be positive")
        if max_interactive_waiters < 0 or max_backfill_waiters < 0:
            raise ValueError("waiter limits must be non-negative")

        self._max_interactive = max_interactive_concurrency
        self._max_interactive_waiters = max_interactive_waiters
        self._interactive_timeout = interactive_timeout_seconds
        self._max_backfill = max_backfill_concurrency
        self._max_backfill_waiters = max_backfill_waiters
        self._backfill_timeout = backfill_timeout_seconds
        self._retry_after_seconds = max(1, int(retry_after_seconds))
        self._idle_unload_seconds = idle_unload_seconds
        self._monotonic = monotonic

        self._cond = threading.Condition(threading.Lock())
        self._interactive_active = 0
        self._interactive_waiting = 0
        self._backfill_active = 0
        self._backfill_waiting = 0
        self._reaper_timer: threading.Timer | None = None
        self._closed = False
        self._reaper_generation = 0

    def snapshot_stats(self) -> SchedulerStats:
        with self._cond:
            return SchedulerStats(
                interactive_active=self._interactive_active,
                interactive_waiting=self._interactive_waiting,
                backfill_active=self._backfill_active,
                backfill_waiting=self._backfill_waiting,
            )

    def has_interactive_pending(self) -> bool:
        """Return True when an interactive request is active or waiting."""
        with self._cond:
            return self._interactive_active > 0 or self._interactive_waiting > 0

    def _can_acquire_interactive(self) -> bool:
        # Interactive requests share host CPU/RAM with backfill; wait only for active slots.
        return self._interactive_active < self._max_interactive and self._backfill_active == 0

    def _can_acquire_backfill(self) -> bool:
        # Strict preemption: backfill cannot run while ANY interactive request is active or waiting.
        return (
            self._interactive_active == 0
            and self._interactive_waiting == 0
            and self._backfill_active < self._max_backfill
        )

    @contextmanager
    def slot(self, priority: InferencePriority) -> Generator[None]:
        """Acquire a bounded execution slot according to `priority`."""
        with self._cond:
            if self._closed:
                raise SemanticBusyError(
                    "semantic scheduler is shutting down",
                    retry_after=self._retry_after_seconds,
                )

            if priority == "interactive":
                if not self._can_acquire_interactive():
                    if self._interactive_waiting >= self._max_interactive_waiters:
                        raise SemanticBusyError(
                            "interactive inference queue saturated",
                            retry_after=self._retry_after_seconds,
                        )
                    self._interactive_waiting += 1
                    try:
                        deadline = self._monotonic() + self._interactive_timeout
                        while not self._can_acquire_interactive():
                            if self._closed:
                                raise SemanticBusyError(
                                    "semantic scheduler closed",
                                    retry_after=self._retry_after_seconds,
                                )
                            remaining = deadline - self._monotonic()
                            if remaining <= 0:
                                raise SemanticBusyError(
                                    "timed out waiting for interactive inference slot",
                                    retry_after=self._retry_after_seconds,
                                )
                            self._cond.wait(timeout=remaining)
                    finally:
                        self._interactive_waiting -= 1
                self._interactive_active += 1
            else:
                if not self._can_acquire_backfill():
                    if (
                        self._backfill_waiting >= self._max_backfill_waiters
                        or self._backfill_timeout <= 0
                    ):
                        raise SemanticBusyError(
                            "backfill inference queue saturated",
                            retry_after=self._retry_after_seconds,
                        )
                    self._backfill_waiting += 1
                    try:
                        deadline = self._monotonic() + self._backfill_timeout
                        while not self._can_acquire_backfill():
                            if self._closed:
                                raise SemanticBusyError(
                                    "semantic scheduler closed",
                                    retry_after=self._retry_after_seconds,
                                )
                            remaining = deadline - self._monotonic()
                            if remaining <= 0:
                                raise SemanticBusyError(
                                    "backfill slot busy",
                                    retry_after=self._retry_after_seconds,
                                )
                            self._cond.wait(timeout=remaining)
                    finally:
                        self._backfill_waiting -= 1
                self._backfill_active += 1

        try:
            yield
        finally:
            with self._cond:
                if priority == "interactive":
                    self._interactive_active -= 1
                else:
                    self._backfill_active -= 1
                self._cond.notify_all()

    def embed(
        self,
        provider: EmbeddingProvider,
        texts: Sequence[str],
        *,
        purpose: EmbeddingPurpose,
        priority: InferencePriority = "interactive",
    ) -> list[list[float]]:
        """Execute `provider.embed_texts` inside the priority-scheduled slot."""
        with self.slot(priority):
            return provider.embed_texts(texts, purpose=purpose, priority=priority)

    def maybe_unload_idle(
        self,
        provider: EmbeddingProvider,
        *,
        max_idle_seconds: float | None = None,
    ) -> bool:
        """Unload provider resources if no inference is active and idle threshold elapsed."""
        threshold = (
            self._idle_unload_seconds if max_idle_seconds is None else max_idle_seconds
        )
        with self._cond:
            if self._interactive_active > 0 or self._backfill_active > 0:
                return False
            return provider.unload_if_idle(max_idle_seconds=threshold)

    def start_idle_reaper(
        self,
        provider_getter: Callable[[], EmbeddingProvider | None],
        *,
        check_interval_seconds: float = 30.0,
    ) -> None:
        """Start a lightweight background timer that calls `maybe_unload_idle` periodically."""
        interval = max(1.0, float(check_interval_seconds))

        def _tick() -> None:
            with self._cond:
                if self._closed or generation != self._reaper_generation:
                    return
            try:
                provider = provider_getter()
                if provider is not None:
                    self.maybe_unload_idle(provider)
            except Exception as exc:
                # Keep the idle reaper alive if provider lookup or unload raises transiently.
                _LOGGER.warning("idle reaper tick failed (%s)", type(exc).__name__)
            finally:
                with self._cond:
                    if not self._closed and generation == self._reaper_generation:
                        timer = threading.Timer(interval, _tick)
                        timer.daemon = True
                        self._reaper_timer = timer
                        timer.start()

        with self._cond:
            if self._closed:
                return
            if self._reaper_timer is not None:
                self._reaper_timer.cancel()
            self._reaper_generation += 1
            generation = self._reaper_generation
            timer = threading.Timer(interval, _tick)
            timer.daemon = True
            self._reaper_timer = timer
            timer.start()

    def stop_idle_reaper(self) -> None:
        with self._cond:
            self._reaper_generation += 1
            if self._reaper_timer is not None:
                self._reaper_timer.cancel()
                self._reaper_timer = None

    def close(self) -> None:
        """Stop any idle reaper timer and wake waiting callers."""
        with self._cond:
            self._closed = True
            if self._reaper_timer is not None:
                self._reaper_timer.cancel()
                self._reaper_timer = None
            self._cond.notify_all()


__all__ = ["InferenceScheduler"]
