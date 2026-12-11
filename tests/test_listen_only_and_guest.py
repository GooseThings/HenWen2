"""Enforced listen-only calls and guest listening (issue #60).

A listen-only account's context runs Rpt(<node>,Pm,...) instead of P: app_rpt
ignores every DTMF digit from a phone_monitor link, so *99 cannot key it. A
visitor who is not logged in gets a shared guest credential, always Pm and
capped with GROUP_COUNT, but only after the owner turns guest listening on.
Asterisk is stubbed; the generated files go to a temp dir.
"""
import pytest

import app

_REAL_LOADED = app._sip_loaded_rpt_mode   # the autouse fixture stubs it


def _login(client, username, password="password12345"):
    r = client.post("/login", data={"username": username, "password": password})
    assert r.status_code == 302, f"login as {username} failed: {r.status_code}"
    return r


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    app.limiter.reset()


@pytest.fixture(autouse=True)
def _world(tmp_path, monkeypatch):
    conf = tmp_path / "henwen-sip-users.conf"
    conf.write_text("; generated\n")
    monkeypatch.setattr(app, "SIP_USERS_CONF", str(conf))
    monkeypatch.setattr(app, "SIP_USERS_DIALPLAN", str(tmp_path / "henwen-sip-users-dialplan.conf"))
    rpt = tmp_path / "rpt.conf"
    rpt.write_text("[643930]\nrxchannel = SimpleUSB/usb\ntotime = 120000\n")
    monkeypatch.setattr(app, "RPT_CONF_PATH", str(rpt))
    calls = {"reload": 0, "hangup": []}
    monkeypatch.setattr(app, "_sip_reload_asterisk",
                        lambda: (calls.__setitem__("reload", calls["reload"] + 1) or (True, "ok")))
    monkeypatch.setattr(app, "_sip_hangup_endpoint_channels",
                        lambda ep: calls["hangup"].append(ep) or 0)
    monkeypatch.setattr(app, "_sip_hangup_endpoint_channels_detail",
                        lambda ep: calls["hangup"].append(ep) or {"found": 0, "hung": 0, "error": None})
    app._sip_heal_last[0] = 0.0
    monkeypatch.setattr(app, "sip_include_status", lambda *a, **k: {"ready": True})
    monkeypatch.setattr(app, "lookup_node", lambda n: {"callsign": "WE8CHZ"})
    # What Asterisk has loaded: Pm by default; tests for the stale case override.
    monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: "Pm")
    app._anon_listen_link_cached.cache_clear()
    app._sip_listen_only_callsigns.cache_clear()
    with app._sip_kicked_lock:
        app._sip_kicked.clear()
    yield calls
    app._anon_listen_link_cached.cache_clear()
    app._sip_listen_only_callsigns.cache_clear()
    with app._sip_kicked_lock:
        app._sip_kicked.clear()


def _user(db, username, password, callsign=None, listen_only=0, role="user"):
    from werkzeug.security import generate_password_hash
    db.execute(
        "INSERT INTO users (username, password_hash, role, listen_only, callsign, sip_secret) "
        "VALUES (?,?,?,?,?,?)",
        (username, generate_password_hash(password), role, listen_only, callsign,
         "AbCdEf0123456789-_xyzQRS" if callsign else None))
    db.commit()
    return db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]


LISTENER = {"enabled": True, "max": 5, "link_name": "WE8CHZ-LISTENER",
            "secret": "GuestSecret0123456789_-"}


