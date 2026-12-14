#!/bin/bash
# HenWen 2.0 - Uninstaller
#
# Removes what scripts/install.sh installed: the HenWen2 service,
# /opt/HenWen2, the henwen-sip-ws relay unit, the sudoers rule and the
# journald cap. Asks before deleting data. Does not touch HenWen 1.x
# (/opt/HenWen, HenWen.service, /etc/asterisk/henwen.db) if that is also on
# the machine; 1.x ships its own uninstall.sh.
#
# Run as root — either `sudo bash uninstall.sh`, or `bash uninstall.sh` from a
# root shell. sudo is a convenience here, not a dependency: this script only
# ever requires EUID 0 and never invokes sudo itself.
set -e

usage() {
    cat <<USAGE
Usage: bash scripts/uninstall.sh [--purge | --keep-data]

  --purge      Also delete HenWen's database, credentials, recordings, TTS
               voices and uploaded sounds. No prompt.
  --keep-data  Remove the application only, leaving all data in place. No
               prompt.

With neither flag an interactive run asks. A non-interactive run keeps the
data and says so — an unattended uninstall never destroys data silently.
USAGE
}

PURGE=""      # "" = ask, 1 = purge, 0 = keep
while [ $# -gt 0 ]; do
    case "$1" in
        --purge)      PURGE=1 ;;
        --keep-data)  PURGE=0 ;;
        -h|--help)    usage; exit 0 ;;
        *) echo "Unknown option: $1"; echo; usage; exit 1 ;;
    esac
    shift
done

if [ "$EUID" -ne 0 ]; then
    echo "ERROR: uninstall.sh must run as root."
    echo ""
    echo "  With sudo:     sudo bash scripts/uninstall.sh"
    echo "  Without sudo:  su -   then   bash scripts/uninstall.sh"
    exit 1
fi

echo ""
echo "============================================"
echo "  HenWen 2.0 Uninstaller"
echo "============================================"
echo ""

# Everything holding account credentials or user data. The database is the
# important one and the reason this prompt exists at all (issue #80): it holds
# every account's password hash, TOTP secret and recovery codes, plus the
# credentials for every integration configured through the Manager —
# Broadcastify password, YouTube stream key, Discord webhook URLs, IRC NickServ
# password, Meshtastic channel PSK, ntfy/Pushover tokens. install.sh
# deliberately preserves it so an in-place reinstall doesn't wipe the operator's
# accounts and configuration; the consequence nobody expected is that
# uninstall-then-reinstall silently restored working admin logins from before.
DATA_PATHS=(
    "/etc/asterisk/henwen2.db|database: all accounts, 2FA secrets and saved integration credentials"
    "/etc/asterisk/henwen2.db-wal|database journal"
    "/etc/asterisk/henwen2.db-shm|database journal index"
    "/etc/asterisk/custom/henwen-sip-users.conf|per-account SIP credentials"
    "/etc/asterisk/custom/henwen-sip-users-dialplan.conf|per-account SIP dialplan"
    "/etc/asterisk/henwen-tx.secret|SIP secret for the browser TX button"
    "/var/lib/asterisk/henwen_recordings|saved audio recordings"
    "/var/lib/asterisk/henwen_tts_voices|downloaded Piper TTS voice models"
    "/usr/share/asterisk/sounds/henwen|uploaded announcement and node-ID audio"
)

present_paths() {
    local entry path
    for entry in "${DATA_PATHS[@]}"; do
        path="${entry%%|*}"
        [ -e "$path" ] && printf '%s\n' "$entry"
    done
}

FOUND=()
while IFS= read -r line; do [ -n "$line" ] && FOUND+=("$line"); done < <(present_paths)

if [ "${#FOUND[@]}" -gt 0 ]; then
    echo "HenWen data and credentials found on this system:"
    echo ""
    for entry in "${FOUND[@]}"; do
        printf '    %-42s %s\n' "${entry%%|*}" "${entry#*|}"
    done
    echo ""
    if [ -z "$PURGE" ]; then
        if [ -t 0 ]; then
            echo "Keeping these means a future reinstall comes back with the same"
            echo "accounts and passwords still working."
            read -p "Delete them? [y/N]: " REPLY
            [[ "$REPLY" =~ ^[Yy] ]] && PURGE=1 || PURGE=0
        else
            # Never destroy data in an unattended run that didn't ask for it.
            PURGE=0
            echo "Non-interactive run and no --purge given — keeping all of the above."
        fi
    fi
