"""A small client for a Turso (libSQL) database over its HTTP API.

Turso speaks SQLite, so the bot's SQL works unchanged. Each statement is one HTTPS request
to <database>/v2/pipeline; the connection is kept open between requests.
"""
from __future__ import annotations

import base64

import httpx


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
    def __init__(self, url: str, token: str = "", timeout: float = 20) -> None:
        url = url.strip()
        if url.startswith("libsql://"):
            url = "https://" + url[len("libsql://"):]
        self.endpoint = url.rstrip("/") + "/v2/pipeline"
        headers = {"Authorization": f"Bearer {token.strip()}"} if token.strip() else {}
        self.http = httpx.Client(headers=headers, timeout=timeout)

    def execute_many(self, statements: list[tuple[str, tuple]]) -> list[Result]:
        reqs = [{"type": "execute", "stmt": {"sql": sql, "args": [_arg(a) for a in params]}}
                for sql, params in statements]
        body = {"requests": reqs + [{"type": "close"}]}
        for attempt in (1, 2):  # one retry for a dropped connection
            try:
                r = self.http.post(self.endpoint, json=body)
                break
            except httpx.TransportError:
                if attempt == 2:
                    raise
        if r.status_code in (401, 403):
            raise TursoError("Turso refused the auth token (check TURSO_AUTH_TOKEN)")
        r.raise_for_status()
        out = []
        for res in r.json()["results"][:-1]:
            if res.get("type") != "ok":
                raise TursoError(res.get("error", {}).get("message", str(res)))
            out.append(Result(res["response"]["result"]))
        return out

    def execute(self, sql: str, params: tuple = ()) -> Result:
        return self.execute_many([(sql, params)])[0]
