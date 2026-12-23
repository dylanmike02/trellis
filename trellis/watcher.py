"""Polling watcher with per-file debouncing.

Polling (rather than inotify/FSEvents) keeps behaviour identical on every OS and on network
or container mounts, has no watch-count limit, and cannot lose events: the diff against the
last snapshot is always the truth.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from .indexer import Indexer, SyncResult
from .scanner import Snapshot, scan


class Debouncer:
    """Releases a path once it has been quiet for `quiet` seconds.

    A file written continuously is still released after `max_wait`, so it cannot starve.
    """

    def __init__(self, quiet: float, max_wait: float):
        self.quiet, self.max_wait = quiet, max_wait
        self._pending: dict[str, tuple[float, float]] = {}  # path -> (first, last) event time

    def __bool__(self) -> bool:
        return bool(self._pending)

    def touch(self, path: str, now: float) -> None:
        first, _ = self._pending.get(path, (now, now))
        self._pending[path] = (first, now)

    def ready(self, now: float) -> set[str]:
        out = {p for p, (first, last) in self._pending.items()
               if now - last >= self.quiet or now - first >= self.max_wait}
        for p in out:
            del self._pending[p]
        return out


def diff(old: Snapshot, new: Snapshot) -> set[str]:
    changed = {p for p, sig in new.files.items() if old.files.get(p) != sig}
    changed.update(p for p in old.files if p not in new.files and new.covers(p))
    return changed


class Watcher:
    def __init__(self, indexer: Indexer, *, interval: float = 1.0, quiet: float = 0.4,
                 max_wait: float = 5.0, on_sync: Callable[[SyncResult], None] = lambda r: None,
                 on_error: Callable[[Exception], None] = lambda e: None):
        self.indexer, self.interval, self.quiet = indexer, interval, quiet
        self.on_sync, self.on_error = on_sync, on_error
        self._debounce = Debouncer(quiet, max_wait)
        self._last: Snapshot | None = None

    def step(self, now: float) -> SyncResult | None:
        """One poll. Returns a result if a batch was indexed."""
        snap = scan(self.indexer.cfg)
        if self._last is None:
            result = self.indexer.sync(snapshot=snap)
            self._last = snap
            return result
        for path in diff(self._last, snap):
            self._debounce.touch(path, now)
        # Carry forward files under unreadable directories so they are not seen as new later.
        for path, sig in self._last.files.items():
            if path not in snap.files and not snap.covers(path):
                snap.files[path] = sig
        self._last = snap
        batch = self._debounce.ready(now)
        if not batch:
            return None
        try:
            return self.indexer.sync(snapshot=snap, only=batch)
        except Exception:
            for path in batch:  # keep the work queued, e.g. the database was locked
                self._debounce.touch(path, now)
            raise

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            started = time.monotonic()
            try:
                result = self.step(started)
                if result:
                    self.on_sync(result)
            except Exception as e:  # a long-running watcher reports and retries
                self.on_error(e)
            # Poll faster while something is pending; back off if scanning itself is slow.
            wait = min(self.interval, self.quiet) if self._debounce else self.interval
            stop.wait(max(wait, 2 * (time.monotonic() - started)))
