"""A small client for a Turso (libSQL) database over its HTTP API.

Turso speaks SQLite, so the bot's SQL works unchanged. Each call is one HTTPS request
to <database>/v2/pipeline; the connection is kept open between requests.
"""
from __future__ import annotations

import atexit
import base64
import collections
import logging
import re
import sqlite3
import threading
import time
import uuid

import httpx

log = logging.getLogger(__name__)

RETRY_STATUS = (429, 502, 503, 504)  # the server is busy or restarting: safe to ask again (a read)
REFUSED_STATUS = (429, 503)          # refused before it ran: safe to send a write again too
BACKOFF = (0.5, 1.5)
SLOW_SECONDS = 1.0


class TursoError(RuntimeError):
    pass


def _arg(v) -> dict:
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, bytes):
        return {"type": "blob", "base64": base64.b64encode(v).decode()}
    return {"type": "text", "value": str(v)}


def _value(v: dict):
    t = v.get("type")
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "text":
        return v["value"]
    if t == "blob":   # Turso (Hrana) sends blobs as base64 without the "=" padding
        raw = v.get("base64", "") or ""
        return base64.b64decode(raw + "=" * (-len(raw) % 4))
    return None


def _stmt(sql: str, params: tuple) -> dict:
    return {"sql": sql, "args": [_arg(a) for a in params]}


def _read_only(statements: list[tuple[str, tuple]]) -> bool:
    return all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql, _ in statements)


class Result:
    """Looks enough like a sqlite3 cursor for the Store: fetchone, fetchall, lastrowid."""

    def __init__(self, result: dict) -> None:
        names = [c["name"] for c in result.get("cols", [])]
        self.rows = [dict(zip(names, (_value(v) for v in row))) for row in result.get("rows", [])]
        rowid = result.get("last_insert_rowid")
        self.lastrowid = int(rowid) if rowid is not None else None
        self.rowcount = int(result.get("affected_row_count") or 0)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return iter(self.rows)