class TestRenderers:
    def test_transmitting_account_is_P(self):
        out = app.render_user_dialplan("N8GMZ", "643930")
        assert "Rpt(643930,P,N8GMZ)" in out

    def test_listen_only_account_is_Pm(self):
        out = app.render_user_dialplan("N8GMZ", "643930", listen_only=True)
        assert "Rpt(643930,Pm,N8GMZ)" in out
        assert ",P," not in out

    def test_files_mix_modes_per_account(self):
        out = app.render_user_dialplans([("N8GMZ", "643930", False), ("K8DIY", "643930", True)])
        assert "Rpt(643930,P,N8GMZ)" in out and "Rpt(643930,Pm,K8DIY)" in out

    def test_two_tuples_still_mean_transmit(self):
        out = app.render_user_dialplans([("N8GMZ", "643930")])
        assert "Rpt(643930,P,N8GMZ)" in out

    def test_guest_context_is_Pm_and_capped(self):
        out = app.render_user_dialplans([], LISTENER, "643930")
        assert "[henwen-listener]" in out
        assert "Rpt(643930,Pm,WE8CHZ-LISTENER)" in out
        assert "${GROUP_COUNT(listener@henwen)} > 5" in out
        assert "Hangup(17)" in out

    def test_guest_endpoint_rendered_with_secret(self):
        out = app.render_pjsip_users([], LISTENER)
        assert "[henwen-listener]" in out and "context=henwen-listener" in out
        assert "password=GuestSecret0123456789_-" in out
        assert "username=henwen-listener" in out

    def test_guest_bad_secret_refused(self):
        with pytest.raises(ValueError):
            app.render_pjsip_users([], dict(LISTENER, secret="x;y\nz"))

    @pytest.mark.parametrize("bad", ["", "WE8CHZ", "8ABC-LISTENER", "WE8CHZ-LISTENER\n[x]"])
    def test_guest_bad_link_name_refused(self, bad):
        with pytest.raises(ValueError):
            app.render_user_dialplans([], dict(LISTENER, link_name=bad), "643930")

    @pytest.mark.parametrize("cs,expect", [
        ("WE8CHZ", "WE8CHZ-LISTENER"), ("we8chz", "WE8CHZ-LISTENER"),
        ("", "HENWEN-LISTENER"), ("12345", "HENWEN-LISTENER"), ("N8G/MZ", "N8GMZ-LISTENER")])
    def test_link_name(self, cs, expect):
        assert app.anon_listen_link_name(cs) == expect


class TestIdentityRows:
    def test_listen_only_effective_only_for_user_role(self, fresh_db):
        _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        _user(fresh_db, "adm", "admins-password-1", callsign="N8GMZ", listen_only=1, role="admin")
        rows = {r[0]: r[2] for r in app._sip_identity_rows(fresh_db)}
        assert rows == {"K8DIY": True, "N8GMZ": False}


