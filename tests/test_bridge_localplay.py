"""While the DVSwitch bridge is linked, `rpt playback` is sent as `rpt localplay`.

`playback` joins app_rpt's RPT_CONF, which every link hears, so an
announcement, NWS alert or Node ID would go out on the bridge's DMR
talkgroup. `localplay` joins RPT_TXCONF (this node's own transmitter), and
app_rpt never whispers it to a node-to-node link such as the bridge.
"""
import re
import time

import pytest

import app


NODE, BRIDGE, OTHER = "643930", "1999", "1998"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(app, "_dvswitch_bridge_node_cached", lambda: BRIDGE)
    cache, ts = {}, {}
    monkeypatch.setattr(app, "_ami_cache", cache)
    monkeypatch.setattr(app, "_ami_cache_ts", ts)

    def status(node, links=(), connected=(), age=0.0):
        cache[node] = {"links": {l: {"keyed": False} for l in links},
                       "connected": list(connected)}
        ts[node] = time.time() - age
    return status


class _FakeAmi:
    def __init__(self, sent):
        self.sent = sent

    def command(self, cmd, **_kw):
        self.sent.append(cmd)
        return []


def test_no_bridge_configured_leaves_playback(monkeypatch):
    monkeypatch.setattr(app, "_dvswitch_bridge_node_cached", lambda: None)
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "playback"


def test_bridge_linked_directly_downgrades(bridge):
    bridge(NODE, links=[BRIDGE, "N8GMZ"], connected=[BRIDGE])
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_bridge_in_connected_list_only_still_counts(bridge):
    bridge(NODE, connected=[BRIDGE])
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_bridge_linked_through_another_local_node(bridge):
    bridge(NODE, links=[OTHER])
    bridge(OTHER, links=[NODE, BRIDGE])
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_bridge_up_but_not_linked_keeps_playback(bridge):
    bridge(NODE, links=["546054"], connected=["546054"])
    bridge(OTHER, links=[BRIDGE])          # bridge linked elsewhere, not reachable
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "playback"


@pytest.mark.parametrize("age", [None, app.CACHE_TTL + 5])
def test_unknown_state_fails_safe(bridge, age):
    if age is not None:
        bridge(NODE, links=[], age=age)
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_localplay_is_never_changed(bridge):
    bridge(NODE, links=[BRIDGE])
    assert app._bridge_safe_play_cmd("localplay", NODE, "x") == "localplay"


def test_node_id_plays_localplay_while_bridge_linked(bridge, monkeypatch):
    bridge(NODE, links=[BRIDGE])
    sent = []
    monkeypatch.setattr(app, "ami_send_command", lambda fn: fn(_FakeAmi(sent)))
    row = {"node": NODE, "name": "Main ID", "play_cmd": "playback",
           "sound_path": "henwen/short", "long_sound_path": "", "morse_sound_path": "",
           "initial_sound": "short", "interval_sound": "short", "final_sound": "short"}
    app._play_id_sound(row, "final")
    assert sent == [f"rpt localplay {NODE} henwen/short"]


def test_every_play_site_goes_through_the_guard():
    """No `rpt <play_cmd>` command may be built straight from a stored row."""
    src = open(app.__file__).read()
    built = re.findall(r'f"rpt \{([^}]+)\} ', src)
    assert built, "expected to find the play command f-strings"
    assert all(expr == "play_cmd" for expr in built), built
    assert src.count("_bridge_safe_play_cmd(") >= 4   # definition + 3 call sites
