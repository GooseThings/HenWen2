# HenWen 2.0 — AllStarLink 3 Node Manager & Kiosk

A browser-based node manager with a simple, easy to use, web kiosk that is rich with features and supports a full duplex web transciever. Deploys as an add-on for a new or existing AllStarLink 3 node.

**What's new in 2.0:** listening and transmitting from the browser are a real
VoIP call into the node. Each account with a callsign gets its own SIP login,
shows up under Connected Nodes by callsign, hears the node without hearing
itself, and keys up with push-to-talk. Accounts without a callsign keep the
1.x stream.

> **Beta.** The current release is
> [v2.0.0-beta.2](https://github.com/GooseThings/HenWen2/releases). 2.0 is
> forked from HenWen 1.x and is being
> built in phases; some of the 1.x audio code is still here until a phase
> retires it.

![Kiosk](docs/images/Screenshot_2026-10-07_142154.jpg)

## Highlights

- **Node management:** connect/disconnect/monitor, Smart Connector schedules, DTMF macros and schedules, node access lists
- **Audio:** Listen and push-to-talk over one call per user (listen-only accounts and optional guest listeners can't transmit), recording, Broadcastify/YouTube relay, scheduled and TTS announcements, NWS alerts
- **Status Board:** full-screen kiosk with a live map, no login needed to view
- **Accounts:** Owner/Superuser/Admin/Kiosk roles, 2FA, per-user SIP credentials

## Requirements

AllStarLink 3 on Debian 12/13, Python 3.8+, root, `ffmpeg`. Minimum hardware
is a Raspberry Pi 4 (4GB) or a 2+ core x86-64 machine. Browser audio needs
HTTPS.

Node settings (call sign, radio interface, the rest of `rpt.conf`) are edited
in AllStarLink's [ASL Web UI](https://allstarlink.github.io/web-ui/), which
needs Debian 13. See
[running with the ASL Web UI](https://github.com/GooseThings/HenWen2/wiki/Running-with-the-ASL-Web-UI)
for the setup steps.

## Install

On a machine already running AllStarLink 3 with your node set up:

```bash
git clone https://github.com/GooseThings/HenWen2.git
cd HenWen2
sudo bash scripts/install.sh
```

The installer puts HenWen in `/opt/HenWen2` as the `HenWen2` service and
prints the address to open. The first person to open it creates the Owner
account, so do that straight away. The Manager then shows a Getting Started
checklist of what's left.

The installer checks the machine before changing anything. It stops without
changing anything if HenWen 1.x is installed (there's no 1.x upgrade path
yet), or if 2.0 is already installed. To update 2.0, use Manager > Launch
Updater. To repair an install, run `sudo bash /opt/HenWen2/scripts/install.sh
--reinstall`. To remove HenWen, run `sudo bash /opt/HenWen2/scripts/uninstall.sh`,
which asks before deleting accounts and data.

See the wiki's
[Installation](https://github.com/GooseThings/HenWen2/wiki/Installation) page
for details.

## Documentation

- **[HenWen 2.0 wiki](https://github.com/GooseThings/HenWen2/wiki)** — installation and updating, the Status Board and roles, Listen and Transmit, per-user SIP setup, each feature, troubleshooting, and [running with the ASL Web UI](https://github.com/GooseThings/HenWen2/wiki/Running-with-the-ASL-Web-UI)
- [`docs/HENWEN2-PLAYBOOK.md`](docs/HENWEN2-PLAYBOOK.md) — plan, phase status, decisions
- [`docs/ASL-WEB-UI-PLAN.md`](docs/ASL-WEB-UI-PLAN.md) — what HenWen hands over to AllStarLink's new web UI, and what it keeps

## Status and roadmap

Phases 0-3 are done: per-user SIP accounts, one call for Listen and
push-to-talk, and listeners shown by callsign with a keyed light.
Listen-only accounts are now enforced inside the call, and the owner can let
visitors listen without logging in. Next is
telling listeners apart from nodes by their live call, then recording and the
stream relay on the new audio path. HenWen also runs alongside AllStarLink's
ASL Web UI and leaves node configuration to it: Manager's rpt.conf editor,
backups and Asterisk console are gone, and macros and schedules stay.
See the wiki's [Status](https://github.com/GooseThings/HenWen2/wiki/Status) page.

## Support and contributing

Questions and bug reports go to [issues](https://github.com/GooseThings/HenWen2/issues);
pull requests are welcome. Maintained by N8GMZ. See [CHANGELOG.md](CHANGELOG.md).

## License

GPL-3.0 — use at your own risk. Not affiliated with AllStarLink, Inc.

*73 de N8GMZ dit dit*
