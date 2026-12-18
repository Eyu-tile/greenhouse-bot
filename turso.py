"""A small client for a Turso (libSQL) database over its HTTP API.

Turso speaks SQLite, so the bot's SQL works unchanged. Each call is one HTTPS request
to <database>/v2/pipeline; the connection is kept open between requests.
"""
from __future__ import annotations

import base64
import logging
import time

import httpx

log = logging.getLogger(__name__)

RETRY_STATUS = (429, 502, 503, 504)  # the server is busy or restarting: safe to ask again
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
    if t == "blob":
        return base64.b64decode(v.get("base64", ""))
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
            if r.status_code in RETRY_STATUS and busy < len(BACKOFF):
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
