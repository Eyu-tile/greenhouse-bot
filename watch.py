"""Instant updates for the Mini App: an app asks "anything new since version v?" and the server holds the
request until something changes (or a few seconds pass), then answers at once. A long poll: no extra
service, one open request per open app, nothing at all while nothing happens.

Keys: a customer's user id (their own orders), and ANY_ORDER for the team's boards.
Versions only grow, even across a restart (they start from the clock), so an app never mistakes an old
answer for a new one."""
from __future__ import annotations

import asyncio
import threading
import time

ANY_ORDER = 0
MAX_WAIT = 25.0   # seconds; under the proxies' idle limits, and the app asks again at once


COALESCE = 0.05   # seconds: saves this close together (one request saving twice) wake the waiting apps once


class Watch:
    def __init__(self) -> None:
        self.boot = int(time.time() * 1000)
        self._seq = self.boot
        self._ver: dict[int, int] = {}
        self._waiters: dict[int, dict[asyncio.Future, int]] = {}   # key -> {waiter: the version it has}
        self._dirty: set[int] = set()
        self._flush_due = False
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._stopped = False

    def version(self, key: int) -> int:
        return self._ver.get(key, self.boot)

    def changed(self, *keys: int) -> None:
        """Something changed for these keys. The version moves at once (a reply built now carries it); the
        apps waiting on them are woken a moment later, together, so one order saved three times in a row
        wakes each phone once. Safe from any thread."""
        with self._lock:
            self._seq += 1
            for k in keys:
                self._ver[k] = self._seq
            self._dirty.update(keys)
            if self._flush_due:
                return
            self._flush_due = True
        loop = self._loop
        if loop is None or loop.is_closed():
            self._flush()
        elif threading.get_ident() == self._loop_thread:
            loop.call_later(COALESCE, self._flush)
        else:
            loop.call_soon_threadsafe(loop.call_later, COALESCE, self._flush)

    def _flush(self) -> None:
        with self._lock:
            keys, self._dirty, self._flush_due = self._dirty, set(), False
        for k in keys:
            waiting = self._waiters.get(k)
            if not waiting:
                continue
            now = self.version(k)
            for f, since in list(waiting.items()):
                if since != now:          # one that came in after the change already has it: let it wait
                    del waiting[f]
                    if not f.done():
                        f.set_result(None)
            if not waiting:
                self._waiters.pop(k, None)

    def stop(self) -> None:
        """Shutting down: answer every waiting app now, so it asks again and reaches the next instance
        (rather than being cut off). New requests don't wait either. Call it on the event loop."""
        self._stopped = True
        for waiting in list(self._waiters.values()):
            for f in list(waiting):
                if not f.done():
                    f.set_result(None)

    async def wait(self, key: int, since, timeout: float) -> None:
        """Return when `key` moves past version `since`, or after `timeout` seconds (at most MAX_WAIT).
        At once if it already has, or if the app has no version yet."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop, self._loop_thread = loop, threading.get_ident()
        if self._stopped or not isinstance(since, int) or isinstance(since, bool) or since != self.version(key) \
                or timeout <= 0:
            return
        f = loop.create_future()
        self._waiters.setdefault(key, {})[f] = since
        try:
            await asyncio.wait_for(f, min(float(timeout), MAX_WAIT))
        except asyncio.TimeoutError:
            pass
        finally:
            s = self._waiters.get(key)
            if s is not None:
                s.pop(f, None)
                if not s:
                    self._waiters.pop(key, None)
