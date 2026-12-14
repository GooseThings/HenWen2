#!/bin/bash
# HenWen 2.0 installer: pre-flight checks.
#
# Sourced by scripts/install.sh, which calls henwen_preflight before it
# changes anything. Kept in its own file so tests/test_install_preflight.py
# can run it against a fake filesystem (HENWEN_ROOT) without touching the
# real system.
#
# Inputs (environment):
#   HENWEN_ROOT     prefix for every system path checked (default: none)
#   INSTALL_DIR     2.0 install location (default /opt/HenWen2)
#   SERVICE_NAME    2.0 unit name (default HenWen2)
#   SRC_DIR         the checkout install.sh is running from
#   REINSTALL       1 if --reinstall was given
#   ASTERISK_USER   the account the service runs as (default asterisk)
#
# Sets INSTALL_MODE to one of:
#   fresh      nothing installed yet; install code from SRC_DIR
#   in-place   SRC_DIR *is* INSTALL_DIR (cloned straight to /opt/HenWen2)
#   reinstall  2.0 already installed and --reinstall given: redo the system
#              steps, leave the code and the unit file as they are
#
# Returns 0 to proceed, or non-zero after printing what's wrong and what to
# do about it. Nothing on the system has been changed at that point.

henwen_preflight() {
    local root="${HENWEN_ROOT:-}"
    local install_dir="${INSTALL_DIR:-/opt/HenWen2}"
    local service="${SERVICE_NAME:-HenWen2}"
    local ast_user="${ASTERISK_USER:-asterisk}"
    local src real_src real_target
    src="${SRC_DIR:-$(pwd)}"
    INSTALL_MODE=""

    _pf_refuse() {
        echo ""
        echo "ERROR: $1"
        shift
        local line
        for line in "$@"; do echo "  $line"; done
        echo ""
        echo "  Nothing has been changed."
        echo ""
    }

    # ── HenWen 1.x ────────────────────────────────────────────
    # 2.0 can't upgrade a 1.x install yet: the migration is Phase 6. Both
    # would also want port 5000.
    if [ -f "$root/etc/systemd/system/HenWen.service" ] || [ -f "$root/opt/HenWen/app.py" ]; then
        _pf_refuse "HenWen 1.x is installed on this machine." \
            "This installer sets up HenWen 2.0 and can't upgrade a 1.x install yet" \
            "(that's planned; see the wiki's Status page). Your options:" \
            "" \
            "  * Keep using 1.x. Nothing to do." \
            "  * Replace it with a fresh 2.0. Remove 1.x first, keeping its data:" \
            "        sudo bash /opt/HenWen/scripts/uninstall.sh --keep-data" \
            "    then run this installer again. 2.0 starts with its own empty" \
            "    database, so you'll create a new Owner account; 1.x's database" \
            "    (/etc/asterisk/henwen.db) is left untouched."
        return 2
    fi

    real_src="$(cd "$src" 2>/dev/null && pwd -P)"
    real_target="$(cd "$root$install_dir" 2>/dev/null && pwd -P)"

    # ── HenWen 2.0 already installed ──────────────────────────
    if [ -f "$root/etc/systemd/system/${service}.service" ]; then
        if [ "${REINSTALL:-0}" = "1" ]; then
            INSTALL_MODE="reinstall"
        else
            _pf_refuse "HenWen 2.0 is already installed (${service}.service, $install_dir)." \
                "To update it, use Manager > Launch Updater, or:" \
                "    sudo bash $install_dir/scripts/update.sh" \
                "To repair this install (packages, folders, permissions, sudo rules," \
                "the AMI user) without touching its code, settings or accounts:" \
                "    sudo bash $install_dir/scripts/install.sh --reinstall"
            return 3
        fi
    elif [ -n "$real_target" ] && [ "$real_src" = "$real_target" ]; then
        INSTALL_MODE="in-place"
    elif [ -e "$root$install_dir" ]; then
        _pf_refuse "$install_dir already exists, but HenWen 2.0 isn't installed there" \
            "(there's no ${service}.service). It may be left over from an earlier attempt." \
            "Either run the installer from inside it:" \
            "    sudo bash $install_dir/scripts/install.sh" \
            "or move it out of the way and run this installer again:" \
            "    sudo mv $install_dir ${install_dir}.old"
        return 4
    else
        INSTALL_MODE="fresh"
    fi

    # ── AllStarLink 3 ─────────────────────────────────────────
    if ! getent passwd "$ast_user" >/dev/null 2>&1; then
        _pf_refuse "There's no '$ast_user' user on this machine." \
            "HenWen runs alongside AllStarLink 3, which creates that user. Install" \
            "AllStarLink 3 first (https://allstarlink.github.io/), set up your node," \
            "then run this installer again."
        return 5
    fi
    if [ ! -d "$root/etc/asterisk" ]; then
        _pf_refuse "AllStarLink 3 doesn't seem to be installed (no /etc/asterisk)." \
            "Install AllStarLink 3 first (https://allstarlink.github.io/), set up" \
            "your node, then run this installer again."
        return 6
    fi

    # The account database lives in /etc/asterisk. SQLite writes two files
    # beside it, so the service user needs to write the folder itself.
    local can_write=1
    if [ "$(id -un)" = "$ast_user" ]; then
        [ -w "$root/etc/asterisk" ] || can_write=0
    elif [ "$(id -u)" = "0" ] && command -v runuser >/dev/null 2>&1; then
        runuser -u "$ast_user" -- test -w "$root/etc/asterisk" 2>/dev/null || can_write=0
    fi
    if [ "$can_write" = "0" ]; then
        _pf_refuse "The '$ast_user' user can't write $root/etc/asterisk." \
            "HenWen keeps its account database there and runs as '$ast_user'." \
            "On a standard AllStarLink 3 install that user owns the folder. Check:" \
            "    ls -ld /etc/asterisk" \
            "and fix the ownership if it was changed, then run this installer again."
        return 7
    fi

    # ── Notes that don't stop the install ─────────────────────
    if [ ! -f "$root/etc/asterisk/rpt.conf" ]; then
        echo "NOTE: /etc/asterisk/rpt.conf doesn't exist yet. HenWen will install, but"
        echo "      it needs a configured node to do anything (sudo asl-menu)."
    fi
    if [ -f "$root/etc/asterisk/henwen.db" ] && [ "$INSTALL_MODE" != "reinstall" ]; then
        echo "NOTE: found HenWen 1.x's database (/etc/asterisk/henwen.db). 2.0 doesn't"
        echo "      read it; it starts fresh with /etc/asterisk/henwen2.db. The 1.x file"
        echo "      is left untouched."
    fi
    if [ -r "$root/etc/os-release" ]; then
        local os_id os_ver
        os_id=$(sed -n 's/^ID=//p' "$root/etc/os-release" | tr -d '"')
        os_ver=$(sed -n 's/^VERSION_ID=//p' "$root/etc/os-release" | tr -d '"')
        if [ "$os_id" = "debian" ] && [ "${os_ver%%.*}" != "13" ]; then
            echo "NOTE: this is Debian ${os_ver:-unknown}. HenWen works, but AllStarLink's ASL Web"
            echo "      UI, which HenWen 2.0 uses for node settings, needs Debian 13. Until"
            echo "      then, change node settings with sudo asl-menu."
        fi
    fi
    return 0
}