class TestSessionRoute:
    def test_listen_only_gets_a_listen_only_call(self, client, create_user, fresh_db):
        create_user("owner1", role="owner")
        _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        _login(client, "lo", "listeners-password1")
        b = client.get("/api/audio/session").get_json()
        assert b["sip"]["username"] == "henwen-u-k8diy"
        assert b["can_tx"] is False and b["listen_only"] is True

    def test_listen_only_still_listens_during_lockout(self, client, create_user, fresh_db, monkeypatch):
        monkeypatch.setattr(app, "is_any_node_locked", lambda: True)
        create_user("owner1", role="owner")
        _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        _login(client, "lo", "listeners-password1")
        b = client.get("/api/audio/session").get_json()
        assert b["sip"] is not None and b["can_tx"] is False

    def test_transmitter_still_withheld_during_lockout(self, client, create_user, fresh_db, monkeypatch):
        monkeypatch.setattr(app, "is_any_node_locked", lambda: True)
        create_user("owner1", role="owner")
        _user(fresh_db, "bob", "bobs-password-1", callsign="N8GMZ")
        _login(client, "bob", "bobs-password-1")
        b = client.get("/api/audio/session").get_json()
        assert b["sip"] is None and b["reason"] == "locked"

    def test_anonymous_gets_401_while_guest_listening_is_off(self, client, create_user):
        create_user("owner1", role="owner")
        assert client.get("/api/audio/session").status_code == 401

    def _enable(self, fresh_db, **over):
        a = dict(LISTENER, **over)
        for k, v in (("anon_listen_enabled", "1" if a["enabled"] else "0"),
                     ("anon_listen_max", str(a["max"])), ("anon_listen_link", a["link_name"]),
                     ("anon_listen_secret", a["secret"])):
            fresh_db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)", (k, v))
        fresh_db.commit()
        open(app.SIP_USERS_CONF, "w").write("; generated\n")
        app._anon_listen_link_cached.cache_clear()

    def test_anonymous_gets_guest_credential_when_enabled(self, client, create_user, fresh_db):
        create_user("owner1", role="owner")
        self._enable(fresh_db)
        r = client.get("/api/audio/session")
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        b = r.get_json()
        assert b["identity"] == "anonymous" and b["can_tx"] is False
        assert b["sip"]["username"] == "henwen-listener"
        assert b["sip"]["password"] == LISTENER["secret"]
        assert b["sip"]["link_name"] == "WE8CHZ-LISTENER"
        assert b["sip"]["dial"] == "643930"

    def test_anonymous_401_when_includes_unwired(self, client, create_user, fresh_db, monkeypatch):
        create_user("owner1", role="owner")
        self._enable(fresh_db)
        monkeypatch.setattr(app, "sip_include_status", lambda *a, **k: {"ready": False})
        assert client.get("/api/audio/session").status_code == 401

    @pytest.mark.parametrize("loaded", ["P", None])
    def test_listen_only_withheld_until_Pm_is_loaded(self, client, create_user, fresh_db,
                                                     monkeypatch, loaded):
        """A failed reload leaves Asterisk on the old P context: no
        credential then, fail closed to the stream."""
        monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: loaded)
        create_user("owner1", role="owner")
        _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        _login(client, "lo", "listeners-password1")
        b = client.get("/api/audio/session").get_json()
        assert b["sip"] is None and b["reason"] == "listen_only"
        assert "AbCdEf" not in client.get("/api/audio/session").get_data(as_text=True)

    def test_demoted_session_still_checked(self, client, create_user, fresh_db, monkeypatch, _world):
        """The cookie still says superuser after a demotion; the stored role
        decides, so the stale-P check runs and the credential is withheld."""
        create_user("owner1", role="owner")
        uid = _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1,
                    role="superuser")
        _login(client, "lo", "listeners-password1")
        fresh_db.execute("UPDATE users SET role='user' WHERE id=?", (uid,))
        fresh_db.commit()
        monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: "P")
        b = client.get("/api/audio/session").get_json()
        assert b["sip"] is None and b["reason"] == "listen_only"

    def test_stale_context_heals_at_most_once_a_minute(self, client, create_user, fresh_db,
                                                        monkeypatch):
        monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: "P")
        forced = []
        monkeypatch.setattr(app, "sip_provision_accounts",
                            lambda reason="", force_reload=False, db=None: forced.append(force_reload) or {})
        create_user("owner1", role="owner")
        _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        _login(client, "lo", "listeners-password1")
        client.get("/api/audio/session")
        client.get("/api/audio/session")
        assert forced == [True]

    @pytest.mark.parametrize("loaded", ["P", None])
    def test_anonymous_401_until_guest_context_loaded(self, client, create_user, fresh_db,
                                                      monkeypatch, loaded):
        create_user("owner1", role="owner")
        self._enable(fresh_db)
        monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: loaded)
        assert client.get("/api/audio/session").status_code == 401

    def test_anonymous_held_after_kick(self, client, create_user, fresh_db):
        create_user("owner1", role="owner")
        self._enable(fresh_db)
        app._sip_kick_hold(app.ANON_KICK_KEY, "owner1")
        b = client.get("/api/audio/session").get_json()
        assert b["kicked"] is True and b["sip"] is None

    def test_anonymous_is_rate_limited(self, client, create_user, fresh_db, monkeypatch):
        create_user("owner1", role="owner")
        self._enable(fresh_db)
        monkeypatch.setattr(app.limiter, "enabled", True)
        codes = [client.get("/api/audio/session").status_code for _ in range(32)]
        assert 429 in codes


class TestUpdateFlipsMode:
    @pytest.fixture()
    def owner(self, client, create_user):
        create_user("owner1", role="owner")
        _login(client, "owner1")
        return client

    def test_turning_listen_only_off_rerenders_and_ends_the_call(self, owner, fresh_db, _world):
        uid = _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        app.sip_provision_accounts("seed")
        assert "Rpt(643930,Pm,K8DIY)" in open(app.SIP_USERS_DIALPLAN).read()
        _world["hangup"].clear()
        assert owner.put(f"/api/users/{uid}", json={"role": "user", "listen_only": False}).status_code == 200
        assert "Rpt(643930,P,K8DIY)" in open(app.SIP_USERS_DIALPLAN).read()
        assert _world["hangup"] == ["henwen-u-k8diy"]

    def test_turning_listen_only_on_renders_Pm(self, owner, fresh_db, _world):
        uid = _user(fresh_db, "bob", "bobs-password-1", callsign="N8GMZ")
        assert owner.put(f"/api/users/{uid}", json={"role": "user", "listen_only": True}).status_code == 200
        assert "Rpt(643930,Pm,N8GMZ)" in open(app.SIP_USERS_DIALPLAN).read()
        assert "henwen-u-n8gmz" in _world["hangup"]

    def test_demotion_with_stored_flag_rotates_secret(self, owner, fresh_db, _world):
        uid = _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1,
                    role="admin")
        old = fresh_db.execute("SELECT sip_secret FROM users WHERE id=?", (uid,)).fetchone()[0]
        assert owner.put(f"/api/users/{uid}", json={"role": "user"}).status_code == 200
        row = fresh_db.execute("SELECT sip_secret FROM users WHERE id=?", (uid,)).fetchone()
        assert row[0] != old
        assert "Rpt(643930,Pm,K8DIY)" in open(app.SIP_USERS_DIALPLAN).read()
        assert _world["hangup"] == ["henwen-u-k8diy"]

    def test_promotion_restores_P(self, owner, fresh_db, _world):
        uid = _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        assert owner.put(f"/api/users/{uid}", json={"role": "admin"}).status_code == 200
        assert "Rpt(643930,P,K8DIY)" in open(app.SIP_USERS_DIALPLAN).read()
        assert _world["hangup"] == ["henwen-u-k8diy"]


