"""First-run setup: the path from a fresh install to a working node.

- A database error is its own state, not "no accounts yet": it used to put
  the site into first-run mode, offering "Create Account" -- as owner -- to
  any visitor whenever the database was briefly unreadable.
- The setup form validates the username like every other place an account
  is named, keeps what was typed on an error, and creates the owner only if
  no owner exists at the moment of the write.
- The Getting Started checklist tells the new owner what's left.
"""
import re
import sqlite3

import pytest

import app


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    app.limiter.reset()
    yield
    app.limiter.reset()


def _setup(client, username="alice", password="supersecret1", confirm=None):
    return client.post("/login", data={
        "username": username, "password": password,
        "confirm_password": password if confirm is None else confirm})


def _owners():
    return [r["username"] for r in app.get_db().execute(
        "SELECT username FROM users WHERE role='owner'")]


# ── Database errors fail closed ────────────────────────────────────────────

@pytest.fixture()
def broken_db(fresh_db, monkeypatch):
    def boom():
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(app, "get_db", boom)
    monkeypatch.setattr(app, "_auth_db_error_logged", None)


class TestDatabaseErrorFailsClosed:
    def test_auth_state_reports_the_error(self, broken_db):
        state, detail = app._auth_state()
        assert state == "db_error"
        assert detail == "The database file or its folder can't be opened."
        assert app.is_auth_configured() is False

    def test_login_page_explains_instead_of_offering_setup(self, client, broken_db):
        r = client.get("/login")
        assert r.status_code == 503
        body = r.get_data(as_text=True)
        assert "can't open its database" in body
        assert "be opened" in body
        # The raw exception text stays in the journal, not on a public page.
        assert "unable to open database file" not in body
        assert "OperationalError" not in body
        assert f"systemctl restart {app.SERVICE_NAME}" in body
        assert "Create Account" not in body
        assert 'name="password"' not in body

    def test_setup_post_does_not_create_anything(self, client, broken_db):
        r = _setup(client)
        assert r.status_code == 503
        assert "Create Account" not in r.get_data(as_text=True)

    def test_pages_redirect_to_the_explanation(self, client, broken_db):
        r = client.get("/")
        assert r.status_code in (302, 303)
        assert r.headers["Location"].endswith("/login")

    def test_api_answers_503(self, client, broken_db):
        r = client.get("/api/status/board")
        assert r.status_code == 503
        assert "database" in r.get_json()["error"]

    @pytest.mark.parametrize("exc,expect", [
        (sqlite3.OperationalError("database is locked (code 5)"), "locked"),
        (sqlite3.OperationalError("attempt to write a readonly database"), "allowed"),
        (sqlite3.DatabaseError("file is not a database"), "damaged"),
        (sqlite3.OperationalError("disk I/O error"), "failing"),
        (RuntimeError("/secret/path weird"), "Unexpected"),
    ])
    def test_error_kinds_never_echo_the_exception(self, exc, expect):
        kind = app._db_error_kind(exc)
        assert expect in kind and str(exc) not in kind

    def test_api_does_not_echo_the_exception(self, client, broken_db):
        body = client.get("/api/status/board").get_data(as_text=True)
        assert "unable to open database file" not in body

    def test_logged_once_per_distinct_error(self, broken_db, monkeypatch):
        lines = []
        monkeypatch.setattr(app, "log", lambda lvl, msg: lines.append((lvl, msg)))
        for _ in range(5):
            app._auth_state()
        assert len([l for l in lines if l[0] == "ERROR"]) == 1


# ── The setup form ─────────────────────────────────────────────────────────

