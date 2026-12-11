"""Login history (issue #38) and the parrot-mode warning (issue #34)."""
import pyotp
import pytest

import app


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    app.limiter.reset()
    app.get_parrot_nodes.cache_clear()
    yield
    app.get_parrot_nodes.cache_clear()


def _login(c, username, password="password12345", **kw):
    return c.post("/login", data={"username": username, "password": password}, **kw)


def _events():
    return [dict(r) for r in app.get_db().execute(
        "SELECT event, username, user_id, ip, user_agent, via FROM login_events ORDER BY id")]


class TestLoginEvents:
    def test_every_outcome_is_recorded(self, client, create_user):
        owner = create_user("owner1", role="owner")
        c = app.app.test_client()
        _login(c, "owner1", "wrong-password",
               headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/151.0"})
        _login(c, "nobody", "whatever")
        c.post("/api/login", json={"username": "owner1", "password": "password12345"})
        c.post("/logout")
        ev = _events()
        assert [e["event"] for e in ev] == ["failed", "failed", "login", "logout"]
        assert ev[0]["user_id"] == owner["id"] and ev[0]["via"] == "form"
        assert "Chrome/151" in ev[0]["user_agent"]
        assert ev[1]["user_id"] is None and ev[1]["username"] == "nobody"
        assert ev[2]["via"] == "api"
        assert ev[3]["user_id"] == owner["id"]
        assert all(e["ip"] for e in ev)

    def test_locked_attempts_are_recorded_as_locked(self, client, create_user):
        create_user("owner1", role="owner")
        c = app.app.test_client()
        for _ in range(app.LOGIN_LOCKOUT_THRESHOLD + 1):
            _login(c, "owner1", "wrong-password")
        assert _events()[-1]["event"] == "locked"

    def test_2fa_steps_are_recorded(self, client, create_user):
        create_user("bob", password="bobs-password1", role="owner")
        c = app.app.test_client()
        _login(c, "bob", "bobs-password1")
        secret = c.post("/api/mfa/setup").get_json()["secret"]
        c.post("/api/mfa/confirm", json={"code": pyotp.TOTP(secret).now()})
        f = app.app.test_client()
        _login(f, "bob", "bobs-password1")
        f.post("/login/2fa", data={"code": "000000"})
        f.post("/login/2fa", data={"code": pyotp.TOTP(secret).now()})
        g = app.app.test_client()
        g.post("/api/login", json={"username": "bob", "password": "bobs-password1"})
        g.post("/api/login/2fa", json={"code": "000000"})
        tail = [(e["event"], e["via"]) for e in _events()][-5:]
        assert tail == [("mfa_required", "form"), ("mfa_failed", "2fa-form"),
                        ("login", "2fa-form"), ("mfa_required", "api"),
                        ("mfa_failed", "2fa-api")]

    def test_pruned_by_row_cap(self, client, create_user, monkeypatch):
        monkeypatch.setattr(app, "LOGIN_LOG_MAX_ROWS", 3)
        create_user("owner1", role="owner")
        c = app.app.test_client()
        for i in range(6):
            _login(c, f"nobody{i}", "x")
        assert [e["username"] for e in _events()] == ["nobody3", "nobody4", "nobody5"]

    def test_pruned_by_age(self, client, create_user):
        create_user("owner1", role="owner")
        db = app.get_db()
        db.execute("INSERT INTO login_events (ts, event, username) VALUES (?, 'failed', 'old')",
                   (1.0,))
        db.commit()
        _login(app.app.test_client(), "nobody", "x")
        assert [e["username"] for e in _events()] == ["nobody"]

    def test_a_failed_write_does_not_block_login(self, client, create_user, monkeypatch):
        create_user("owner1", role="owner")
        def boom(*a, **k):
            raise RuntimeError("disk full")
        monkeypatch.setattr(app, "get_db", lambda real=app.get_db: _Wrapped(real(), boom))
        c = app.app.test_client()
        r = c.post("/api/login", json={"username": "owner1", "password": "password12345"})
        assert r.status_code == 200 and r.get_json()["ok"] is True


class _Wrapped:
    """A DB connection whose writes to login_events fail."""
    def __init__(self, db, fail):
        self._db, self._fail = db, fail

    def execute(self, sql, *a):
        if "login_events" in sql:
            self._fail()
        return self._db.execute(sql, *a)

    def __getattr__(self, name):
        return getattr(self._db, name)


class TestLoginLogRoute:
    def test_owner_only(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("su", role="superuser")
        c = app.app.test_client()
        _login(c, "su")
        assert c.get("/api/login-log").status_code == 403
        o = app.app.test_client()
        _login(o, "owner1")
        assert o.get("/api/login-log").status_code == 200

    def test_lists_newest_first_with_failure_filter(self, client, create_user):
        create_user("owner1", role="owner")
        x = app.app.test_client()
        _login(x, "ghost", "x")
        _login(x, "owner1", "nope")
        o = app.app.test_client()
        _login(o, "owner1")
        d = o.get("/api/login-log").get_json()
        assert [e["event"] for e in d["events"]][:3] == ["login", "failed", "failed"]
        assert d["failed_24h"] == 2
        ghost = [e for e in d["events"] if e["username"] == "ghost"][0]
        assert ghost["known"] is False
        f = o.get("/api/login-log?failures=1").get_json()["events"]
        assert {e["event"] for e in f} == {"failed"}
        assert "Cache-Control" in o.get("/api/login-log").headers


class TestParrot:
    STATS_ON = ["Selected system state............................: 0",
                "Parrot Mode......................................: ENABLED",
                "Scheduler........................................: ENABLED"]
    STATS_OFF = ["Parrot Mode......................................: DISABLED"]

    def test_parse(self):
        assert app._parse_parrot_mode(self.STATS_ON) is True
        assert app._parse_parrot_mode(self.STATS_OFF) is False
        assert app._parse_parrot_mode(["No such node"]) is None
        assert app._parse_parrot_mode([]) is None

    def _fake(self, monkeypatch, outs, connected=True):
        monkeypatch.setattr(app, "_ami_connected", connected)
        monkeypatch.setattr(app, "read_conf_file", lambda p: "x")
        monkeypatch.setattr(app, "get_node_numbers", lambda c: list(outs))
        cmds = []

        class _AMI:
            def command(self, cmd, log_level="INFO"):
                cmds.append(cmd)
                return outs[cmd.split()[-1]]
        monkeypatch.setattr(app, "ami_send_command", lambda fn: fn(_AMI()))
        return cmds

    def test_nodes_with_parrot_on(self, monkeypatch):
        cmds = self._fake(monkeypatch, {"643930": self.STATS_ON, "1999": self.STATS_OFF})
        assert app.get_parrot_nodes() == ["643930"]
        assert app.get_parrot_nodes() == ["643930"]      # cached
        assert cmds == ["rpt stats 643930", "rpt stats 1999"]

    def test_unknown_when_ami_down(self, monkeypatch):
        self._fake(monkeypatch, {"643930": self.STATS_ON}, connected=False)
        assert app.get_parrot_nodes() is None

    def test_board_and_manager_routes(self, client, create_user, monkeypatch):
        self._fake(monkeypatch, {"643930": self.STATS_ON})
        create_user("owner1", role="owner")
        create_user("adm", role="admin")
        assert client.get("/api/status/board").get_json()["parrot_nodes"] == ["643930"]
        a = app.app.test_client()
        _login(a, "adm")
        r = a.get("/api/parrot-status?refresh=1").get_json()
        assert r == {"nodes": ["643930"], "known": True}
        anon = app.app.test_client()
        assert anon.get("/api/parrot-status").status_code in (302, 401, 403)

    def test_cop_22_is_admin_safe(self):
        assert 22 in app._DTMF_COP_ADMIN_SAFE


class TestParrotSharedRefresh:
    def test_simultaneous_requests_share_one_read(self, monkeypatch):
        import threading, time as _t
        monkeypatch.setattr(app, "_ami_connected", True)
        monkeypatch.setattr(app, "read_conf_file", lambda p: "x")
        monkeypatch.setattr(app, "get_node_numbers", lambda c: ["643930", "1999"])
        cmds = []

        class _SlowAMI:
            def command(self, cmd, log_level="INFO"):
                cmds.append(cmd)
                _t.sleep(0.2)
                return TestParrot.STATS_ON
        monkeypatch.setattr(app, "ami_send_command", lambda fn: fn(_SlowAMI()))
        results = []
        threads = [threading.Thread(target=lambda: results.append(app.get_parrot_nodes()))
                   for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(cmds) == 2                     # one rpt stats per node, total
        assert results == [["643930", "1999"]] * 6


class TestAccessiblePage:
    def test_accessible_page_has_the_parrot_warning(self, client, create_user):
        create_user("owner1", role="owner")
        html = client.get("/accessible").get_data(as_text=True)
        assert 'id="parrot-banner"' in html
        assert "data.parrot_nodes" in html
