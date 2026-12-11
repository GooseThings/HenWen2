"""Session links are classified by the live call, not only by name: a link
named like a provisioned callsign is a HenWen listener only while that
account's call is up (playbook, issue #5 follow-up: the NT0Y collision)."""
import pytest

import app


def _row(name, context, uniqueid="1700000000.1"):
    # name!context!exten!priority!state!app!data!callerid!accountcode!
    # peeraccount!amaflags!duration!bridgeid!uniqueid
    return f"{name}!{context}!643930!3!Up!Rpt!643930,P,X!!!!3!42!!{uniqueid}"


class _FakeAMI:
    def __init__(self, lines=(), fail=False):
        self.lines, self.fail, self.calls = list(lines), fail, 0

    def command(self, cmd, log_level="INFO"):
        assert cmd == "core show channels concise"
        self.calls += 1
        if self.fail:
            raise ConnectionError("socket closed")
        return self.lines


@pytest.fixture
def provisioned(monkeypatch):
    monkeypatch.setattr(app, "_sip_session_callsigns",
                        lambda: frozenset({"N8GMZ", "NT0Y"}))


class TestListingParse:
    def test_context_and_channel_name_both_identify_a_call(self):
        lines = [
            _row("PJSIP/henwen-u-n8gmz-0000001a", "henwen-u-n8gmz"),
            _row("Local/2643930@x-00000001;2", "henwen-u-k8diy"),     # headless test call
            _row("PJSIP/henwen-u-wo8e-0000001b", "rpt-something"),   # left its context
            _row("IAX2/643930-1234", "radio-secure"),
            _row("PJSIP/henwen-listener-00000002", "henwen-listener"),
            "short!row",
        ]
        assert app._sip_live_call_callsigns(lines) == {"N8GMZ", "K8DIY", "WO8E"}


class TestClassification:
    def test_falls_back_to_the_name_with_no_listing(self, provisioned):
        assert app._sip_session_link("N8GMZ")
        assert app._sip_session_link("NT0Y")
        assert not app._sip_session_link("KD8XYZ")

    def test_iax_link_named_like_an_account_is_a_node(self, provisioned):
        ami = _FakeAMI([_row("PJSIP/henwen-u-n8gmz-0000001a", "henwen-u-n8gmz")])
        assert app._sip_live_maybe_refresh(ami, "643930", ["N8GMZ", "NT0Y", "27664"])
        assert app._sip_session_link("N8GMZ")
        assert not app._sip_session_link("NT0Y")
        # Unaffected by the listing either way.
        assert app._sip_session_link("0HenWen-Web")
        assert not app._sip_session_link("27664")

    def test_a_hung_up_call_still_counts_for_the_grace_period(self, provisioned):
        ami = _FakeAMI([_row("PJSIP/henwen-u-n8gmz-0000001a", "henwen-u-n8gmz")])
        app._sip_live_maybe_refresh(ami, "643930", ["N8GMZ"], now=1000.0)
        ami.lines = []
        app._sip_live_maybe_refresh(ami, "643930", ["N8GMZ"], now=1000.0 + app.SIP_LIVE_REFRESH_SEC)
        # The link vanishing from lstats a cycle later must not read as a node
        # disconnecting (that would fire a "Node Disconnected" alert).
        assert app._sip_live_verdict("N8GMZ", now=1010.0) is True
        assert app._sip_live_verdict("N8GMZ", now=1000.0 + app.SIP_LIVE_GRACE_SEC + 1) is not True

    def test_old_listing_proves_nothing(self, provisioned):
        app._sip_live_maybe_refresh(_FakeAMI([]), "643930", ["NT0Y"], now=1000.0)
        assert app._sip_live_verdict("NT0Y", now=1001.0) is False
        assert app._sip_live_verdict("NT0Y", now=1000.0 + app.SIP_LIVE_TRUST_SEC + 1) is None

    def test_failed_listing_keeps_the_name_fallback(self, provisioned):
        ami = _FakeAMI(fail=True)
        assert not app._sip_live_maybe_refresh(ami, "643930", ["NT0Y"])
        assert ami.calls == 1
        assert app._sip_session_link("NT0Y")


class TestRefreshCost:
    def test_no_listing_without_a_provisioned_name_linked(self, provisioned):
        ami = _FakeAMI()
        for t in range(20):
            app._sip_live_maybe_refresh(ami, "643930", ["27664", "0HenWen-Web", "KD8XYZ"], now=1000.0 + t)
        assert ami.calls == 0

    def test_known_links_are_relisted_on_the_interval_only(self, provisioned):
        ami = _FakeAMI([_row("PJSIP/henwen-u-n8gmz-0000001a", "henwen-u-n8gmz")])
        for t in range(10):
            app._sip_live_maybe_refresh(ami, "643930", ["N8GMZ"], now=1000.0 + t)
        assert ami.calls == 2      # t=0 (new) and t=5 (interval)

    def test_a_newly_linked_name_is_listed_at_once(self, provisioned):
        ami = _FakeAMI([_row("PJSIP/henwen-u-n8gmz-0000001a", "henwen-u-n8gmz")])
        app._sip_live_maybe_refresh(ami, "643930", ["N8GMZ"], now=1000.0)
        app._sip_live_maybe_refresh(ami, "643930", ["N8GMZ", "NT0Y"], now=1001.0)
        assert ami.calls == 2
        assert app._sip_live_verdict("NT0Y", now=1001.0) is False