class Turso:
    def __init__(self, url: str, token: str = "", timeout: float = 8) -> None:
        url = url.strip()
        if url.startswith("libsql://"):
            url = "https://" + url[len("libsql://"):]
        self.endpoint = url.rstrip("/") + "/v2/pipeline"
        headers = {"Authorization": f"Bearer {token.strip()}"} if token.strip() else {}
        # short keep-alive: the server drops idle connections, and a write on a dropped one can't be retried
        self.http = httpx.Client(headers=headers, timeout=httpx.Timeout(timeout, connect=5),
                                 limits=httpx.Limits(keepalive_expiry=20))

    def _post(self, requests: list[dict], read_only: bool) -> list[dict]:
        """Send one pipeline; returns the raw results (without the final close)."""
        body = {"requests": requests + [{"type": "close"}]}
        start = time.monotonic()
        busy = 0
        dropped = False
        while True:
            try:
                r = self.http.post(self.endpoint, json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # the request never reached the server: safe to send again, once
                if dropped:
                    raise
                dropped = True
                continue
            except (httpx.RemoteProtocolError, httpx.ReadError):
                # the server may have run it already: only reads are safe to repeat
                if dropped or not read_only:
                    raise
                dropped = True
                continue
            # 502/504 come from a gateway that may have passed the request on: only a read is safe to repeat then
            if r.status_code in (RETRY_STATUS if read_only else REFUSED_STATUS) and busy < len(BACKOFF):
                time.sleep(BACKOFF[busy])
                busy += 1
                continue
            break
        took = time.monotonic() - start
        if took > SLOW_SECONDS:
            log.warning("Turso: slow request %.1fs (%d steps, %s)", took, len(requests),
                        requests[0].get("stmt", {}).get("sql", requests[0].get("type", ""))[:40] if requests else "")
        if r.status_code in (401, 403):
            raise TursoError("Turso refused the auth token (check TURSO_AUTH_TOKEN)")
        r.raise_for_status()
        return r.json()["results"][:-1]

    def execute_many(self, statements: list[tuple[str, tuple]],
                     tolerate: tuple[str, ...] = ()) -> list[Result | None]:
        """Run statements one after another (not as one transaction). An error whose message contains
        one of `tolerate` gives None for that statement instead of raising."""
        reqs = [{"type": "execute", "stmt": _stmt(sql, params)} for sql, params in statements]
        out: list[Result | None] = []
        for res in self._post(reqs, _read_only(statements)):
            if res.get("type") != "ok":
                msg = res.get("error", {}).get("message", str(res))
                if tolerate and any(t in msg for t in tolerate):
                    out.append(None)
                    continue
                raise TursoError(msg)
            out.append(Result(res["response"]["result"]))
        return out

    def execute(self, sql: str, params: tuple = ()) -> Result:
        return self.execute_many([(sql, params)])[0]

    def transaction(self, statements: list[tuple[str, tuple]]) -> list[Result]:
        """Run statements all-or-nothing in one request: BEGIN, each step only if the one before
        worked, COMMIT, or ROLLBACK when anything failed. Raises TursoError on failure."""
        steps = [{"stmt": _stmt("BEGIN IMMEDIATE", ())}]
        for sql, params in statements:
            steps.append({"stmt": _stmt(sql, params), "condition": {"type": "ok", "step": len(steps) - 1}})
        last = len(steps) - 1
        steps.append({"stmt": _stmt("COMMIT", ()), "condition": {"type": "ok", "step": last}})
        steps.append({"stmt": _stmt("ROLLBACK", ()),
                      "condition": {"type": "not", "cond": {"type": "ok", "step": last + 1}}})
        res = self._post([{"type": "batch", "batch": {"steps": steps}}], _read_only(statements))[0]
        if res.get("type") != "ok":
            raise TursoError(res.get("error", {}).get("message", str(res)))
        batch = res["response"]["result"]
        errors = [e for e in batch.get("step_errors", []) if e]
        if errors or batch["step_results"][last + 1] is None:
            raise TursoError(errors[0].get("message", str(errors[0])) if errors else "transaction not committed")
        return [Result(r) for r in batch["step_results"][1:last + 1]]


SYNC_TABLE = "replica_sync"   # on Turso only: which instance keeps the copy, and the last batch it saved
LEASE_SECONDS = 60            # an instance that hasn't said it's alive for this long has stopped
BEAT_SECONDS = 5              # how often the instance with the copy says it's alive (and looks for a newer one)
HANDOVER_WAIT = 20            # a new instance holds its writes this long, at most, while the old one stops numbering
OTHERS_SECONDS = 30           # another instance said it's running within this long: both save on Turso directly
STARTUP_WAIT = 75             # a new instance waits this long, at most, for the hand-over before it starts serving
                              # (longer than LEASE_SECONDS: an instance that died without letting go is waited out)
SHARED_REFRESH = 5            # while two instances run, each reloads its copy at least this often (and whenever
                              # Turso's change mark moves)
BATCH_STATEMENTS = 300        # writes sent to Turso in one round trip, at most
QUIET_TRIES = 3               # loads of the copy that may be dropped for a write made meanwhile, before pausing writes
RETRY_WAITS = (0.5, 1, 2, 5, 10)
_DDL = ("CREATE", "ALTER", "DROP")


# tables kept on Turso only, never in the in-memory copy: big files (payment receipts) that are read one
# at a time, when someone opens one. The Store reads and writes them on Turso directly.
NOT_COPIED = ("receipts", "dish_photos")


class Replica:
    """Turso, with a copy of the whole database in this process's memory.

    Every Turso call is a network round trip, and the bot runs on one event loop: while it waits for
    the database, nothing else moves. So the copy answers every read (the polls, the staff screens, the
    menu) in microseconds, and, by default, every write too: a write is saved in the copy, answered at
    once, and sent on to Turso in the order it was made by a background thread, many in one round trip.
    Turso being slow, or away for a while, then slows nobody down; the writes wait and go out when it's
    back. (`behind=False`, DB_MEMORY_COPY=sync: each write goes to Turso first and the app waits for it.)

    A copy only stays right while its process is the only writer. Turso holds a lease (SYNC_TABLE) for
    that: only the instance holding it keeps a copy. When a new instance starts while the old one is still
    running (a deploy), it reads and writes straight to Turso until the old one has sent everything and
    let go, or has stopped renewing the lease, and then loads its own copy.

    Each batch sent to Turso is one all-or-nothing transaction that also records a position number, so a
    batch whose answer got lost is never sent twice. If Turso answers differently than the copy did (a
    hand edit in Turso's dashboard can do that), Turso wins: the copy is loaded again. A full reload also
    runs in the background now and then (`refresh`), which picks up anything changed by hand.
    """

    def __init__(self, url: str, token: str = "", timeout: float = 8, behind: bool = True) -> None:
        self.url, self.token, self.timeout = url, token, timeout
        self.remote = Turso(url, token, timeout)   # the caller's own: straight reads/writes, schema changes
        self.behind = behind
        self._lock = threading.RLock()             # guards the copy
        self.local: sqlite3.Connection | None = None
        self._version = 0      # goes up with every write: a load of the copy that overlaps one is dropped
        self.reloads = 0
        self.on_reload = None  # called when a new copy replaces the old one
        self.me = uuid.uuid4().hex[:12]
        self._owner = False    # we hold the lease
        # A deploy runs two instances for a while. Then neither keeps a copy: both write straight to Turso, so
        # only Turso numbers new rows. The one without the lease says it's running (`wants`); the one with it
        # drops its copy and says so (`copy_held`), and the newcomer holds its writes until it has.
        self._others = False       # (the lease holder) another instance is running
        self._other_copy = False   # (without the lease) the holder still writes into its own copy
        self._hold_until = 0.0     # how long writes wait for that, at most (it may have stopped answering)
        self._looked = threading.Event()   # the first look at the lease is done (writes wait for it, briefly)
        self._n = 0            # batches saved by this instance
        self._pending: collections.deque = collections.deque()   # (when, [(sql, params, result in the copy)])
        self._cv = threading.Condition()
        self._unsure: tuple[str, int] | None = None   # (position, how many queued items) of a batch with no answer
        self._stale = False    # Turso answered differently than the copy: load it again when nothing is queued
        self._closing = False
        self._busy_loads = 0
        # Two instances at once (a deploy): both keep a copy for reads, and both save every change on Turso
        # first ("shared"), so Turso numbers every new row and nobody waits. Every write moves Turso's change
        # mark (SYNC_TABLE.pos); an instance that sees it move without its own write loads its copy again.
        self._shared = False
        self._seen_pos: str | None = None   # Turso's change mark that the copy here includes
        self._turso_pos: str | None = None  # the mark as last seen on Turso
        self._loaded_at = 0.0
        self._wn = 0                        # writes this instance saved on Turso directly
        self._other_alive = False           # (without the lease) another instance holds it and is running
        self._ready = threading.Event()     # the copy is loaded and this instance may write: serve requests
        self._pinger: Turso | None = None
        self.lost = 0          # writes Turso refused after the app was told they were saved
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        """Begin keeping the copy (after the schema is set up)."""
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, name="turso-copy", daemon=True)
            self._worker.start()
            # a script or a stopped bot that never called close() still saves what's waiting on its way out
            atexit.register(self.close)
            # A deploy: the old instance must stop numbering rows in its copy before this one writes. Waiting for
            # that here, before the web server starts, means no request ever waits for it.
            if not self._ready.wait(STARTUP_WAIT):
                log.warning("starting without the database copy ready (Turso slow or the old instance busy); "
                            "it is loaded in the background")

    @property
    def primary(self) -> bool:
        """This instance runs the timed jobs: it holds the lease, or no other instance is running."""
        return self._owner or not self._other_alive

    @property
    def shared(self) -> bool:
        return self._shared

    # ---- the same calls as Turso -------------------------------------------------
    def execute(self, sql: str, params: tuple = ()) -> Result:
        return self.execute_many([(sql, params)])[0]

    def execute_many(self, statements: list[tuple[str, tuple]],
                     tolerate: tuple[str, ...] = ()) -> list[Result | None]:
        if any(s.lstrip().upper().startswith("PRAGMA") for s, _ in statements):
            return self.remote.execute_many(statements, tolerate)   # schema checks at start-up: ask Turso
        if any(s.lstrip().upper().startswith(_DDL) for s, _ in statements):
            self.flush()                                             # schema changes: Turso, then a new copy
            with self._lock:
                self._version += 1
                try:
                    return self.remote.execute_many(statements, tolerate)
                finally:
                    self._drop()
        if _read_only(statements):
            return self._read(statements)
        return self._write(statements, False, tolerate)

    def transaction(self, statements: list[tuple[str, tuple]]) -> list[Result]:
        if _read_only(statements):
            return self._read(statements)
        return self._write(statements, True)

    def ping(self) -> bool:
        """Is Turso itself reachable (not just the copy)? Its own connection, so it can run in a thread."""
        try:
            if self._pinger is None:   # (one connection, kept: the health check asks every 30 s)
                self._pinger = Turso(self.url, self.token, timeout=5)
            return self._pinger.execute("SELECT 1 AS ok").fetchone() is not None
        except Exception:
            self._pinger = None
            return False

    def flush(self, timeout: float | None = 30) -> bool:
        """Wait until every write made so far is saved on Turso. True if it is."""
        end = None if timeout is None else time.monotonic() + timeout
        with self._cv:
            while self._pending:
                left = None if end is None else end - time.monotonic()
                if left is not None and left <= 0:
                    break
                self._cv.wait(left if left is not None else 1)
            return not self._pending

    def close(self, timeout: float = 20) -> bool:
        """At shutdown: send what's waiting, then let go of the lease for the next instance."""
        if self._worker is None or not self._worker.is_alive():
            return not self._pending
        saved = self.flush(timeout)
        with self._cv:
            self._closing = True
            self._cv.notify_all()
        if self._worker is not None:
            self._worker.join(5)
        if not saved:
            log.error("shutting down with %d change(s) not yet saved on Turso", self.backlog()[0])
        return saved

    def backlog(self) -> tuple[int, float]:
        """Writes not yet on Turso, and how many seconds the oldest has waited."""
        with self._cv:
            if not self._pending:
                return 0, 0.0
            return sum(len(i[1]) for i in self._pending), time.monotonic() - self._pending[0][0]

    # ---- reads and writes ------------------------------------------------------------
    def _read(self, statements) -> list[Result]:
        with self._lock:
            if self.local is None:            # no copy (yet): ask Turso
                if self._pending:
                    self.flush(30)
                return self.remote.execute_many(statements)
            return [_local_result(self.local.execute(sql, params)) for sql, params in statements]

    def _write(self, statements, together: bool, tolerate: tuple[str, ...] = ()):
        if not self._looked.is_set() and self._worker is not None:
            self._looked.wait(5)
            self._looked.set()   # (Turso away at start: don't wait again)
        if self._other_copy and not self._owner and self.local is None:
            # A deploy: the old instance still numbers new rows in its own copy. Writing straight to Turso now
            # could give two orders the same number, so wait (briefly) until it has saved everything and stopped.
            end = self._hold_until
            with self._cv:
                while self._other_copy and not self._owner and time.monotonic() < end:
                    self._cv.wait(max(0.0, end - time.monotonic()))
        with self._lock:
            self._version += 1
            if self.local is None:            # no copy (yet): straight to Turso
                if self._pending:
                    self.flush(30)        # (after what's still on its way, to keep the order)
                return self.remote.transaction(statements) if together \
                    else self.remote.execute_many(statements, tolerate)
            if not self.behind or self._shared:
                if self._pending:
                    self.flush(30)    # (only right after losing the lease: what's queued goes first, in order)
                return self._write_through(statements, together, tolerate)
            db, out, done = self.local, [], []
            try:
                for sql, params in statements:
                    try:
                        r = _local_result(db.execute(sql, params))
                    except sqlite3.Error as e:
                        if not together and tolerate and any(t in str(e) for t in tolerate):
                            out.append(None)
                            continue
                        raise
                    out.append(r)
                    done.append((sql, params, r))
            except sqlite3.Error as e:
                if together:
                    db.rollback()   # all or nothing, like Turso
                    done = []
                else:
                    db.commit()     # one after another, like Turso: the ones before stay saved
                self._queue(done)
                raise TursoError(str(e)) from None
            db.commit()
            self._queue(done)
            return out

    def _write_through(self, statements, together: bool, tolerate):
        """Save on Turso first (it numbers new rows), then the same in the copy. Each write also moves Turso's
        change mark; if it had moved since the copy was loaded, another instance wrote meanwhile and the
        copy is loaded again (in the background: this write is answered at once)."""
        self._wn += 1
        pos = f"{self.me}:w{self._wn}"
        mark = (f"UPDATE {SYNC_TABLE} SET prev_pos = pos, pos = ? WHERE id = 1 RETURNING prev_pos", (pos,))
        try:
            if together:
                try:
                    res = self.remote.transaction([mark, *statements])
                except TursoError as e:
                    if SYNC_TABLE not in str(e) and "prev_pos" not in str(e):
                        raise
                    _lease_table(self.remote)      # (the mark's table was removed by hand: make it again)
                    res = self.remote.transaction([mark, *statements])
            else:
                # (an error about the mark itself never fails the caller's own statements)
                res = self.remote.execute_many([mark, *statements], (*tolerate, SYNC_TABLE, "prev_pos"))
        except TursoError:
            if together:
                raise              # Turso answered: it rolled back, nothing changed
            self._unsure_copy()    # some may have run before the error
            raise
        except Exception:
            self._unsure_copy()    # no answer: we can't know whether it was saved
            raise
        m, res = res[0], res[1:]
        prev = (m.fetchone() or {}).get("prev_pos") if m is not None else None
        if m is not None and prev == self._seen_pos:
            self._seen_pos = self._turso_pos = pos   # nobody else wrote in between: the copy is still whole
        else:
            self._seen_pos = None
            self._stale = True
        try:
            for (sql, params), theirs in zip(statements, res):
                if theirs is None:
                    continue
                _number_like(self.local, sql, theirs)
                mine = _local_result(self.local.execute(sql, params))
                _align(self.local, sql, mine, theirs)
                _same(mine, theirs, sql)
            self.local.commit()
        except Exception as e:
            try:
                self.local.rollback()
            except sqlite3.Error:
                pass
            if not self._shared:
                log.warning("database copy out of step (%s); loading it again from Turso", e)
            self._unsure_copy()
        return res

    def _unsure_copy(self) -> None:
        """The copy may not match Turso. Alone, stop using it until it's loaded again (reads ask Turso
        meanwhile). During a deploy, keep reading it: it's loaded again within a second or so, and
        nobody waits for Turso."""
        if self._shared:
            self._out_of_step()
        else:
            self._drop()

    def _out_of_step(self) -> None:
        """The copy may differ from Turso: load it again soon (reads use it meanwhile; Turso has the truth)."""
        with self._cv:
            self._stale = True
            self._seen_pos = None
            self._cv.notify_all()

    def _queue(self, done) -> None:
        if done:
            with self._cv:
                self._pending.append((time.monotonic(), done))
                self._cv.notify_all()

    def _drop(self) -> None:
        """Stop using the copy: reads and writes go to Turso until a new one is loaded."""
        with self._lock:
            if self.local is not None:
                self.local.close()
            self.local = None
        with self._cv:
            self._cv.notify_all()

    # ---- the background thread ---------------------------------------------------------
    def _run(self) -> None:
        remote = Turso(self.url, self.token, self.timeout)
        tries, beat, said = 0, 0.0, False
        while True:
            try:
                with self._cv:
                    if self._closing and not self._pending:
                        break
                    if self._owner and not self._pending and not self._closing and not self._shared \
                            and self.local is not None and not self._stale:
                        self._cv.wait(max(0.0, beat + BEAT_SECONDS - time.monotonic()))
                    items, count = [], 0
                    for item in self._pending:
                        if items and count + len(item[1]) > BATCH_STATEMENTS:
                            break
                        items.append(item)
                        count += len(item[1])
                if items:
                    self._save(remote, items)   # also renews the lease
                    beat = time.monotonic()
                elif self._closing:
                    continue
                elif not self._owner:
                    if self._claim(remote):
                        beat, said = time.monotonic(), False
                        if self.local is not None:
                            self._shared = True   # (until the copy is loaded fresh: the old one may just have written)
                        continue
                    if self._other_copy:
                        # the old instance still numbers new rows in its own copy: it stops when it sees us
                        if not said:
                            log.info("another instance still keeps the database copy; waiting for it to hand over")
                            said = True
                    else:
                        self._shared = True
                        self._keep_shared(remote)
                    with self._cv:
                        self._cv.wait(1)
                    continue
                elif self._others:
                    # another instance is running (a deploy): both save every change on Turso directly
                    if not self._shared:
                        with self._lock, self._cv:
                            if not self._pending:
                                self._shared = True
                        if not self._shared:
                            continue      # (the writes still queued go out first)
                        log.info("another instance started: both save every change on Turso directly")
                    self._beat(remote)    # says so, and looks whether the other one still runs
                    beat = time.monotonic()
                    self._keep_shared(remote)
                    with self._cv:
                        self._cv.wait(1)
                    continue
                elif self._shared:
                    # alone again (the other one stopped, or this one just took over): a fresh copy, then back
                    # to saving in the copy first
                    if self._refresh_shared(remote, unshare=True):
                        log.info("this instance alone again: the copy answers writes too")
                        self._beat(remote)
                        beat = time.monotonic()
                    else:
                        with self._cv:
                            self._cv.wait(0.2)
                    continue
                elif self.local is None or self._stale:
                    self._load_copy(remote)
                    if self.local is not None:
                        self._beat(remote)   # at once: "I keep a copy", so a newcomer waits for it to go
                    beat = time.monotonic()
                elif time.monotonic() - beat >= BEAT_SECONDS:
                    self._beat(remote)
                    beat = time.monotonic()
                if self.local is not None and not self._stale:
                    self._ready.set()
                tries = 0
            except _LeaseLost:
                log.error("another instance took over the database copy; saving on Turso directly")
                with self._lock:
                    self._owner = False
                    self._shared = True
                self._out_of_step()
            except Exception as e:
                wait = RETRY_WAITS[min(tries, len(RETRY_WAITS) - 1)]
                n, age = self.backlog()
                log.warning("Turso: %s (%d change(s) waiting, oldest %.0fs); trying again in %ss",
                            e, n, age, wait)
                tries += 1
                end = time.monotonic() + wait   # (new writes don't cut the wait short: Turso won't be back sooner)
                with self._cv:
                    while not self._closing and time.monotonic() < end:
                        self._cv.wait(end - time.monotonic())
        if self._owner:
            try:
                remote.execute(f"UPDATE {SYNC_TABLE} SET owner = '' WHERE id = 1 AND owner = ?", (self.me,))
            except Exception as e:
                log.warning("could not let go of the database copy lease (%s); the next instance waits %ss",
                            e, LEASE_SECONDS)
            self._owner = False

    def _keep_shared(self, remote: Turso) -> None:
        """While two instances run: load the copy again when Turso changed (or now and then)."""
        if (self.local is None or self._stale or self._turso_pos != self._seen_pos
                or time.monotonic() - self._loaded_at > SHARED_REFRESH):
            self._refresh_shared(remote)
        if self.local is not None:
            self._ready.set()

    def _refresh_shared(self, remote: Turso, unshare: bool = False) -> bool:
        """A fresh copy that no write overlapped (Turso's change mark the same before and after)."""
        with self._lock:
            version = self._version
        got = self._load_consistent(remote)
        if got is None:
            return False
        fresh, pos = got
        with self._lock:
            if version != self._version or (unshare and (self._pending or self._others)):
                fresh.close()
                return False
            self._swap(fresh, quiet=True)
            self._seen_pos, self._turso_pos, self._loaded_at = pos, pos, time.monotonic()
            if unshare:
                self._shared = False
            return True

    def _load_consistent(self, remote: Turso):
        """(copy, change mark) if nothing was written on Turso while loading, else None."""
        before = _pos(remote)
        fresh = self._load(remote)
        after = _pos(remote)
        if before != after:
            fresh.close()
            return None
        return fresh, after

    def _claim(self, remote: Turso) -> bool:
        _lease_table(remote)
        now = time.time()
        r = remote.execute(f"UPDATE {SYNC_TABLE} SET owner = ?, beat = ?, copy_held = 0 WHERE id = 1 "
                           "AND (owner = '' OR owner = ? OR beat < ?)", (self.me, now, self.me, now - LEASE_SECONDS))
        row = None
        if r.rowcount != 1:   # someone else has it: say we're running, and see whether it still keeps a copy
            _again(remote.execute, f"UPDATE {SYNC_TABLE} SET wants = ?, wants_at = ? WHERE id = 1", (self.me, now))
            row = _again(remote.execute,
                         f"SELECT owner, beat, copy_held, pos FROM {SYNC_TABLE} WHERE id = 1").fetchone()
        with self._cv:
            self._owner = r.rowcount == 1
            alive = bool(row and row.get("owner") and now - (row.get("beat") or 0) < LEASE_SECONDS)
            held = bool(alive and row.get("copy_held"))
            if held and not self._other_copy:
                self._hold_until = time.monotonic() + HANDOVER_WAIT
            self._other_copy = held
            self._other_alive = alive and not self._owner
            if row is not None:
                self._turso_pos = row.get("pos")
            self._cv.notify_all()
        self._looked.set()
        return self._owner

    def _see_others(self, row) -> None:
        """Has another instance said it's running (lately)?"""
        self._others = bool(row and row.get("wants") and row["wants"] != self.me
                            and time.time() - (row.get("wants_at") or 0) < OTHERS_SECONDS)
        if row and "pos" in row:
            self._turso_pos = row.get("pos")

    def _beat(self, remote: Turso) -> None:
        try:
            r = _again(remote.execute, f"UPDATE {SYNC_TABLE} SET beat = ?, copy_held = ? WHERE id = 1 AND owner = ?",
                       (time.time(), int(self.local is not None and not self._shared), self.me))
        except TursoError as e:
            if "no such table" not in str(e):
                raise
            raise _LeaseLost() from None
        if r.rowcount != 1:
            raise _LeaseLost()
        self._see_others(_again(remote.execute,
                                f"SELECT wants, wants_at, pos FROM {SYNC_TABLE} WHERE id = 1").fetchone())

    def _done(self, k: int) -> None:
        with self._cv:
            for _ in range(k):
                self._pending.popleft()
            self._cv.notify_all()

    def _save(self, remote: Turso, items: list) -> None:
        """Send queued writes to Turso as one transaction; if Turso refuses it, one by one."""
        if self._unsure is not None:       # the last try got no answer: did it save?
            pos, k = self._unsure
            row = remote.execute(f"SELECT pos FROM {SYNC_TABLE} WHERE id = 1").fetchone()
            self._unsure = None
            if row and row["pos"] == pos:
                self._n += 1
                self._done(k)
                return
        try:
            self._commit(remote, items)
        except TursoError as e:
            if _passing(e):
                raise
            if len(items) == 1:
                self.lost += len(items[0][1])
                self._stale = True
                log.error("Turso refused a change that was already confirmed here, so it is lost (%s): %s",
                          e, items[0][1][0][0][:80])
                self._done(1)
                return
            for item in items:             # find the one Turso refuses; save the rest
                self._save(remote, [item])

    def _commit(self, remote: Turso, items: list) -> None:
        writes = [w for _, done in items for w in done]
        pos = f"{self.me}:{self._n + 1}"
        steps = [(sql, params) for sql, params, _ in writes]
        steps += [(f"UPDATE {SYNC_TABLE} SET pos = ?, beat = CASE WHEN owner = ? THEN ? ELSE beat END WHERE id = 1",
                   (pos, self.me, time.time())),
                  (f"SELECT owner, wants, wants_at FROM {SYNC_TABLE} WHERE id = 1", ())]
        try:
            res = remote.transaction(steps)
        except TursoError as e:
            if f"no such table: {SYNC_TABLE}" in str(e):   # removed by hand: make it again, send again
                _lease_table(remote)
                raise _LeaseLost() from None
            raise                          # Turso answered: rolled back, nothing saved
        except Exception:
            self._unsure = (pos, len(items))
            raise
        self._n += 1
        if not self._shared:
            self._seen_pos = pos   # (only this instance writes: the copy has everything up to this mark)
        self._done(len(items))
        lease = res[-1].fetchone() or {}
        if self._owner and lease.get("owner") != self.me:
            raise _LeaseLost()             # saved, but someone else holds the lease now
        for (sql, _, mine), theirs in zip(writes, res):
            try:
                _same(mine, theirs, sql)
            except ValueError as e:
                if not self._stale:
                    log.warning("database copy out of step (%s); loading it again from Turso", e)
                self._stale = True
        if self._owner:
            self._see_others(lease)

    def _load_copy(self, remote: Turso) -> None:
        """Load the copy from Turso and start using it. While writes keep coming, they are paused for the
        load after a few tries (only at start-up or after a problem)."""
        if self._busy_loads >= QUIET_TRIES:
            with self._lock:
                if self._pending:
                    return
                pos = _pos(remote)
                self._swap(self._load(remote))
                self._seen_pos = self._turso_pos = pos
                self._loaded_at = time.monotonic()
            self._busy_loads = 0
            return
        if self.refresh(remote):
            self._busy_loads = 0
        else:
            self._busy_loads += 1

    def _swap(self, fresh: sqlite3.Connection, quiet: bool = False) -> None:
        with self._lock:
            if self.local is not None:
                if not quiet and _fingerprint(self.local) != _fingerprint(fresh):
                    log.warning("database copy differed from Turso (edited by hand?); using Turso's")
                self.local.close()
            self.local, self.reloads, self._stale = fresh, self.reloads + 1, False
            if self.on_reload:
                self.on_reload()

    @staticmethod
    def _load(remote: Turso) -> sqlite3.Connection:
        """A fresh in-memory copy of every table, index and AUTOINCREMENT counter."""
        start = time.monotonic()
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level="DEFERRED")
        schema = [i for i in remote.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL "
                                            "AND name NOT LIKE 'sqlite_%' ORDER BY type = 'index'").rows
                  if i["tbl_name"] != SYNC_TABLE and i["tbl_name"] not in NOT_COPIED]
        for item in schema:
            db.execute(item["sql"])
        total = 0
        for t in (i["name"] for i in schema if i["type"] == "table"):
            info = list(db.execute(f"PRAGMA table_info({t})"))
            cols = [c[1] for c in info]
            keyed = any(c[5] == 1 and c[2].upper() == "INTEGER" for c in info) and sum(c[5] > 0 for c in info) == 1
            names = ", ".join(cols if keyed else ["rowid", *cols])
            last = -(2 ** 63)
            while True:   # page by rowid so a big table never needs one huge reply
                page = remote.execute(f"SELECT rowid AS rid__, * FROM {t} WHERE rowid > ? ORDER BY rowid LIMIT 2000",
                                      (last,)).rows
                if not page:
                    break
                db.executemany(f"INSERT INTO {t} ({names}) VALUES ({', '.join('?' * (len(cols) + (not keyed)))})",
                               [[r[c] for c in cols] if keyed else [r["rid__"], *(r[c] for c in cols)] for r in page])
                last, total = page[-1]["rid__"], total + len(page)
        seq = remote.execute_many([("SELECT name FROM sqlite_master WHERE name = 'sqlite_sequence'", ())])[0].rows
        if seq:
            for r in remote.execute("SELECT name, seq FROM sqlite_sequence").rows:
                db.execute("DELETE FROM sqlite_sequence WHERE name = ?", (r["name"],))
                db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (r["name"], r["seq"]))
        db.commit()
        log.info("database copy loaded: %d rows in %.1fs", total, time.monotonic() - start)
        return db

    def refresh(self, remote: Turso | None = None) -> bool:
        """Load a fresh copy from Turso (from a background thread) and swap it in, unless something was
        written meanwhile or is still on its way to Turso (then try again later). True if swapped."""
        if not self._owner or self._shared:
            return False   # (while two instances run, the background thread keeps the copy fresh)
        with self._lock:
            if self._pending:
                return False
            version = self._version
        got = self._load_consistent(remote or Turso(self.url, self.token))
        if got is None:
            return False
        fresh, pos = got
        with self._lock:
            if version != self._version or self._pending or not self._owner or self._shared:
                fresh.close()
                return False
            self._swap(fresh)
            self._seen_pos, self._turso_pos, self._loaded_at = pos, pos, time.monotonic()
            return True