class TestSetupForm:
    def test_form_shows_the_rules(self, client):
        body = client.get("/login").get_data(as_text=True)
        assert "Create the Owner account" in body
        assert "2 to 32 characters" in body
        assert "At least 8 characters" in body
        assert 'minlength="8"' in body
        assert "Getting Started" in body

    @pytest.mark.parametrize("bad", ["a", "has space", "x" * 33, "bob!", "é-user", ""])
    def test_rejects_bad_usernames(self, client, bad):
        r = _setup(client, username=bad)
        assert r.status_code == 200
        assert "2 to 32 characters" in r.get_data(as_text=True)
        assert _owners() == []

    def test_keeps_the_username_but_not_the_password(self, client):
        r = _setup(client, username="alice", password="supersecret1", confirm="nope12345")
        body = r.get_data(as_text=True)
        assert "Passwords do not match" in body
        assert 'value="alice"' in body
        assert "supersecret1" not in body

    def test_kept_username_is_escaped(self, client):
        r = _setup(client, username='"><script>x</script>')
        body = r.get_data(as_text=True)
        assert "<script>x</script>" not in body

    def test_name_taken_in_another_case(self, client, create_user):
        # An admin without any owner: possible on a hand-edited database.
        create_user("Alice", role="admin")
        r = _setup(client, username="alice")
        assert "already taken" in r.get_data(as_text=True)
        assert _owners() == []

    def test_second_owner_cannot_slip_in(self, client, monkeypatch):
        """Two people submit the setup form at once. Both requests saw "no
        owner" when they started; the one that writes second must not become
        another owner (or overwrite the first, as INSERT OR REPLACE could)."""
        real_validate = app._validate_new_password

        def owner_appears_meanwhile(pw):
            db = app.get_db()
            db.execute("INSERT INTO users (username, password_hash, role) "
                       "VALUES ('first', 'x', 'owner')")
            db.commit()
            return real_validate(pw)
        monkeypatch.setattr(app, "_validate_new_password", owner_appears_meanwhile)

        r = _setup(client, username="second")
        body = r.get_data(as_text=True)
        assert r.status_code == 200
        assert "a moment ago" in body
        assert _owners() == ["first"]
        assert client.get("/api/session").get_json()["logged_in"] is False

    def test_success_creates_owner_and_signs_in(self, client):
        r = _setup(client, username="n8gmz")
        assert r.status_code in (302, 303)
        assert _owners() == ["n8gmz"]
        s = client.get("/api/session").get_json()
        assert s["logged_in"] and s["role"] == "owner"
        # Setup is over: the form is now Sign In.
        client2 = app.app.test_client()
        assert "Create Account" not in client2.get("/login").get_data(as_text=True)


class TestSharedUsernameRule:
    def test_invite_and_manager_use_the_same_rule(self):
        src = open(app.__file__).read()
        assert src.count("USERNAME_RE.match(username)") >= 3
        assert "A-Za-z0-9_.-]{2,32}$', username" not in src


# ── Getting Started checklist ─────────────────────────────────────────────

@pytest.fixture()
def checklist_env(monkeypatch, tmp_path):
    conf = tmp_path / "rpt.conf"
    conf.write_text("[643930](node-main)\nrxchannel = SimpleUSB/643930\n[node-main](!)\n")
    monkeypatch.setattr(app, "RPT_CONF_PATH", str(conf))
    monkeypatch.setattr(app, "get_asterisk_status", lambda: {"active": True})
    monkeypatch.setattr(app, "_ami_connected", True)
    monkeypatch.setattr(app, "parse_manager_conf", lambda *a, **k: {"user": "henwen"})
    monkeypatch.setattr(app, "SECRET_KEY", "a-real-random-key")
    monkeypatch.setattr(app, "asl_web_ui_status", lambda: {"installed": False})
    monkeypatch.setattr(app, "sip_include_status", lambda: {"ready": False})
    monkeypatch.setattr(app, "_find_henwen_apache_vhosts", lambda: [])
    monkeypatch.setattr(app, "TX_SECRET_PATH", str(tmp_path / "no-such.secret"))
    return conf


def _items(client):
    r = client.get("/api/setup/checklist")
    assert r.status_code == 200
    d = r.get_json()
    return d, {i["id"]: i for i in d["items"]}


def _login(client, username):
    client.post("/login", data={"username": username, "password": "password12345"})


