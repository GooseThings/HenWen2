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


# ── jsArg() itself, run in Node ────────────────────────────────────────────
#
# The static check above only proves jsArg() is *used*. This runs each
# template's real esc()/jsArg() source on hostile values, builds the handler
# attribute exactly as the templates do -- onclick="f(' + jsArg(v) + ',this)"
# -- decodes it the way the HTML parser does, runs the result, and checks that
# f() got exactly the original string and nothing else ran. It also checks the
# harness against the old esc()-in-quotes pattern, so a jsArg() that quietly
# degraded to plain esc() would fail here.

import json
import shutil
import subprocess

HOSTILE = [
    "');globalThis.pwned=1;//",
    '");globalThis.pwned=1;//',
    "\\');globalThis.pwned=1;//",
    "\\",
    "line1\nline2\r\n",
    "\u2028\u2029",
    "</script><img src=x onerror=globalThis.pwned=1>",
    "&#39;);globalThis.pwned=1;//",
    "&amp;&quot;",
    "O'Brien",
    "64393",
    "",
]

_HARNESS = r"""
const fs = require('fs');
const [page, mode] = process.argv.slice(1);
const values = JSON.parse(fs.readFileSync(0, 'utf8'));
const src = fs.readFileSync(page, 'utf8');
const grab = n => { const i = src.indexOf('function ' + n + '(');
                    if (i < 0) throw new Error('no ' + n);
                    return src.slice(i, src.indexOf('\n}\n', i) + 2); };
const esc = eval('(' + grab('esc') + ')');
const jsArg = mode === 'old' ? (v => "'" + esc(v) + "'") : eval('(' + grab('jsArg') + ')');
const ENT = {'&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'"};
const decode = a => a.replace(/&(amp|lt|gt|quot|#39);/g, m => ENT[m]);   // single pass
const out = values.map(v => {
  const attr = 'f(' + jsArg(v) + ',this_)';
  globalThis.pwned = 0;
  let args = null, error = null;
  try { new Function('f', 'this_', decode(attr))((...a) => { args = a; }, null); }
  catch (e) { error = String(e); }
  return {value: v, attrHasQuote: attr.includes('"'), args, pwned: globalThis.pwned, error};
});
process.stdout.write(JSON.stringify(out));
"""


def _run_harness(page, mode):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, "-e", _HARNESS, os.path.join(TEMPLATES, page), mode],
                       input=json.dumps(HOSTILE), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.parametrize("page", PAGES)
def test_jsarg_passes_hostile_values_through_unchanged(page):
    for res in _run_harness(page, "new"):
        v = res["value"]
        assert not res["attrHasQuote"], f"raw \" would end the attribute: {v!r}"
        assert res["error"] is None, f"{v!r}: {res['error']}"
        assert not res["pwned"], f"{v!r} ran code"
        assert res["args"] == [v, None], f"{v!r} arrived as {res['args']!r}"


@pytest.mark.parametrize("page", PAGES)
def test_harness_catches_the_old_esc_pattern(page):
    results = _run_harness(page, "old")
    assert any(r["pwned"] or r["error"] or r["args"] != [r["value"], None] for r in results)