def _again(call, *args):
    """A lease step (safe to repeat: it only stamps the time or reads): on a dropped idle connection, once more."""
    try:
        return call(*args)
    except (httpx.RemoteProtocolError, httpx.ReadError):
        return call(*args)


class _LeaseLost(Exception):
    pass


def _lease_table(remote: Turso) -> None:
    remote.execute_many([
        (f"CREATE TABLE IF NOT EXISTS {SYNC_TABLE} (id INTEGER PRIMARY KEY, owner TEXT NOT NULL DEFAULT '', "
         "beat REAL NOT NULL DEFAULT 0, pos TEXT NOT NULL DEFAULT '')", ()),
        (f"INSERT OR IGNORE INTO {SYNC_TABLE} (id) VALUES (1)", ()),
        # a newer instance (a deploy) asks the one holding the copy to hand over
        (f"ALTER TABLE {SYNC_TABLE} ADD COLUMN wants TEXT NOT NULL DEFAULT ''", ()),
        (f"ALTER TABLE {SYNC_TABLE} ADD COLUMN wants_at REAL NOT NULL DEFAULT 0", ()),
        (f"ALTER TABLE {SYNC_TABLE} ADD COLUMN copy_held INTEGER NOT NULL DEFAULT 1", ()),
        # the change mark before the last write (see Replica._write_through)
        (f"ALTER TABLE {SYNC_TABLE} ADD COLUMN prev_pos TEXT NOT NULL DEFAULT ''", ())],
        tolerate=("duplicate column",))


