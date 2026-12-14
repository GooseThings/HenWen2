"""A role change ends the account's open sessions, and the last owner can't
be demoted or deleted.

Every permission check reads the role from the signed session cookie, so a
demoted account used to keep its old powers until it logged out. And with no
owner (and no superuser) left, is_auth_configured() goes false and /login
offers first-run "Create Account" -- as owner -- to any visitor.
"""
import pytest

import app


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    app.limiter.reset()


def _login(client, username, password="password12345"):
    return client.post("/login", data={"username": username, "password": password})


def _uid(username):
    return app.get_db().execute(
        "SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]


class TestRoleChangeEndsSessions:
    def test_demoted_account_is_logged_out(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("su", role="superuser")
        create_user("su2", role="superuser")  # su isn't the last superuser
        su_client = app.app.test_client()
        _login(su_client, "su")
        assert su_client.get("/api/session").get_json()["logged_in"] is True

        _login(client, "owner1")
        r = client.put(f"/api/users/{_uid('su')}", json={"role": "user"})
        assert r.status_code == 200

        # The old cookie still says superuser; it must not keep working.
        assert su_client.get("/api/session").get_json()["logged_in"] is False
        assert su_client.get("/api/users").status_code == 401

    def test_unchanged_role_keeps_sessions(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("bob", role="user")
        bob_client = app.app.test_client()
        _login(bob_client, "bob")

        _login(client, "owner1")
        r = client.put(f"/api/users/{_uid('bob')}", json={"role": "user"})
        assert r.status_code == 200
        assert bob_client.get("/api/session").get_json()["logged_in"] is True

    def test_editing_own_role_keeps_this_session_on_new_role(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("owner2", role="owner")
        _login(client, "owner1")
        r = client.put(f"/api/users/{_uid('owner1')}", json={"role": "superuser"})
        assert r.status_code == 200
        sess = client.get("/api/session").get_json()
        assert sess["logged_in"] is True
        with client.session_transaction() as s:
            assert s["role"] == "superuser"

    def test_role_and_password_together_bump_epoch_once(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("bob", role="admin")
        before = app.get_db().execute(
            "SELECT password_epoch FROM users WHERE username='bob'").fetchone()[0]
        _login(client, "owner1")
        r = client.put(f"/api/users/{_uid('bob')}",
                       json={"role": "user", "password": "a-brand-new-password1"})
        assert r.status_code == 200
        after = app.get_db().execute(
            "SELECT password_epoch FROM users WHERE username='bob'").fetchone()[0]
        assert after == before + 1


class TestLastOwnerGuard:
    def test_last_owner_cannot_demote_self(self, client, create_user):
        create_user("owner1", role="owner")
        _login(client, "owner1")
        r = client.put(f"/api/users/{_uid('owner1')}", json={"role": "admin"})
        assert r.status_code == 400
        assert "last owner" in r.get_json()["error"]
        assert app.is_auth_configured()

    def test_owner_can_be_demoted_when_another_remains(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("owner2", role="owner")
        _login(client, "owner1")
        r = client.put(f"/api/users/{_uid('owner2')}", json={"role": "admin"})
        assert r.status_code == 200

    def test_last_owner_cannot_be_deleted(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("owner2", role="owner")
        _login(client, "owner1")
        assert client.delete(f"/api/users/{_uid('owner2')}").status_code == 200
        # owner1 is now the only owner. Self-delete is refused anyway; the
        # guard is what holds if that check ever changes.
        app.get_db().execute("UPDATE users SET role='superuser' WHERE username='owner1'")
        app.get_db().commit()
        create_user("owner3", role="owner")
        with client.session_transaction() as s:
            s["role"] = "owner"
        r = client.delete(f"/api/users/{_uid('owner3')}")
        assert r.status_code == 400
        assert "last owner" in r.get_json()["error"]
