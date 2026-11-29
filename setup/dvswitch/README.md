# DVSwitch bridge (owner-only, opt-in)

Bridges one local AllStarLink node to a DMR network (BrandMeister, TGIF, or
a custom master) via the [DVSwitch](https://dvswitch.org/) suite
(`dvswitch-server`: Analog_Bridge + MMDVM_Bridge, plus `stfu` for
BrandMeister — see below). Off by default on every HenWen install —
`scripts/install.sh` never touches this directory. Everything here is triggered
from Manager > DVSwitch (Owner role only).

## How it fits together

1. Owner fills in DMR ID, callsign, DMR network host/port/password, a
   bridge node number, their station's latitude/longitude, and
   (optionally) AMBE gain/hardware settings in Manager > DVSwitch. Saved
   to the `dvswitch_config` table via `GET/POST /api/dvswitch/config`.
   Latitude/longitude may be left blank on save (so an unrelated edit
   isn't blocked) but **Guided Setup refuses to run without them**: they
   are never defaulted or guessed, since `apply.sh` writes them into
   `MMDVM_Bridge.ini`'s `[Info]` section, which the bridge reports to the
   DMR network when it logs in (TGIF/custom — `MMDVM_Bridge` itself isn't
   used for BrandMeister, but the ini is kept accurate either way). Enter
   decimal degrees; south and west are negative.
2. Once the required fields (including the location) are complete, a "Run Guided Setup" button
   appears. Clicking it hits `POST /api/dvswitch/apply`, which:
   - creates the bridge node's rpt.conf stanza in Python
     (`append_node_stanza()` in app.py) if it doesn't already exist —
     `apply.sh` never touches rpt.conf itself;
   - writes the saved config to a root-only JSON file
     (`/etc/asterisk/henwen-dvswitch-config.json` by default);
   - runs `apply.sh` as root via the same narrowly-scoped passwordless sudo
     rule every other guided-setup script in this repo uses
     (`setup/browser-tx/apply.sh`, `setup/audiosocket-tap/apply.sh`, `setup/ws-audio/apply.sh`);
   - reloads rpt.conf live (`asterisk -rx "rpt restart"`).
3. `check.sh` (read-only) verifies the result — package/service state,
   USRP ports, AMBE source reachability — surfaced via
   `GET /api/dvswitch/diagnostics`.
4. **The bridge node is not automatically linked to your real repeater
   node.** Connect them yourself from the Status Board (check
   "Permanent"). That link does not survive Asterisk reloading rpt.conf —
   which step 2 above does on every single run — so it needs reconnecting
   after every Guided Setup re-run, not just the first one.

## BrandMeister via STFU, not MMDVM_Bridge

For `dmr_network: "brandmeister"`, `apply.sh` does **not** use
MMDVM_Bridge's generic Homebrew `[DMR Network]` gateway — it configures and
runs `stfu.service` instead, a separate DVSwitch package/binary
implementing BrandMeister's own dedicated ODMRT protocol ("STFU" = Simple
Terminal Feature Update, port 54006 instead of Homebrew's 62031).
`mmdvm_bridge.service` is disabled entirely for a BrandMeister config; it's
only used for TGIF/custom, where its Homebrew gateway works fine.

**Why**: this exact `mmdvm-bridge` build (`1.6.8-20241231-94`) reproducibly
segfaults connecting `[DMR Network]` to a real BrandMeister master — a null
`CDMRNetwork*` dereference inside `CDMRControl`'s constructor /
`CDMRSlot::init`, confirmed via `coredumpctl`/`gdb` against a live core
dump, not inferred. Ruled out before concluding it's an upstream bug: bad
`Options` syntax (fixed, still crashed), a misplaced `[Info]` Callsign/
DMRId pair (fixed, still crashed), a wrong `[DMR Network] Id` override
(fixed, still crashed), stale BrandMeister login state from repeated crash-
restarts (waited ~50 minutes, still crashed on the very next clean attempt,
in under a second — too fast to be a real network timeout), and the
BrandMeister credentials themselves (confirmed correct against the owner's
own SelfCare account). The same DMR ID/password connects to `stfu.service`
instantly, with real TG traffic flowing within a second — confirming this
is a bug in that specific compiled binary's BrandMeister handling, not a
HenWen config issue, and not fixable by patching ini values further.
`dvswitch.sh tune <tg>` (talkgroup switching — see below) works identically
against STFU, since the underlying `txTg=` remote command rides Analog_
Bridge's TLV control channel to whichever partner is currently routed, not
a DMR-Network-specific mechanism.

STFU's own config lives in `DVSwitch.ini`'s `[STFU]` section (not
`MMDVM_Bridge.ini`), patched with the same DMR ID/callsign/password/static-
talkgroup fields as the Homebrew path. `BMAddress` is derived from
`network_host`'s leading master-number digits (e.g.
`3104.master.brandmeister.network` → `3104.repeater.net`) — BrandMeister's
own STFU/ODMRT hostname convention (confirmed live against master 3104;
not verified across every master number — override `DVSwitch.ini`'s
`[STFU] BMAddress` by hand if a particular master doesn't follow this
pattern).

If a future `mmdvm-bridge` package release fixes this, switching back to
the Homebrew path for BrandMeister would just mean re-enabling that branch
in `apply.sh` — nothing about the STFU integration is a one-way door.

### `stfu.service` doesn't auto-restart on its own by default

`stfu`'s own shipped systemd unit lists exit codes 255 and 254 in
`RestartPreventExitStatus` (see the comment block at the bottom of
`/usr/lib/systemd/system/stfu.service`), so systemd never restarts it after
either. Both are what a BrandMeister outage produces:

- **255** (`ERROR_SERVER_TIMEOUT`): an established connection timed out.
- **254** (`ERROR_FATAL_ERROR`): on the next run STFU tries the login three
  times itself, about 6s apart, logs `Retry count exceeded`, and gives up.

So any outage longer than about 20s left the bridge silently dead, with no
audio and no error anywhere in HenWen, until someone restarted it by hand.
Confirmed live twice: first for hours after an idle-period timeout, then
for about 36 hours after the server stopped answering (2026-11-28), once
the 255 restart had run into 254.

`apply.sh` installs a systemd drop-in
(`/etc/systemd/system/stfu.service.d/henwen-restart-on-timeout.conf`):

```ini
[Service]
RestartPreventExitStatus=
RestartPreventExitStatus=251 253
RestartSec=60
```

- 251 (port in use) and 253 (ini parse error) stay blocked, since those
  need someone to fix the config before a retry could help.
- `RestartSec=60` paces the retries to three login attempts per ~80s while
  BrandMeister is unreachable. BrandMeister publishes no reconnect limit
  (its help site's only timed block is loop prevention for short key-ups);
  the pacing is a courtesy to its master servers.
- The delay is fixed rather than growing (`RestartSteps=`) because systemd
  resets the restart counter only on a manual start: a growing delay would
  ratchet up across separate outages and stay at its maximum.
- A wrong BrandMeister password also ends in 254, so it is retried at the
  same pace. The STFU log shows the login error either way.

A drop-in, rather than an edit to the package's own unit file, survives a
`stfu` package upgrade. Re-run guided setup (or `apply.sh`) to install the
current version on an existing bridge.

### `stfu.service`'s reload signal actually kills it (logrotate)

A second, separate way the bridge goes silently dead: `/etc/logrotate.d/
STFU` (shipped by the `stfu` package) runs `systemctl reload stfu` in its
postrotate stanza on every log rotation. `stfu.service`'s own shipped unit
wires `ExecReload` to `kill -2` (SIGINT) — but STFU treats SIGINT as "exit
now", not "reopen my log file" (confirmed live: `Signal 2 received, exiting
STFU` / `exitApp with result code 0`). That's a clean exit(0), which
`Restart=on-failure` correctly does **not** restart, since exit 0 isn't a
failure — so a routine daily/100KB log rotation silently killed the bridge
and it stayed dead until manually noticed, same failure mode as the
exit-255 case above but a different trigger, and not fixed by that drop-in
(this is an exit-0 problem, not an exit-255 one). `apply.sh` overwrites
`/etc/logrotate.d/STFU` with a `copytruncate` version instead of guessing
at some other signal STFU might handle correctly — `copytruncate` rotates
the log without signaling the process at all, the standard remedy for a
daemon that doesn't support live log reopening. Unlike the systemd
drop-in, logrotate has no drop-in directory concept, so this overwrites the
package-shipped file directly; a `stfu` package upgrade could revert it,
but re-running `apply.sh` (idempotent) reinstates it.

### Logrotate reload hooks for stopped units

The `mmdvm-bridge` and Analog_Reflector packages each ship a logrotate rule
whose postrotate runs a bare `systemctl reload <unit>`. Reloading a unit
that isn't running exits non-zero, so the nightly `logrotate.service` run
was marked failed on a BrandMeister install, where `mmdvm_bridge.service`
is deliberately disabled (confirmed live). `apply.sh` rewrites those two
hooks to reload only when the unit is active. Like the STFU override above,
this edits package-shipped files in place, so a package upgrade could
revert it; re-running `apply.sh` reinstates it.

## What `apply.sh` does

- Adds the DVSwitch apt repository for this box's Debian codename
  (`dvswitch.org/<codename>` — DVSwitch's own documented install method)
  and installs `analog-bridge`, `mmdvm-bridge`, and `stfu`.
- Patches (not replaces) `Analog_Bridge.ini`, and either `MMDVM_Bridge.ini`
  (TGIF/custom) or `DVSwitch.ini`'s `[STFU]` section (BrandMeister) — every
  key it doesn't mention keeps the package's own shipped default.
- Enables and starts `analog_bridge.service` plus whichever of
  `mmdvm_bridge.service` (TGIF/custom) or `stfu.service` (BrandMeister) the
  configured network actually needs — the other one is explicitly stopped
  and disabled, not left in whatever state it was previously in. The
  package ships several other mode gateways too (D-Star, P25, NXDN, YSF) —
  out of scope for this DMR-only feature, so those are also stopped and
  disabled regardless of network.
- Writes the saved audio levels (see "Audio levels" below).
- Points Analog_Bridge's active audio routing at the right partner
  (`dvswitch.sh mode STFU` or `dvswitch.sh mode DMR`) — best-effort; a
  failure here is logged but doesn't fail the whole run, since it's easy to
  redo by hand once the services are confirmed up.

**Not verified against a real install on real hardware**: the exact ini
file paths (`/opt/Analog_Bridge/Analog_Bridge.ini`,
`/opt/MMDVM_Bridge/MMDVM_Bridge.ini`, `/opt/MMDVM_Bridge/DVSwitch.ini`)
come from DVSwitch's published systemd unit files and this session's own
live inspection of one real install, not an exhaustive survey — override
via `ANALOG_BRIDGE_INI`/`MMDVM_BRIDGE_INI`/`DVSWITCH_INI` env vars if they
differ. Same for whether the DVSwitch apt repo actually ships arm64/armhf
builds (a Raspberry Pi target) — confirm before relying on this on Pi
hardware.

## Static vs. dynamic talkgroups

**BrandMeister (STFU)**: `static_talkgroups`' first entry becomes
`DVSwitch.ini`'s `[STFU] StartTG` — confirmed live this puts the bridge on
that TG immediately and receives real traffic without any BrandMeister
self-care configuration needed. STFU is single-TG-at-a-time by design (not
Homebrew's TS1/TS2 multi-static-TG model): whatever TG it's tuned to is the
one being relayed, full stop. `dvswitch.sh tune <tg>` (what the Kiosk's
talkgroup preset buttons call via `POST /api/dvswitch/tune`) changes it
live.

**TGIF/custom (MMDVM_Bridge Homebrew gateway)**: `static_talkgroups` only
ever becomes `MMDVM_Bridge.ini`'s `StartupTG` key, which seeds Analog_
Bridge/the USRP tag's own idea of "current TG" at boot — cosmetic only, it
does not register a static link with the network. Without a real static
entry the bridge is dynamic-TG-only: your own transmissions register fine
on the network's talker list, but nothing plays back locally afterward,
since you were never statically linked to the TG. `apply.sh` clears
`[DMR Network] Options` (the package ships it live and uncommented as
`StartRef=3100;RelinkTime=15;`, DMR+/XLX reflector syntax meaningless to a
Homebrew-protocol connection) but does not attempt to fill it with a real
static-TG value for these networks — not investigated for TGIF/custom, and
the BrandMeister-specific `TS2_1=<tg>;` syntax that was tried here crashed
`mmdvm-bridge` outright (see above) rather than just failing to register.
If TGIF/custom has an equivalent to BrandMeister's self-care static-TG
config, use that.

## Audio levels

Manager > DVSwitch > Audio Levels sets Analog_Bridge's `[USRP]` audio keys,
one group per direction. The names are easy to get backwards, so this is
what the package-shipped `Analog_Bridge.ini` says about each:

| Direction | Keys | Shipped | HenWen field |
|---|---|---|---|
| AllStar -> DMR (what DMR hears) | `tlvAudio`, `tlvGain` | `AUDIO_USE_GAIN`, 0.35 | `tlv_audio`, `dmr_gain` |
| DMR -> AllStar (what the node hears) | `usrpAudio`, `usrpGain`, `usrpAGC` | `AUDIO_USE_GAIN`, 1.50, `-20,10,100` | `usrp_audio`, `allstar_gain`, `agc_*` |

The software AMBE encoder is hot at unity, which is why `tlvGain` ships at
0.35. Earlier HenWen versions wrote 1.0 over both gains on every guided
setup run. On one live install that made AllStar -> DMR audio about three
times too loud: a browser operator had to set their mic to 20% on the bridge
and 60% everywhere else. The defaults now match the package's.

**Apply Audio Levels** (`POST /api/dvswitch/audio`) does this:

1. It saves the values to `dvswitch_config`.
2. It sets them on the running bridge by sending the same remote-control
   commands that `dvswitch.sh tlvAudio|usrpAudio|usrpAgc` send. These go over
   the same unprivileged UDP port that `tune` uses (ABInfo `tlv.rx_port`), so
   the change takes effect immediately. HenWen sends the datagrams itself
   (`0x05`, length byte, `key=value`) and doesn't build a command line from
   request data. Analog_Bridge doesn't restart, so the tuned
   talkgroup stays (a restart drops back to `txTg`).
3. It runs `apply.sh --audio-only`, which patches only those five keys in
   `Analog_Bridge.ini` so they survive a restart. The previous file is kept
   as `Analog_Bridge.ini.bak-henwen-audio`. Nothing else is installed,
   restarted, or changed.

"Running now" under each gain is read back from `/tmp/ABInfo_<port>.json`.
That file doesn't include the AGC parameters, so the AGC fields can only
show the saved values. Analog_Bridge 1.6.4 accepts all four modes
(`AUDIO_UNITY`, `AUDIO_USE_GAIN`, `AUDIO_USE_AGC`, `AUDIO_USE_BPF`) for
either key. The page offers only the modes the shipped ini documents for
each one.

## AMBE vocoder

**No hardware dongle is required.** Analog_Bridge ships a bundled software
AMBE/IMBE codec (mbelib for decode, an op25-derived encoder) and uses it
automatically (`decoderFallBack = true` is Analog_Bridge's own shipped
default) with zero hardware present. `ambe_source: "software"` in the
Manager config is the default for this reason. A real hardware dongle
(ThumbDV/DVstick, serial) or a network `AMBEServer` is an optional
quality/CPU-offload upgrade, set via `ambe_source: "hardware"` /
`"network"`.

**Unverified**: the software AMBE codec's CPU cost on a Raspberry Pi Zero
2 W (this project's hardware floor — see CLAUDE.md's Hardware Target
section) has not been benchmarked on real hardware. The Manager page
carries a warning about this next to the guided-setup button; don't
remove it without a real measurement.

## Rollback

`sudo bash setup/dvswitch/rollback.sh` stops/disables all three units
(`analog_bridge`, `mmdvm_bridge`, `stfu`) and restores the ini files from
the most recent `apply.sh` backup (`/root/henwen-dvswitch-backup-
<timestamp>/`). It deliberately does **not** remove the rpt.conf bridge
node (app.py created it, not this script) or uninstall the packages — use
the Manager raw rpt.conf editor (superuser) and `apt-get remove analog-
bridge mmdvm-bridge stfu` respectively if a full teardown is wanted.