def _pos(remote: Turso) -> str | None:
    """Turso's change mark: it moves with every write any instance saves there."""
    try:
        row = _again(remote.execute, f"SELECT pos FROM {SYNC_TABLE} WHERE id = 1").fetchone()
    except TursoError as e:
        if "no such table" not in str(e):
            raise
        return None
    return row.get("pos") if row else None


def _passing(e: TursoError) -> bool:
    """A refusal that isn't about the change itself: send it again later rather than give it up."""
    msg = str(e).lower()
    return any(w in msg for w in ("auth token", "busy", "locked"))


def _same(mine: Result, theirs: Result, sql: str) -> None:
    """Did the copy and Turso do the same thing? Raises ValueError if not."""
    head = sql.lstrip()[:7].upper()
    if head.startswith("SELECT"):
        if len(mine.rows) != len(theirs.rows):
            raise ValueError(f"different rows here and on Turso: {sql[:60]}")
        return
    if mine.rowcount != theirs.rowcount:
        raise ValueError(f"{mine.rowcount} rows here, {theirs.rowcount} on Turso: {sql[:60]}")
    plain_insert = head == "INSERT " and " ON CONFLICT" not in sql.upper() and mine.rowcount == 1
    if plain_insert and mine.lastrowid != theirs.lastrowid:
        raise ValueError(f"new row {mine.lastrowid} here, {theirs.lastrowid} on Turso: {sql[:60]}")


