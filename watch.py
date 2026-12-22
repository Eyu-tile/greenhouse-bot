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


class Watch:
    def __init__(self) -> None:
        self.boot = int(time.time() * 1000)
        self._seq = self.boot
        self._ver: dict[int, int] = {}
        self._waiters: dict[int, set[asyncio.Future]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None

    def version(self, key: int) -> int:
        return self._ver.get(key, self.boot)

    def changed(self, *keys: int) -> None:
        """Something changed for these keys: wake whoever waits on them. Safe from any thread."""
        loop = self._loop
        if loop is not None and threading.get_ident() != self._loop_thread and not loop.is_closed():
            loop.call_soon_threadsafe(self._bump, keys)
        else:
            self._bump(keys)

    def _bump(self, keys) -> None:
        self._seq += 1
        for k in keys:
            self._ver[k] = self._seq
            for f in self._waiters.pop(k, ()):
                if not f.done():
                    f.set_result(None)

    async def wait(self, key: int, since, timeout: float) -> None:
        """Return when `key` moves past version `since`, or after `timeout` seconds (at most MAX_WAIT).
        At once if it already has, or if the app has no version yet."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop, self._loop_thread = loop, threading.get_ident()
        if not isinstance(since, int) or isinstance(since, bool) or since != self.version(key) or timeout <= 0:
            return
        f = loop.create_future()
        self._waiters.setdefault(key, set()).add(f)
        try:
            await asyncio.wait_for(f, min(float(timeout), MAX_WAIT))
        except asyncio.TimeoutError:
            pass
        finally:
            s = self._waiters.get(key)
            if s is not None:
                s.discard(f)
                if not s:
                    self._waiters.pop(key, None)
