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

RPT_CONF = """
[643930]
rxchannel = SimpleUSB/usb_643930
[1998]
rxchannel = Local/pseudo
[1999]
rxchannel = USRP/127.0.0.1:34001:32001  ; DVSwitch
"""


@pytest.fixture
def bridge(monkeypatch):
    """Three local nodes; 1999 is the bridge by rxchannel. DVSwitch config
    is absent unless a test sets it."""
    monkeypatch.setattr(app, "read_conf_file", lambda path: RPT_CONF)
    monkeypatch.setattr(app, "_get_dvswitch_config", lambda: None)
    cache, ts = {}, {}
    monkeypatch.setattr(app, "_ami_cache", cache)
    monkeypatch.setattr(app, "_ami_cache_ts", ts)

    def status(node, links=(), connected=(), age=0.0):
        cache[node] = {"links": {l: {"keyed": False} for l in links},
                       "connected": list(connected)}
        ts[node] = time.time() - age
    status.cache, status.ts = cache, ts
    return status


class _FakeAmi:
    def __init__(self, sent):
        self.sent = sent

    def command(self, cmd, **_kw):
        self.sent.append(cmd)
        return []


def test_no_bridge_anywhere_leaves_playback(monkeypatch):
    monkeypatch.setattr(app, "read_conf_file", lambda path: "[643930]\nrxchannel = SimpleUSB/x\n")
    monkeypatch.setattr(app, "_get_dvswitch_config", lambda: None)
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "playback"


def _fresh_all(bridge, **links):
    for n in (NODE, OTHER, BRIDGE):
        bridge(n, links=links.get(n, ()))


def test_bridge_linked_directly_downgrades(bridge):
    _fresh_all(bridge, **{NODE: [BRIDGE, "N8GMZ"]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_bridge_in_connected_list_only_still_counts(bridge):
    _fresh_all(bridge)
    bridge(NODE, connected=[BRIDGE])
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_bridge_linked_through_another_local_node(bridge):
    _fresh_all(bridge, **{NODE: [OTHER], OTHER: [NODE, BRIDGE]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_bridge_up_but_not_linked_keeps_playback(bridge):
    _fresh_all(bridge, **{NODE: ["546054"], OTHER: [BRIDGE]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "playback"


@pytest.mark.parametrize("age", [None, app.CACHE_TTL + 5])
def test_unknown_state_of_target_fails_safe(bridge, age):
    if age is not None:
        bridge(NODE, links=[], age=age)
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


@pytest.mark.parametrize("age", [None, app.CACHE_TTL + 5])
def test_stale_local_node_in_chain_fails_safe(bridge, age):
    """643930 -> 1998 (stale) -> bridge: 1998 can't be skipped."""
    bridge(NODE, links=[OTHER])
    bridge(BRIDGE)
    if age is not None:
        bridge(OTHER, links=[BRIDGE], age=age)
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_remote_peer_without_status_is_skipped(bridge):
    _fresh_all(bridge, **{NODE: ["546054"]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "playback"


def test_disabled_dvswitch_still_protects_configured_bridge(bridge, monkeypatch):
    """Disabling DVSwitch in Manager doesn't unlink the bridge."""
    conf = RPT_CONF.replace("USRP/127.0.0.1:34001:32001", "Local/pseudo")
    monkeypatch.setattr(app, "read_conf_file", lambda path: conf)
    monkeypatch.setattr(app, "_get_dvswitch_config",
                        lambda: {"enabled": 0, "bridge_node": BRIDGE})
    _fresh_all(bridge, **{NODE: [BRIDGE]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_unreadable_rpt_conf_fails_safe(bridge, monkeypatch):
    monkeypatch.setattr(app, "read_conf_file", lambda path: None)
    _fresh_all(bridge, **{NODE: [OTHER], OTHER: [BRIDGE]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_node_polled_by_ami_counts_as_local(bridge, monkeypatch):
    """1998 is gone from rpt.conf but Asterisk still runs it and the poller
    still has its status, so the walk must go through it."""
    conf = RPT_CONF.replace("[1998]", "[x1998]")
    monkeypatch.setattr(app, "read_conf_file", lambda path: conf)
    _fresh_all(bridge, **{NODE: [OTHER], OTHER: [BRIDGE]})
    assert app._bridge_safe_play_cmd("playback", NODE, "x") == "localplay"


def test_localplay_is_never_changed(bridge):
    _fresh_all(bridge, **{NODE: [BRIDGE]})
    assert app._bridge_safe_play_cmd("localplay", NODE, "x") == "localplay"


def test_node_id_plays_localplay_while_bridge_linked(bridge, monkeypatch):
    _fresh_all(bridge, **{NODE: [BRIDGE]})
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
