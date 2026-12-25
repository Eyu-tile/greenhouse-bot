"""The in-memory copy of a Turso database (turso.Replica). Reads come from memory; writes are saved in the
copy and sent on to Turso in the background (or, with DB_MEMORY_COPY=sync, go to Turso first). Either way
the copy must end up equal to Turso. "Turso" here is a SQLite file behind the same interface."""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

import db
import turso
from db import Store


class FakeTurso:
    """Turso's interface on a shared SQLite file (one per URL), counting the requests that reach it."""
    files: dict[str, str] = {}
    calls = 0
    transactions = 0
    fail_next_write = False   # the connection drops after the server ran the write
    down = False              # Turso can't be reached at all
    delay = 0.0               # seconds each request takes

    def __init__(self, url, token="", timeout=8):
        self.db = sqlite3.connect(self.files[url], check_same_thread=False, isolation_level=None)

    def _run(self, sql, params):
        cur = self.db.execute(sql, params)
        return turso._local_result(cur)

    def _arrive(self):
        if FakeTurso.down:
            raise turso.httpx.ConnectError("Turso is down")
        if FakeTurso.delay:
            time.sleep(FakeTurso.delay)

    def execute_many(self, statements, tolerate=()):
        self._arrive()
        FakeTurso.calls += 1
        out = []
        for sql, params in statements:
            try:
                out.append(self._run(sql, params))
            except sqlite3.Error as e:
                if tolerate and any(t in str(e) for t in tolerate):
                    out.append(None)
                    continue
                raise turso.TursoError(str(e))
        self._maybe_drop(statements)
        return out

    def execute(self, sql, params=()):
        return self.execute_many([(sql, params)])[0]

    def transaction(self, statements):
        self._arrive()
        FakeTurso.calls += 1
        FakeTurso.transactions += 1
        self.db.execute("BEGIN IMMEDIATE")
        try:
            out = [self._run(sql, params) for sql, params in statements]
        except sqlite3.Error as e:
            self.db.execute("ROLLBACK")
            raise turso.TursoError(str(e))
        self.db.execute("COMMIT")
        self._maybe_drop(statements)
        return out

    def _maybe_drop(self, statements):
        if FakeTurso.fail_next_write and not turso._read_only(statements):
            FakeTurso.fail_next_write = False
            raise turso.httpx.ReadError("connection dropped")


class Remote(sqlite3.Connection):
    mode = ""


@pytest.fixture(params=["behind", "sync"])
def remote(request, tmp_path, monkeypatch):
    FakeTurso.files["http://fake"] = str(tmp_path / "turso.db")
    FakeTurso.calls = FakeTurso.transactions = 0
    FakeTurso.fail_next_write = FakeTurso.down = False
    FakeTurso.delay = 0.0
    monkeypatch.setattr(turso, "Turso", FakeTurso)
    monkeypatch.setenv("DB_MEMORY_COPY", "1" if request.param == "behind" else "sync")
    conn = Remote(str(tmp_path / "turso.db"), isolation_level=None)
    conn.mode = request.param
    yield conn
    FakeTurso.down, FakeTurso.delay = False, 0.0


@pytest.fixture
def behind(remote):
    if remote.mode != "behind":
        pytest.skip("only when writes are sent to Turso in the background")
    return remote


def open_store() -> Store:
    store = Store("unused.db", "http://fake")
    ready(store)
    return store