class TestOwnerRoute:
    def test_owner_only(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("adm", password="admins-password-1", role="admin")
        _login(client, "adm", "admins-password-1")
        assert client.get("/api/anon-listen").status_code == 403
        assert client.post("/api/anon-listen", json={"enabled": True}).status_code == 403

    def test_enable_renders_guest_and_hides_secret(self, client, create_user, fresh_db):
        create_user("owner1", role="owner")
        _login(client, "owner1")
        r = client.post("/api/anon-listen", json={"enabled": True, "max": 3})
        assert r.status_code == 200, r.get_json()
        b = r.get_json()
        assert b["enabled"] is True and b["max"] == 3 and b["link_name"] == "WE8CHZ-LISTENER"
        assert "secret" not in b and "secret" not in client.get("/api/anon-listen").get_json()
        dp = open(app.SIP_USERS_DIALPLAN).read()
        assert "Rpt(643930,Pm,WE8CHZ-LISTENER)" in dp and "> 3]" in dp
        assert "[henwen-listener]" in open(app.SIP_USERS_CONF).read()

    def test_disable_removes_endpoint_rotates_secret_and_hangs_up(self, client, create_user, fresh_db,
                                                                  _world, monkeypatch):
        create_user("owner1", role="owner")
        _login(client, "owner1")
        client.post("/api/anon-listen", json={"enabled": True})
        first = app.anon_listen_settings()["secret"]
        monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: None)   # context gone
        r = client.post("/api/anon-listen", json={"enabled": False})
        assert r.status_code == 200 and "warning" not in r.get_json()
        assert "henwen-listener" not in open(app.SIP_USERS_CONF).read()
        assert app.anon_listen_settings()["secret"] == ""
        assert _world["hangup"] == ["henwen-listener"]
        client.post("/api/anon-listen", json={"enabled": True})
        assert app.anon_listen_settings()["secret"] not in ("", first)

    def test_repeated_off_retries_reload_and_hangup(self, client, create_user, fresh_db,
                                                     _world, monkeypatch):
        """A failed shutdown must be retryable: every Off save forces the
        reload and the hangup, and says so while the context is still loaded."""
        create_user("owner1", role="owner")
        _login(client, "owner1")
        client.post("/api/anon-listen", json={"enabled": True})
        _world["hangup"].clear()
        reloads = _world["reload"]
        # First Off: Asterisk still has the guest context (reload didn't take).
        r1 = client.post("/api/anon-listen", json={"enabled": False}).get_json()
        assert "save Off again" in r1["warning"]
        # Second Off: files unchanged, setting already off -- still retried.
        monkeypatch.setattr(app, "_sip_loaded_rpt_mode", lambda ctx, node: None)
        r2 = client.post("/api/anon-listen", json={"enabled": False}).get_json()
        assert "warning" not in r2
        assert _world["hangup"] == ["henwen-listener", "henwen-listener"]
        assert _world["reload"] == reloads + 2

    @pytest.mark.parametrize("bad", [0, 51, "x"])
    def test_cap_validated(self, client, create_user, bad):
        create_user("owner1", role="owner")
        _login(client, "owner1")
        assert client.post("/api/anon-listen", json={"enabled": True, "max": bad}).status_code == 400