class TestChecklist:
    @pytest.mark.parametrize("role", ["admin", "user"])
    def test_owner_and_superuser_only(self, client, create_user, checklist_env, role):
        create_user("o", role="owner")
        create_user("x", role=role)
        _login(client, "x")
        assert client.get("/api/setup/checklist").status_code == 403
        assert client.post("/api/setup/checklist", json={"hidden": True}).status_code == 403

    def test_healthy_install(self, client, create_user, checklist_env):
        create_user("o", role="owner")
        _login(client, "o")
        d, items = _items(client)
        assert [i["id"] for i in d["items"]][:4] == ["account", "ami", "secret_key", "node"]
        assert d["required_done"] == d["required_total"] == 4
        assert "643930" in items["node"]["detail"]
        assert items["https"]["done"] is False and items["https"]["level"] == "optional"

    def test_ami_not_connected_gives_the_command(self, client, create_user,
                                                  checklist_env, monkeypatch):
        monkeypatch.setattr(app, "_ami_connected", False)
        create_user("o", role="owner")
        _login(client, "o")
        _, items = _items(client)
        assert items["ami"]["done"] is False
        cmds = [a["command"] for a in items["ami"]["actions"] if a["kind"] == "command"]
        assert cmds == [f"sudo bash {app.SCRIPTS_DIR}/ami-setup.sh"]

    def test_asterisk_down(self, client, create_user, checklist_env, monkeypatch):
        monkeypatch.setattr(app, "get_asterisk_status", lambda: {"active": False})
        create_user("o", role="owner")
        _login(client, "o")
        _, items = _items(client)
        assert "isn't running" in items["ami"]["detail"]

    def test_shared_admin_ami_user(self, client, create_user, checklist_env, monkeypatch):
        monkeypatch.setattr(app, "parse_manager_conf", lambda *a, **k: {"user": "admin"})
        create_user("o", role="owner")
        _login(client, "o")
        _, items = _items(client)
        assert items["ami"]["done"] is False and "'admin'" in items["ami"]["detail"]

    def test_default_secret_key(self, client, create_user, checklist_env, monkeypatch):
        monkeypatch.setattr(app, "SECRET_KEY", next(iter(app.DEFAULT_SECRET_KEYS)))
        create_user("o", role="owner")
        _login(client, "o")
        d, items = _items(client)
        assert items["secret_key"]["done"] is False
        assert d["required_done"] == d["required_total"] - 1

    def test_no_node_and_no_rpt_conf(self, client, create_user, checklist_env, monkeypatch):
        checklist_env.write_text("[general]\n")
        create_user("o", role="owner")
        _login(client, "o")
        _, items = _items(client)
        assert items["node"]["done"] is False and "asl-menu" in items["node"]["detail"]
        monkeypatch.setattr(app, "RPT_CONF_PATH", str(checklist_env) + ".missing")
        _, items = _items(client)
        assert "can't read" in items["node"]["detail"]

    def test_optional_steps_turn_done(self, client, create_user, checklist_env,
                                      monkeypatch, tmp_path):
        secret = tmp_path / "tx.secret"
        secret.write_text("s3cret\n")
        monkeypatch.setattr(app, "TX_SECRET_PATH", str(secret))
        monkeypatch.setattr(app, "sip_include_status", lambda: {"ready": True})
        vhost = tmp_path / "henwen-ssl.conf"
        vhost.write_text("<VirtualHost *:443>\n  SSLEngine on\n</VirtualHost>\n")
        monkeypatch.setattr(app, "_find_henwen_apache_vhosts", lambda: [str(vhost)])
        monkeypatch.setattr(app, "asl_web_ui_status", lambda: {"installed": True, "reachable": True})
        create_user("o", role="owner")
        app.get_db().execute("UPDATE users SET callsign='N0CALL' WHERE username='o'")
        app.get_db().commit()
        _login(client, "o")
        d, _ = _items(client)
        assert d["done"] == d["total"]

    def test_web_ui_installed_but_unreachable_offers_apply(self, client, create_user,
                                                           checklist_env, monkeypatch):
        monkeypatch.setattr(app, "asl_web_ui_status", lambda: {"installed": True, "reachable": False})
        create_user("o", role="owner")
        _login(client, "o")
        _, items = _items(client)
        cmds = [a["command"] for a in items["asl_web_ui"]["actions"] if a["kind"] == "command"]
        assert cmds and cmds[0].endswith("setup/asl-web-ui/apply.sh")

    def test_hide_and_show(self, client, create_user, checklist_env):
        create_user("o", role="owner")
        _login(client, "o")
        assert _items(client)[0]["hidden"] is False
        assert client.post("/api/setup/checklist", json={"hidden": True}).status_code == 200
        assert _items(client)[0]["hidden"] is True
        client.post("/api/setup/checklist", json={"hidden": False})
        assert _items(client)[0]["hidden"] is False

    def test_dashboard_renders_it_escaped(self):
        html = open("templates/henwen-manager.html").read()
        assert 'id="dash-setup-checklist"' in html
        fn = html[html.index("function renderSetupChecklist"):html.index("async function setSetupChecklistHidden")]
        # Every server string goes through esc() or jsArg(); nothing raw.
        for field in ("it.title", "it.detail", "a.label", "a.command", "a.url"):
            assert re.search(r"esc\(" + re.escape(field) + r"\)", fn), field
        assert "jsArg(a.page)" in fn
