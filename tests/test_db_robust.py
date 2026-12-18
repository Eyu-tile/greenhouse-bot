"""Storage robustness: idempotent orders, conditional updates, atomic writes, payments and promos.

Runs on a SQLite file, or on TEST_DATABASE_URL (Turso / Postgres) like the flow tests.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

import httpx
import pytest

import db
import turso
from db import Session, Store

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "")
TOKEN = os.getenv("TEST_DATABASE_TOKEN", "")
TABLES = ("sessions", "orders", "support_links", "staff", "invites", "settings", "rider_locations", "applications",
          "cash_handovers", "payments")
ON_TURSO = TEST_DATABASE_URL.startswith(("libsql://", "http"))


def _fresh() -> str:
    if ON_TURSO:
        turso.Turso(TEST_DATABASE_URL, TOKEN).execute_many([(f"DROP TABLE IF EXISTS {t}", ()) for t in TABLES])
    elif TEST_DATABASE_URL:
        import psycopg
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as c:
            c.execute("DROP TABLE IF EXISTS " + ", ".join(TABLES))
    return TEST_DATABASE_URL


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "t.db"), _fresh(), TOKEN)


def _session(store, user_id=1001, delivery=False) -> Session:
    s = store.get_session(user_id, user_id, "Abel")
    s.cart = {"burger": 2}
    s.fulfillment = "delivery" if delivery else "pickup"
    s.address = "Bole" if delivery else ""
    s.phone = "+251911000000"
    return s


ITEMS = [{"key": "burger", "name": "Burger (large)", "qty": 2, "unit": 45000, "total": 90000, "note": "no onion"}]


def _count(store, table="orders") -> int:
    return int(store._q(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])


# ---- orders ------------------------------------------------------------------
def test_create_order_is_idempotent_per_key_and_keeps_items(store):
    s = _session(store, delivery=True)
    a = store.create_order(s, "GH", 90000, 5000, "cash", False, order_key="k-1", items=ITEMS, promo="X")
    b = store.create_order(s, "GH", 90000, 5000, "cash", False, order_key="k-1", items=ITEMS)
    assert a.id == b.id and _count(store) == 1
    assert a.code == f"#GH-{200 + a.id}"
    assert a.items == ITEMS and a.order_key == "k-1" and a.promo == "X" and a.code_fails == 0
    assert len(a.drop_code) == 4 and a.total == 95000
    assert store.order_by_key(s.user_id, "k-1").id == a.id
    assert store.order_by_key(s.user_id, "other") is None
    # another customer may use the same key; no key means always a new order
    other = store.create_order(_session(store, 2002), "GH", 1000, 0, "cash", False, order_key="k-1")
    c = store.create_order(s, "GH", 1000, 0, "cash", False)
    d = store.create_order(s, "GH", 1000, 0, "cash", False)
    assert len({a.id, other.id, c.id, d.id}) == 4
    assert c.items == [] and c.order_key == ""
    assert store.get_order(a.id).items == ITEMS


def test_create_order_rejects_unknown_fields_and_saves_nothing(store):
    s = _session(store)
    with pytest.raises(ValueError):
        store.create_order(s, "GH", 1000, 0, "cash", False, bogus=1)
    with pytest.raises(ValueError):
        store.update_order(1, bogus=1)
    assert _count(store) == 0


def test_create_order_same_key_from_many_threads_makes_one_order(store):
    s = _session(store)
    ids, errors = [], []

    def place():
        try:
            ids.append(store.create_order(s, "GH", 1000, 0, "cash", False, order_key="same").id)
        except Exception as e:  # pragma: no cover - shown on failure
            errors.append(e)

    threads = [threading.Thread(target=place) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(set(ids)) == 1 and _count(store) == 1


def test_update_order_items_and_conditional_update(store):
    o = store.create_order(_session(store, delivery=True), "GH", 1000, 0, "cash", False)
    assert store.update_order(o.id, items=ITEMS).items == ITEMS
    # only from the listed statuses
    assert store.update_order_if(o.id, (db.READY,), status=db.OUT_FOR_DELIVERY) is None
    up = store.update_order_if(o.id, (db.NEW,), status=db.ACCEPTED, accepted_at=123.0)
    assert up.status == db.ACCEPTED and up.accepted_at == 123.0
    assert store.update_order_if(o.id, (db.NEW,), status=db.REJECTED) is None  # second tap loses
    # take: first rider wins, the second doesn't, the first may repeat
    assert store.update_order_if(o.id, (db.ACCEPTED, db.READY), rider_id=7, rider_name="R7").rider_id == 7
    assert store.update_order_if(o.id, (db.ACCEPTED, db.READY), rider_id=8, rider_name="R8") is None
    assert store.get_order(o.id).rider_name == "R7"
    assert store.update_order_if(o.id, (db.ACCEPTED,), rider_id=7, status=db.READY).status == db.READY
    # rider_id=None clears without a rider check
    cleared = store.update_order_if(o.id, (db.READY,), rider_id=None, rider_name="")
    assert cleared.rider_id is None and cleared.rider_name == ""
    assert store.update_order_if(o.id, (), status=db.NEW) is None
    with pytest.raises(ValueError):
        store.update_order_if(o.id, (db.READY,), bogus=1)


def test_bump_code_fail_counts(store):
    o = store.create_order(_session(store, delivery=True), "GH", 1000, 0, "cash", False)
    assert [store.bump_code_fail(o.id) for _ in range(3)] == [1, 2, 3]
    assert store.get_order(o.id).code_fails == 3
    assert store.bump_code_fail(999999) == 0


# ---- cash ----------------------------------------------------------------------
def _delivered_cash(store, rider, total) -> db.Order:
    o = store.create_order(_session(store, delivery=True), "GH", total, 0, "cash", False)
    return store.update_order(o.id, status=db.DELIVERED, rider_id=rider)


def test_settle_cash_by_ids_and_totals(store):
    a, b, c = (_delivered_cash(store, 7, t) for t in (1000, 2000, 4000))
    _delivered_cash(store, 8, 500)
    assert store.rider_cash_totals() == {7: {"amount": 7000, "orders": 3}, 8: {"amount": 500, "orders": 1}}
    done = store.settle_cash(7, 1, order_ids=[a.id, c.id, 999999])
    assert done["amount"] == 5000 and done["orders"] == 2
    assert store.get_order(a.id).cash_handover == done["id"] and store.get_order(b.id).cash_handover is None
    assert store.settle_cash(7, 1, order_ids=[a.id]) is None      # already settled
    assert store.settle_cash(7, 1, order_ids=[]) is None
    assert store.settle_cash(8, 1, order_ids=[b.id]) is None      # not that rider's
    rest = store.settle_cash(7, 1)
    assert rest["amount"] == 2000 and rest["orders"] == 1
    assert store.settle_cash(7, 1) is None
    assert store.rider_cash_totals() == {8: {"amount": 500, "orders": 1}}
    saved = store.handovers_since(0)
    assert sorted(json.loads(h["order_ids"]) for h in saved if h["rider_id"] == 7) == [[a.id, c.id], [b.id]]


# ---- payments and promos -----------------------------------------------------------
def test_claim_from_failed_release_and_pending(store):
    store.create_payment("tx1", 1001, 5000, {"promo": "SAVE"})
    store.create_payment("tx2", 1001, 5000, {})
    store.create_payment("tx3", 2002, 5000, {})
    assert [p["tx_ref"] for p in store.pending_payments(1001, 0)] == ["tx1", "tx2"]
    assert store.pending_payments(1001, 0)[0]["data"] == {"promo": "SAVE"}
    assert len(store.pending_payments(None, 0)) == 3
    assert store.pending_payments(None, 0, until=0) == []
    store.set_payment("tx1", status="failed")
    assert store.claim_payment("tx1") and not store.claim_payment("tx1")
    assert store.release_payment("tx1") and store.payment("tx1")["status"] == "pending"
    assert not store.release_payment("tx1")                        # not claimed now
    assert store.claim_payment("tx1")
    store.set_payment("tx1", order_id=42)
    assert not store.release_payment("tx1")                        # has its order: keep it
    store.set_payment("tx2", status="cancelled")
    assert not store.claim_payment("tx2")
    with pytest.raises(ValueError):
        store.set_payment("tx2", bogus=1)


def test_promo_uses_count_open_online_payments(store):
    s = _session(store)
    store.create_order(s, "GH", 1000, 0, "cash", False, promo="SAVE")
    assert store.count_promo_uses("SAVE") == 1
    store.create_payment("p1", 1001, 900, {"promo": "SAVE"})
    store.create_payment("p2", 2002, 900, {"promo": "SAVE"})
    store.create_payment("p3", 2002, 900, {"promo": "SAVE10"})   # a different code
    store.create_payment("p4", 2002, 900, {"promo": "SAVE"})
    store._q("UPDATE payments SET created_at = ? WHERE tx_ref = 'p4'", (time.time() - db.PROMO_HOLD - 60,))
    store._commit()
    assert store.count_promo_uses("SAVE") == 3
    assert store.count_promo_uses("SAVE", 1001) == 2
    assert store.count_promo_uses("SAVE", 2002) == 1
    store.claim_payment("p2")                                      # becomes an order: no longer held
    assert store.count_promo_uses("SAVE") == 2


# ---- invites, applications, settings, health --------------------------------------
def test_invite_can_be_used_once(store):
    code = store.create_invite("rider", 1)
    assert store.use_invite(code, 50) == "rider"
    assert store.use_invite(code, 51) is None
    assert store.use_invite("nope", 51) is None
    old = store.create_invite("kitchen", 1)
    store._q("UPDATE invites SET created_at = ? WHERE code = ?", (time.time() - 8 * 24 * 3600, old))
    store._commit()
    assert store.use_invite(old, 52) is None


def test_application_and_staff_fields(store):
    a = store.save_application(77, name="Rider", step="phone")
    assert a["name"] == "Rider" and a["status"] == "draft"
    assert store.save_application(77, phone="0911")["name"] == "Rider"
    assert store.save_application(78)["user_id"] == 78
    with pytest.raises(ValueError):
        store.save_application(77, bogus=1)
    with pytest.raises(ValueError):
        store.update_staff(77, bogus=1)
    store.update_staff(77)  # nothing to change is fine


def test_settings_and_ping(store):
    store.set_setting("k", "v")
    assert store.get_setting("k") == "v"
    store.delete_setting("k")
    assert store.get_setting("k", "gone") == "gone"
    assert store.ping()


def test_reopening_runs_the_migration_again(store, tmp_path):
    again = Store(str(tmp_path / "t.db"), TEST_DATABASE_URL, TOKEN)
    o = again.create_order(_session(again), "GH", 1000, 0, "cash", False, order_key="k", items=ITEMS)
    assert o.items == ITEMS


@pytest.mark.skipif(bool(TEST_DATABASE_URL), reason="builds an old SQLite file")
def test_old_sqlite_file_gets_new_columns(tmp_path):
    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as c:
        c.executescript(db.SCHEMA)  # the first version: no later columns
        c.execute("INSERT INTO orders (code, user_id, chat_id, cart, fulfillment, subtotal, delivery_fee, total, "
                  "payment, created_at) VALUES ('#GH-201', 1, 1, '{}', 'pickup', 1, 0, 1, 'cash', 1)")
    store = Store(path)
    o = store.get_order(1)
    assert o.items == [] and o.order_key == "" and o.code_fails == 0
    names = {r["name"] for r in store._q("PRAGMA index_list(orders)").fetchall()}
    assert {"ux_orders_key", "ix_orders_status", "ix_orders_user"} <= names


# ---- Turso client --------------------------------------------------------------------
@pytest.mark.skipif(not ON_TURSO, reason="needs TEST_DATABASE_URL pointing at Turso / sqld")
def test_turso_transaction_rolls_back_on_error(store):
    with pytest.raises(turso.TursoError):
        store.conn.transaction([("INSERT INTO settings (key, value) VALUES ('a', '1')", ()),
                                ("INSERT INTO nowhere VALUES (1)", ())])
    assert store.get_setting("a", "none") == "none"
    res = store.conn.transaction([("INSERT INTO settings (key, value) VALUES ('b', '2')", ()),
                                  ("SELECT value FROM settings WHERE key = 'b'", ())])
    assert res[-1].fetchone()["value"] == "2"


def _ok_body(n_steps=1) -> dict:
    ok = {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 1}}}
    return {"results": [ok] * n_steps + [{"type": "ok", "response": {"type": "close"}}]}


def _client(handler) -> turso.Turso:
    t = turso.Turso("http://db.test")
    t.http = httpx.Client(transport=httpx.MockTransport(handler))
    return t


def test_turso_retries_only_what_is_safe(monkeypatch):
    monkeypatch.setattr(turso.time, "sleep", lambda s: None)
    calls = []

    def flaky(errors):
        def handler(request):
            calls.append(1)
            if errors:
                e = errors.pop(0)
                if isinstance(e, int):
                    return httpx.Response(e)
                raise e("boom", request=request)
            return httpx.Response(200, json=_ok_body())
        return handler

    # never sent: retried once
    calls.clear()
    assert _client(flaky([httpx.ConnectError])).execute("UPDATE x SET y = 1").rowcount == 1
    assert len(calls) == 2
    with pytest.raises(httpx.ConnectError):
        _client(flaky([httpx.ConnectError, httpx.ConnectError])).execute("UPDATE x SET y = 1")
    # busy server: up to two more tries
    calls.clear()
    assert _client(flaky([503, 429])).execute("UPDATE x SET y = 1").rowcount == 1
    assert len(calls) == 3
    with pytest.raises(httpx.HTTPStatusError):
        _client(flaky([502, 503, 504])).execute("UPDATE x SET y = 1")
    # a write that may have reached the server is never repeated
    calls.clear()
    with pytest.raises(httpx.ReadTimeout):
        _client(flaky([httpx.ReadTimeout])).execute("UPDATE x SET y = 1")
    assert len(calls) == 1
    with pytest.raises(httpx.RemoteProtocolError):
        _client(flaky([httpx.RemoteProtocolError])).execute("INSERT INTO x VALUES (1)")
    # ...but a read is
    calls.clear()
    assert _client(flaky([httpx.RemoteProtocolError])).execute("SELECT 1").rowcount == 1
    assert len(calls) == 2


def test_turso_tolerates_listed_errors():
    def handler(request):
        bad = {"type": "error", "error": {"message": "duplicate column name: x"}}
        body = _ok_body(1)
        return httpx.Response(200, json={"results": [bad] + body["results"]})

    out = _client(handler).execute_many([("ALTER TABLE t ADD COLUMN x", ()), ("SELECT 1", ())],
                                        tolerate=("duplicate column",))
    assert out[0] is None and out[1].rowcount == 1
    with pytest.raises(turso.TursoError):
        _client(handler).execute_many([("ALTER TABLE t ADD COLUMN x", ()), ("SELECT 1", ())])