def ready(store: Store, timeout: float = 5) -> None:
    """Wait until the copy is loaded and everything written is on Turso."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if store.conn.flush(0.1) and store.conn.local is not None and not store.conn._stale:
            return
        time.sleep(0.02)
    raise AssertionError("the copy never caught up with Turso")


def dump(conn) -> dict:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                         f"AND name != '{turso.SYNC_TABLE}' ORDER BY name")
              if r[0] not in turso.NOT_COPIED]
    return {t: sorted(map(repr, conn.execute(f"SELECT {'' if t == 'sqlite_sequence' else 'rowid, '}* FROM {t}").fetchall()))
            for t in tables}


def busy_day(store: Store) -> None:
    """A bit of everything the bot writes, including the atomic and RETURNING statements."""
    for uid in (1, 2, 3):
        s = store.get_session(uid, uid, f"U{uid}")
        s.cart, s.fulfillment, s.address, s.phone = {"burger": 2}, "delivery", "Bole", "+251911000000"
        store.save_session(s)
        o = store.create_order(s, "GH", 1000 * uid, 100, "cash", False, order_key=f"k{uid}")
        assert store.create_order(s, "GH", 1000 * uid, 100, "cash", False, order_key=f"k{uid}").id == o.id
        store.update_order_if(o.id, (db.NEW,), status=db.ACCEPTED, accepted_at=1.0)
        store.update_order_if(o.id, (db.ACCEPTED,), rider_id=7, rider_name="R7")
        assert store.update_order_if(o.id, (db.ACCEPTED,), rider_id=8, rider_name="R8") is None
        store.bump_code_fail(o.id)
        store.update_order(o.id, status=db.DELIVERED)
    assert store.settle_cash(7, 1)["orders"] == 3
    store.set_setting("shop_open", "0")
    store.delete_setting("shop_open")
    code = store.create_invite("rider", 1)
    assert store.use_invite(code, 50) == "rider" and store.use_invite(code, 51) is None
    store.add_staff(50, "rider", "New", "")
    store.update_staff(50, on_duty=1, phone="+2519")
    store.save_application(77, name="Rider", step="phone")
    store.create_payment("tx1", 1, 5000, {"promo": "SAVE"})
    assert store.claim_payment("tx1")


def test_copy_matches_turso_after_a_busy_day(remote):
    store = open_store()
    assert isinstance(store.conn, turso.Replica)
    busy_day(store)
    ready(store)
    assert dump(store.conn.local) == dump(remote)
    assert store.conn.reloads == 1   # the first load only


def test_reads_never_reach_turso(remote):
    store = open_store()
    busy_day(store)
    ready(store)
    before = FakeTurso.calls
    for _ in range(50):
        store.get_session(1, 1)
        store.latest_order(1)
        store.get_setting("x")
        store.rider_cash_totals()
    assert FakeTurso.calls == before


def test_new_orders_get_the_same_numbers_after_a_reload(remote):
    store = open_store()
    busy_day(store)
    ready(store)
    remote.execute("DELETE FROM orders WHERE id = (SELECT MAX(id) FROM orders)")   # AUTOINCREMENT must not reuse it
    store.conn._drop()                                                                 # forces a fresh copy
    s = store.get_session(1, 1)
    o = store.create_order(s, "GH", 500, 0, "cash", False)
    ready(store)
    o2 = store.create_order(s, "GH", 500, 0, "cash", False)
    ready(store)
    assert (o.code, o2.code) == ("#GH-204", "#GH-205") and dump(store.conn.local) == dump(remote)


def test_unknown_write_outcome_reloads_the_copy(remote):
    if remote.mode != "sync":
        pytest.skip("waiting for Turso only")
    store = open_store()
    busy_day(store)
    FakeTurso.fail_next_write = True
    with pytest.raises(turso.httpx.ReadError):
        store.set_setting("shop_open", "0")      # saved on Turso, but the answer was lost
    assert store.get_setting("shop_open") == "0"  # Turso is asked until the copy is loaded again
    ready(store)
    assert dump(store.conn.local) == dump(remote)


def test_refused_transaction_leaves_both_unchanged(remote):
    store = open_store()
    busy_day(store)
    with pytest.raises(turso.TursoError):
        store.conn.transaction([("INSERT INTO settings (key, value) VALUES ('a', '1')", ()),
                                ("INSERT INTO nope VALUES (1)", ())])
    ready(store)
    assert store.get_setting("a") == "" and dump(store.conn.local) == dump(remote)


def test_hand_edits_arrive_with_the_background_refresh(remote):
    store = open_store()
    busy_day(store)
    ready(store)
    remote.execute("INSERT INTO settings (key, value) VALUES ('edited', 'by hand')")
    assert store.get_setting("edited") == ""
    assert store.refresh_copy()
    assert store.get_setting("edited") == "by hand"


def test_refresh_never_drops_a_write_made_meanwhile(remote, monkeypatch):
    store = open_store()
    busy_day(store)
    ready(store)
    real_load = turso.Replica._load
    started, go = threading.Event(), threading.Event()

    def slow_load(r):
        fresh = real_load(r)
        started.set()
        go.wait(5)
        return fresh
    monkeypatch.setattr(turso.Replica, "_load", staticmethod(slow_load))
    t = threading.Thread(target=lambda: setattr(t, "swapped", store.refresh_copy()))
    t.start()
    started.wait(5)
    store.set_setting("during", "yes")   # a write while the fresh copy was being made
    go.set()
    t.join()
    assert t.swapped is False and store.get_setting("during") == "yes"
    ready(store)
    assert dump(store.conn.local) == dump(remote)


def test_switch_off_with_env(remote, monkeypatch):
    monkeypatch.setenv("DB_MEMORY_COPY", "0")
    assert isinstance(Store("unused.db", "http://fake").conn, FakeTurso)


# ---- writes sent to Turso in the background -----------------------------------------------------

def test_writes_do_not_wait_for_a_slow_turso(behind):
    store = open_store()
    FakeTurso.delay = 0.2
    start = time.monotonic()
    for i in range(30):
        store.set_setting(f"k{i}", str(i))
    assert time.monotonic() - start < 0.2           # answered from the copy
    assert store.get_setting("k29") == "29"
    FakeTurso.delay = 0.0
    ready(store)
    assert dump(store.conn.local) == dump(behind)
    assert FakeTurso.transactions < 30              # sent many at a time


def test_turso_down_for_a_while_loses_nothing(behind):
    store = open_store()
    FakeTurso.down = True
    busy_day(store)                                 # a whole evening while Turso is away
    waiting, _ = store.backlog()
    assert waiting > 10 and store.get_order(store.latest_order(1).id).status == db.DELIVERED
    FakeTurso.down = False
    ready(store, timeout=15)
    assert store.backlog() == (0, 0.0) and dump(store.conn.local) == dump(behind)


def test_a_lost_answer_is_not_saved_twice(behind):
    store = open_store()
    s = store.get_session(1, 1, "A")
    FakeTurso.fail_next_write = True                # saved on Turso, but the answer never comes back
    o = store.create_order(s, "GH", 500, 0, "cash", False)
    ready(store, timeout=10)
    assert behind.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    assert dump(store.conn.local) == dump(behind) and o.code == "#GH-201"


def test_a_change_turso_refuses_is_reported_and_the_rest_saved(behind):
    store = open_store()
    behind.execute("INSERT INTO staff (user_id, role, name, username, phone) VALUES (50, 'rider', 'X', '', '')")
    store.set_setting("before", "1")
    store.conn.execute("INSERT INTO staff (user_id, role, name, username, phone) VALUES (50, 'rider', 'Y', '', '')")
    store.set_setting("after", "1")                 # Turso already has staff 50: only that insert fails
    ready(store, timeout=10)
    assert store.conn.lost == 1
    assert store.get_setting("before") == store.get_setting("after") == "1"
    assert dump(store.conn.local) == dump(behind)   # the copy took Turso's version


def test_a_deploy_hands_the_copy_over_without_missing_a_write(behind, monkeypatch):
    monkeypatch.setattr(turso, "LEASE_SECONDS", 60)
    monkeypatch.setattr(turso, "BEAT_SECONDS", 0.2)
    old = open_store()
    busy_day(old)
    new = Store("unused.db", "http://fake")         # starts while the old one still runs (waits for the hand-over)
    # both keep a copy for reads and save every change on Turso first: nobody waits for Turso
    assert new.conn.local is not None and new.conn.shared and old.conn.shared
    assert not new.conn.primary and old.conn.primary   # the timed jobs stay on the old one meanwhile
    s = old.get_session(9, 9, "Late")
    late = old.create_order(s, "GH", 700, 0, "cash", False)   # the old instance still taking orders
    new.set_setting("from_new", "1")
    assert old.close()                              # shutting down: saves the rest, lets go of the lease
    ready(new)
    assert new.get_order(late.id).code == late.code and new.get_setting("from_new") == "1"
    assert dump(new.conn.local) == dump(behind)
    assert behind.execute(f"SELECT owner FROM {turso.SYNC_TABLE}").fetchone()[0] == new.conn.me


def test_close_saves_everything_still_waiting(behind):
    store = open_store()
    FakeTurso.delay = 0.05
    for i in range(20):
        store.set_setting(f"k{i}", str(i))
    assert store.close()
    assert behind.execute("SELECT COUNT(*) FROM settings WHERE key LIKE 'k%'").fetchone()[0] == 20


def test_receipts_stay_on_turso_and_out_of_the_copy(remote):
    store = open_store()
    big = b"\xff\xd8\xff" + bytes(range(256)) * 1200   # ~300 KB, like a phone screenshot
    store.save_receipt(7, "photo", big)
    ready(store)
    # read straight from Turso, the bytes intact; the in-memory copy has no such table
    assert store.get_receipt(7) == ("photo", big)
    assert remote.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
    assert not store.conn.local.execute("SELECT name FROM sqlite_master WHERE name = 'receipts'").fetchall()
    # a second upload for the same order replaces it; old ones are cleared on the way
    remote.execute("INSERT INTO receipts (order_id, kind, data, created_at) VALUES (8, 'photo', x'00', ?)",
                   (time.time() - (db.RECEIPT_KEEP_DAYS + 1) * 86400,))
    store.save_receipt(7, "pdf", b"%PDF-1.4")
    assert store.get_receipt(7) == ("pdf", b"%PDF-1.4") and store.get_receipt(8) is None
    # a reload of the copy works with receipts on Turso, and the copy still equals Turso
    assert store.refresh_copy()
    assert dump(store.conn.local) == dump(remote)
    store.close()


def test_turso_blobs_decode_with_or_without_padding():
    import base64
    for data in (b"", b"a", b"ab", b"abc", b"abcd", bytes(range(256)) * 3):
        enc = base64.b64encode(data).decode()
        assert turso._value({"type": "blob", "base64": enc.rstrip("=")}) == data   # how Turso sends them
        assert turso._value({"type": "blob", "base64": enc}) == data
        assert turso._value(turso._arg(data)) == data


def test_a_deploy_never_gives_two_orders_one_number(behind, monkeypatch):
    """The old instance hands its copy over as soon as the new one starts, so only one numbers new orders."""
    monkeypatch.setattr(turso, "LEASE_SECONDS", 60)
    monkeypatch.setattr(turso, "BEAT_SECONDS", 0.2)
    old = open_store()
    new = Store("unused.db", "http://fake")          # starts while the old one still runs
    s = new.get_session(1, 1, "Alem")
    on_new = new.create_order(s, "GH", 1000, 0, "cash", False, order_key="ka")   # waits for the hand-over
    s = old.get_session(2, 2, "Biruk")
    on_old = old.create_order(s, "GH", 9000, 0, "cash", False, order_key="kb")
    assert old.close()
    ready(new)
    assert on_new.id != on_old.id and on_new.code != on_old.code
    rows = {r[0]: r[1] for r in behind.execute("SELECT id, customer_name FROM orders")}
    assert rows[on_new.id] == "Alem" and rows[on_old.id] == "Biruk"


def test_lease_steps_survive_a_dropped_idle_connection():
    calls = []

    def flaky(*a):
        calls.append(a)
        if len(calls) == 1:
            raise turso.httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return "ok"
    assert turso._again(flaky, "UPDATE") == "ok" and len(calls) == 2


def _until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_during_a_deploy_nobody_waits_and_both_see_every_order(behind, monkeypatch):
    """Two instances at once: each answers from its own copy, saves on Turso first, and picks up the other's
    orders within a moment. Turso numbers every order, and both copies find it by that number."""
    monkeypatch.setattr(turso, "LEASE_SECONDS", 60)
    monkeypatch.setattr(turso, "BEAT_SECONDS", 0.2)
    old = open_store()
    busy_day(old)
    new = Store("unused.db", "http://fake")
    FakeTurso.delay = 0.02                       # every Turso request takes a while from here on
    made = []
    for n in range(6):                           # orders arrive on both, in turns
        store = (old, new)[n % 2]
        s = store.get_session(100 + n, 100 + n, f"C{n}")
        t0 = time.monotonic()
        o = store.create_order(s, "GH", 1000 + n, 0, "cash", False, order_key=f"d{n}")
        assert time.monotonic() - t0 < 1         # never held for the hand-over
        assert store.get_order(o.id).customer_name == f"C{n}"   # found here by Turso's number at once
        made.append(o)
    assert len({o.id for o in made}) == 6 and len({o.code for o in made}) == 6
    def everywhere(o):
        return all((st.get_order(o.id) and st.get_order(o.id).code) == o.code for st in (old, new))
    for o in made:                               # and the other instance sees it too, soon
        assert _until(lambda: everywhere(o))
    # reads come from each copy: they never wait for Turso, even while it's slow
    class NoTurso:
        def __getattr__(self, name):
            raise AssertionError("a read went to Turso")
    for st in (old, new):
        remote, st.conn.remote = st.conn.remote, NoTurso()
        try:
            for o in made:
                assert st.get_order(o.id).code == o.code
        finally:
            st.conn.remote = remote
    FakeTurso.delay = 0.0
    # the old one stops: the new one takes over and goes back to answering writes from its copy
    assert old.close()
    assert _until(lambda: new.conn._owner and not new.conn.shared, 8)
    assert new.conn.primary
    ready(new)
    assert dump(new.conn.local) == dump(behind)
    new.close()


def test_the_old_instance_carries_on_alone_if_the_new_one_goes_away(behind, monkeypatch):
    monkeypatch.setattr(turso, "LEASE_SECONDS", 60)
    monkeypatch.setattr(turso, "BEAT_SECONDS", 0.2)
    monkeypatch.setattr(turso, "OTHERS_SECONDS", 1)
    old = open_store()
    new = Store("unused.db", "http://fake")
    assert old.conn.shared and new.conn.shared
    new.close()                                  # the new one fails and stops (it never held the lease)
    assert _until(lambda: not old.conn.shared, 8)
    s = old.get_session(1, 1, "A")
    o = old.create_order(s, "GH", 500, 0, "cash", False)
    ready(old)
    assert behind.execute("SELECT customer_name FROM orders WHERE id = ?", (o.id,)).fetchone()[0] == "A"
    assert dump(old.conn.local) == dump(behind)
    old.close()
