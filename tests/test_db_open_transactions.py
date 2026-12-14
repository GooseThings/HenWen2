"""A transaction left open by a failed request or loop iteration is rolled back.

get_db() keeps one SQLite connection per thread for the life of the process.
sqlite3 opens a transaction on the first write and holds it until commit(), so
a unit of work that wrote and then raised used to leave it open: it held the
write lock against every other connection, and the next unrelated commit() on
that thread committed the half-finished write.
"""
import sqlite3

import pytest

import app


def _other_connection_can_write(timeout=0.5):
    other = sqlite3.connect(app.DB_PATH, timeout=timeout, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")   # takes the write lock, or times out
        other.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        other.close()


class TestDbEndUnit:
    def test_rolls_back_an_open_transaction_and_warns(self, fresh_db, monkeypatch):
        logs = []
        monkeypatch.setattr(app, "log", lambda lvl, msg, *a, **k: logs.append((lvl, msg)))
        db = app.get_db()
        db.execute("INSERT INTO settings (key, value) VALUES ('orphan', '1')")
        assert db.in_transaction
        assert not _other_connection_can_write()

        assert app._db_end_unit("test loop") is True
        assert not db.in_transaction
        assert _other_connection_can_write()
        assert db.execute("SELECT 1 FROM settings WHERE key='orphan'").fetchone() is None
        assert ("WARN", "[DB] test loop left a transaction open; rolled it back") in logs

    def test_later_commit_no_longer_commits_the_orphan(self, fresh_db):
        db = app.get_db()
        db.execute("INSERT INTO settings (key, value) VALUES ('orphan', '1')")
        app._db_end_unit("test loop")
        db.execute("INSERT INTO settings (key, value) VALUES ('wanted', '1')")
        db.commit()
        keys = {r[0] for r in db.execute("SELECT key FROM settings WHERE key IN ('orphan','wanted')")}
        assert keys == {"wanted"}

    def test_noop_without_transaction_or_connection(self, fresh_db, monkeypatch):
        logs = []
        monkeypatch.setattr(app, "log", lambda lvl, msg, *a, **k: logs.append((lvl, msg)))
        app.get_db()
        assert app._db_end_unit("idle") is False
        monkeypatch.setattr(app._db_local, "conn", None)
        assert app._db_end_unit("no connection") is False
        assert getattr(app._db_local, "conn", None) is None   # didn't open one
        assert logs == []


class TestRequestTeardown:
    def test_failed_request_does_not_leave_its_write_behind(self, client, monkeypatch):
        def write_then_fail():
            app.get_db().execute("INSERT INTO settings (key, value) VALUES ('half', '1')")
            raise RuntimeError("boom after the write")

        monkeypatch.setitem(app.app.view_functions, "api_nets_list", write_then_fail)
        monkeypatch.setitem(app.app.config, "PROPAGATE_EXCEPTIONS", False)
        assert client.get("/api/nets").status_code == 500

        db = app.get_db()
        assert not db.in_transaction
        assert db.execute("SELECT 1 FROM settings WHERE key='half'").fetchone() is None
        assert _other_connection_can_write()

    def test_successful_request_writes_are_kept(self, client, create_user):
        create_user("owner1", role="owner")
        client.post("/login", data={"username": "owner1", "password": "password12345"})
        r = client.post("/api/nets", json={"name": "Net", "node": "", "time": "19:00",
                                           "recurrence": "weekly", "weekday": 1})
        assert r.status_code in (200, 201)
        assert app.get_db().execute("SELECT COUNT(*) FROM net_schedules").fetchone()[0] == 1


def test_every_db_loop_starts_its_iteration_at_a_boundary():
    """Each background loop that can reach get_db() calls _db_end_unit() first
    thing in its loop body, so a new DB-touching loop without it fails here."""
    import ast
    import os
    import re
    src = open(os.path.join(os.path.dirname(app.__file__), "app.py")).read()
    tree = ast.parse(src)
    funcs = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            calls = {n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", None)
                     for n in ast.walk(node) if isinstance(n, ast.Call)}
            funcs.setdefault(node.name, []).append((node, calls))
    reach, changed = {"get_db"}, True
    while changed:
        changed = False
        for name, defs in funcs.items():
            if name not in reach and any(calls & reach for _, calls in defs):
                reach.add(name)
                changed = True
    targets = set(re.findall(r"threading\.Thread\(target=([A-Za-z_0-9]+)", src))
    missing = []
    for name in sorted(targets & reach):
        for node, _ in funcs.get(name, []):
            whiles = [n for n in ast.walk(node) if isinstance(n, ast.While)]
            outer = [w for w in whiles
                     if not any(w is not o and o.lineno < w.lineno <= o.end_lineno for o in whiles)]
            if not outer:
                continue    # one-shot thread: its connection goes away with it
            first = outer[0].body[0]
            ok = (isinstance(first, ast.Expr) and isinstance(first.value, ast.Call)
                  and getattr(first.value.func, "id", None) == "_db_end_unit")
            if not ok:
                missing.append(f"{name} (line {node.lineno})")
    assert not missing, "loops without _db_end_unit() at the top: " + ", ".join(missing)


@pytest.mark.parametrize("handler,inner,args", [
    ("_meshtastic_handle_message", "_meshtastic_on_message", ("psk", object())),
    ("_irc_relay_handle_message", "_irc_relay_on_message", ("nick", "text")),
])
def test_message_callbacks_end_their_own_unit(fresh_db, monkeypatch, handler, inner, args):
    """MQTT and IRC messages are handled on threads whose loops never come
    back to the top while connected, so each message must clean up after
    itself, even when it raises."""
    def leaves_a_transaction_open(*a):
        app.get_db().execute(
            "INSERT INTO settings (key, value) VALUES ('orphan', '1')")
        raise RuntimeError("boom")
    monkeypatch.setattr(app, inner, leaves_a_transaction_open)
    with pytest.raises(RuntimeError):
        getattr(app, handler)(*args)
    assert not fresh_db.in_transaction
    assert fresh_db.execute("SELECT 1 FROM settings WHERE key='orphan'").fetchone() is None


def test_callbacks_are_registered_through_the_wrappers():
    src = open(app.__file__).read()
    assert "_meshtastic_handle_message(_psk, msg)" in src
    assert "read_loop(on_message=_irc_relay_handle_message)" in src