class TestGuestRow:
    def _on(self, fresh_db):
        TestSessionRoute()._enable(fresh_db)

    def test_guest_link_is_a_session_link(self, fresh_db):
        self._on(fresh_db)
        assert app._sip_session_link("WE8CHZ-LISTENER")
        assert app._sip_session_link("we8chz-listener")
        assert not app._sip_session_link("27664")

    def test_board_labels_guest_row(self, client, create_user, fresh_db, monkeypatch):
        create_user("owner1", role="owner")
        self._on(fresh_db)
        monkeypatch.setattr(app, "get_cached_status",
                            lambda n: {"connected": ["WE8CHZ-LISTENER"], "links": {}})
        nodes = client.get("/api/status/board").get_json()["nodes"]
        row = nodes[0]["connected"][0]
        assert row["session_label"] == "643930 HenWen Guest"

    def test_x_hangs_up_all_guests_and_holds(self, client, create_user, fresh_db, monkeypatch):
        create_user("owner1", role="owner")
        self._on(fresh_db)
        _login(client, "owner1")
        hung = []
        monkeypatch.setattr(app, "_sip_hangup_endpoint_channels_detail",
                            lambda ep: hung.append(ep) or {"found": 2, "hung": 2, "error": None})
        r = client.post("/api/status/disconnect",
                        json={"local_node": "643930", "remote_node": "WE8CHZ-LISTENER"})
        assert r.status_code == 200 and r.get_json()["hung_up"] == 2
        assert hung == ["henwen-listener"]
        assert app._sip_kick_remaining(app.ANON_KICK_KEY) > 0

    def test_x_refused_for_plain_users(self, client, create_user, fresh_db):
        create_user("owner1", role="owner")
        create_user("kiosk1", password="kiosk1s-password1", role="user")
        self._on(fresh_db)
        _login(client, "kiosk1", "kiosk1s-password1")
        r = client.post("/api/status/disconnect",
                        json={"local_node": "643930", "remote_node": "WE8CHZ-LISTENER"})
        assert r.status_code == 403


class TestKeyedMonitor:
    def test_listen_only_star99_does_not_light_keyed(self, fresh_db):
        _user(fresh_db, "lo", "listeners-password1", callsign="K8DIY", listen_only=1)
        app._sip_keyed_reset()
        ev = {"Event": "DTMFEnd", "Channel": "PJSIP/henwen-u-k8diy-0001", "Uniqueid": "1.1",
              "Exten": "643930", "Digit": "", "Direction": "Received", "Context": "henwen-u-k8diy"}
        for d in "*99":
            assert app._sip_keyed_handle_event(dict(ev, Digit=d), now=1.0) is None
        assert not app._sip_session_keyed("643930", "K8DIY")

    def test_transmitter_star99_still_keys(self, fresh_db):
        _user(fresh_db, "bob", "bobs-password-1", callsign="N8GMZ")
        app._sip_keyed_reset()
        ev = {"Event": "DTMFEnd", "Channel": "PJSIP/henwen-u-n8gmz-0001", "Uniqueid": "1.2",
              "Exten": "643930", "Digit": "", "Direction": "Received", "Context": "henwen-u-n8gmz"}
        out = None
        for d in "*99":
            out = app._sip_keyed_handle_event(dict(ev, Digit=d), now=1.0) or out
        assert out and out[0] == "key"
        app._sip_keyed_reset()

    def test_guest_channel_is_ignored(self):
        ev = {"Event": "DTMFEnd", "Channel": "PJSIP/henwen-listener-0001", "Uniqueid": "1.3",
              "Exten": "643930", "Digit": "*", "Direction": "Received", "Context": "henwen-listener"}
        assert app._sip_keyed_handle_event(ev, now=1.0) is None


class TestLoadedRptMode:
    def _ami(self, monkeypatch, lines):
        class Ami:
            def command(self, cmd, log_level=None):
                return lines
        monkeypatch.setattr(app, "ami_send_command", lambda fn: fn(Ami()))
        _REAL_LOADED.cache_clear()

    def test_reads_mode_from_loaded_dialplan(self, monkeypatch):
        self._ami(monkeypatch, ["[ Context 'henwen-u-k8diy' created by 'pbx_config' ]",
                                "  '643930' =>        1. Answer()",
                                "                     2. Rpt(643930,Pm,K8DIY)"])
        assert _REAL_LOADED("henwen-u-k8diy", "643930") == "Pm"

    def test_P_is_P(self, monkeypatch):
        self._ami(monkeypatch, ["                     2. Rpt(643930,P,K8DIY)"])
        assert _REAL_LOADED("henwen-u-k8diy", "643930") == "P"

    def test_missing_context_is_none(self, monkeypatch):
        self._ami(monkeypatch, ["There is no existence of '643930@henwen-u-k8diy' extension"])
        assert _REAL_LOADED("henwen-u-k8diy", "643930") is None

    def test_ami_error_is_none(self, monkeypatch):
        def boom(fn):
            raise RuntimeError("AMI down")
        monkeypatch.setattr(app, "ami_send_command", boom)
        _REAL_LOADED.cache_clear()
        assert _REAL_LOADED("henwen-u-k8diy", "643930") is None