_INSERT_INTO = re.compile(r"^\s*INSERT\s+(?:OR\s+\w+\s+)?INTO\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)


def _number_like(db: sqlite3.Connection, sql: str, theirs: Result) -> None:
    """Before a new row goes into the copy: make the copy give it the number Turso gave it (orders, cash
    handovers), so later steps that say last_insert_rowid() mean the same row here and on Turso."""
    if theirs.rowcount != 1 or not theirs.lastrowid or " ON CONFLICT" in sql.upper():
        return
    found = _INSERT_INTO.match(sql)
    if not found:
        return
    table = found.group(1)
    auto = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? AND sql LIKE '%AUTOINCREMENT%'",
                      (table,)).fetchone()
    if not auto:
        return
    if db.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (theirs.lastrowid - 1, table)).rowcount == 0:
        db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, theirs.lastrowid - 1))


def _align(db: sqlite3.Connection, sql: str, mine: Result, theirs: Result) -> None:
    """A new row got another number in the copy than on Turso (another instance added rows the copy hasn't
    loaded yet): give it Turso's number here too, so the copy finds it by the number the app was given."""
    if mine.rowcount != 1 or theirs.rowcount != 1 or mine.lastrowid == theirs.lastrowid or theirs.lastrowid is None:
        return
    if " ON CONFLICT" in sql.upper():
        return
    found = _INSERT_INTO.match(sql)
    if not found:
        return
    table = found.group(1)
    db.execute(f"UPDATE {table} SET rowid = ? WHERE rowid = ?", (theirs.lastrowid, mine.lastrowid))
    try:
        db.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?", (theirs.lastrowid, table))
    except sqlite3.Error:
        pass   # (no AUTOINCREMENT table here)
    mine.lastrowid = theirs.lastrowid
    if mine.rows and "id" in mine.rows[0]:   # (INSERT ... RETURNING id)
        mine.rows[0]["id"] = theirs.lastrowid


def _local_result(cur: sqlite3.Cursor) -> Result:
    r = Result({})
    names = [d[0] for d in cur.description or ()]
    r.rows = [dict(zip(names, row)) for row in cur.fetchall()]
    r.lastrowid, r.rowcount = cur.lastrowid, max(cur.rowcount, 0)
    return r


def _fingerprint(db: sqlite3.Connection) -> list:
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return [(t, db.execute(f"SELECT COUNT(*), TOTAL(rowid) FROM {t}").fetchone()) for t in tables]