else
    PURGE=0
    echo "No HenWen data files found on this system."
    echo ""
fi

echo "Stopping and disabling the HenWen2 service..."
systemctl stop    HenWen2 2>/dev/null || true
systemctl disable HenWen2 2>/dev/null || true
rm -f /etc/systemd/system/HenWen2.service

# The SIP WebSocket relay (setup/browser-tx/apply.sh) runs code from
# /opt/HenWen2, which is about to go, so it would only crash-loop.
systemctl stop    henwen-sip-ws 2>/dev/null || true
systemctl disable henwen-sip-ws 2>/dev/null || true
rm -f /etc/systemd/system/henwen-sip-ws.service

systemctl daemon-reload

# The sudoers rule grants the asterisk user passwordless root for a handful of
# systemctl commands and two HenWen scripts. Leaving it behind for an app that
# no longer exists is a standing grant pointing at paths anyone able to write
# /opt/HenWen2 could recreate — so it goes unconditionally, not as part of the
# data prompt.
echo "Removing sudoers rule and journald cap..."
rm -f /etc/sudoers.d/henwen-systemctl
rm -f /etc/systemd/journald.conf.d/99-henwen-cap.conf
systemctl restart systemd-journald 2>/dev/null || true

echo "Removing installation directory /opt/HenWen2..."
rm -rf /opt/HenWen2

if [ "$PURGE" = "1" ]; then
    echo "Removing HenWen data and credentials..."
    for entry in "${FOUND[@]}"; do
        path="${entry%%|*}"
        rm -rf "$path"
        echo "      removed $path"
    done
    # Asterisk keeps the per-account SIP endpoints and their dialplan loaded
    # after their files are gone; reload so the deleted credentials stop
    # working now (same reloads as setup/sip-users/rollback.sh).
    if systemctl is-active --quiet asterisk 2>/dev/null; then
        echo "      Reloading Asterisk's SIP accounts and dialplan..."
        asterisk -rx "module reload res_pjsip.so" >/dev/null 2>&1 \
            || echo "      WARNING: PJSIP reload failed; run: sudo asterisk -rx 'module reload res_pjsip.so'"
        asterisk -rx "dialplan reload" >/dev/null 2>&1 \
            || echo "      WARNING: dialplan reload failed; run: sudo asterisk -rx 'dialplan reload'"
    fi
fi

echo ""
echo "============================================"
echo "  Uninstall complete."
echo "============================================"
echo ""
if [ "$PURGE" = "1" ]; then
    echo "  All HenWen accounts and stored credentials were deleted."
    echo "  A future install will start from the first-run setup screen."
else
    if [ "${#FOUND[@]}" -gt 0 ]; then
        echo "  KEPT: HenWen's database and credentials are still on this system."
        echo "        A reinstall will reuse them — the same accounts and"
        echo "        passwords will work again. Re-run with --purge to remove"
        echo "        them, or delete them yourself:"
        echo ""
        for entry in "${FOUND[@]}"; do
            echo "          rm -rf ${entry%%|*}"
        done
        echo ""
    fi
fi
echo "  Left alone (not HenWen's to remove):"
echo "    /etc/asterisk/rpt.conf and /etc/asterisk/rpt_backups/"
echo "    Apache vhosts and any Let's Encrypt certificate from setup-https.sh"
echo "      (usually /etc/apache2/sites-*/henwen*.conf, but any vhost proxying"
echo "      HenWen's port counts, whatever it's named — check 'apache2ctl -S')"
echo "    The firewall rule opening the web port, if install.sh added one"
echo "    Asterisk's own AudioSocket dialplan, if audiosocket-tap was applied"
echo "    The #tryinclude lines setup/sip-users/apply.sh added to pjsip.conf and"
echo "      extensions.conf (harmless once their files are gone)"
echo "    The browser-TX endpoint setup/browser-tx/apply.sh added to Asterisk"
echo "      (undo with setup/browser-tx/rollback.sh before uninstalling)"
echo ""
