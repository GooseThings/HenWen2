"""Values placed inside quoted arguments of inline on*="" handlers.

esc() is not enough there: the HTML parser decodes &#39; back to ' before the
handler runs, so onclick="f('" + esc(x) + "')" lets x close the JS string.
That was a stored XSS on the public kiosk through a net schedule's free-text
node field. The templates now use jsArg() for these, and the node field only
accepts a node number.
"""
import os
import re

import pytest

import app

TEMPLATES = os.path.join(os.path.dirname(app.__file__), "templates")
PAGES = ["status.html", "henwen-manager.html", "status-accessible.html"]

# \'' + esc(x) + '\'   -- esc()'d value inside a single-quoted JS string
_ESC_IN_QUOTES = re.compile(r"\\''\s*\+\s*esc\(")


@pytest.mark.parametrize("page", PAGES)
def test_no_esc_inside_quoted_handler_arguments(page):
    src = open(os.path.join(TEMPLATES, page), encoding="utf-8").read()
    hits = [src.count("\n", 0, m.start()) + 1 for m in _ESC_IN_QUOTES.finditer(src)]
    assert not hits, f"{page}: use jsArg(x) instead of \\'' + esc(x) + '\\' at lines {hits}"


@pytest.mark.parametrize("page", PAGES)
def test_jsarg_helper_is_defined(page):
    src = open(os.path.join(TEMPLATES, page), encoding="utf-8").read()
    if "jsArg(" in src:
        assert "function jsArg(v)" in src


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    app.limiter.reset()


class TestNetNodeValidation:
    @pytest.mark.parametrize("node", ["", "64393", "3123456", "2"])
    def test_accepts_blank_or_node_number(self, node):
        fields, err = app._validate_net_fields(
            {"name": "Net", "node": node, "time": "19:00",
             "recurrence": "weekly", "weekday": 1})
        assert err is None and fields["node"] == node

    @pytest.mark.parametrize("node", ["');alert(1);//", "12345678", "abc", "6439x", "64 393"])
    def test_rejects_anything_else(self, node):
        _, err = app._validate_net_fields(
            {"name": "Net", "node": node, "time": "19:00",
             "recurrence": "weekly", "weekday": 1})
        assert err and "node" in err.lower()

    def test_route_rejects_script_in_node(self, client, create_user):
        create_user("owner1", role="owner")
        create_user("bob", role="user")
        client.post("/login", data={"username": "bob", "password": "password12345"})
        r = client.post("/api/nets", json={"name": "Net", "node": "');alert(1);//",
                                           "time": "19:00", "recurrence": "weekly",
                                           "weekday": 1})
        assert r.status_code == 400
