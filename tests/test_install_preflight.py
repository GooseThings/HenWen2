"""scripts/install-preflight.sh, run against fake filesystem trees.

The installer must stop, having changed nothing, on a machine it can't
install onto cleanly (HenWen 1.x or 2.0 already there, a leftover
/opt/HenWen2, no AllStarLink), and must say what to do instead. Also pins the
2.0 layout the installer, uninstaller, unit template and app agree on.
"""
import getpass
import os
import pathlib
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
PREFLIGHT = REPO / "scripts" / "install-preflight.sh"


def _run(root, src=None, reinstall=False, ast_user=None):
    env = dict(os.environ,
               HENWEN_ROOT=str(root),
               INSTALL_DIR="/opt/HenWen2",
               SERVICE_NAME="HenWen2",
               SRC_DIR=str(src or REPO),
               REINSTALL="1" if reinstall else "0",
               ASTERISK_USER=ast_user or getpass.getuser())
    p = subprocess.run(
        ["bash", "-c", f'. "{PREFLIGHT}"; henwen_preflight; rc=$?; echo "MODE=$INSTALL_MODE"; exit $rc'],
        env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


@pytest.fixture()
def root(tmp_path):
    """A machine with AllStarLink 3 and nothing of HenWen's."""
    (tmp_path / "etc/asterisk").mkdir(parents=True)
    (tmp_path / "etc/asterisk/rpt.conf").write_text("[1999]\n")
    (tmp_path / "etc/systemd/system").mkdir(parents=True)
    (tmp_path / "opt").mkdir()
    (tmp_path / "etc/os-release").write_text('ID=debian\nVERSION_ID="13"\n')
    return tmp_path


def test_fresh_machine(root):
    rc, out = _run(root)
    assert rc == 0, out
    assert "MODE=fresh" in out
    assert "NOTE" not in out


def test_refuses_when_1x_service_exists(root):
    (root / "etc/systemd/system/HenWen.service").write_text("")
    rc, out = _run(root)
    assert rc == 2
    assert "HenWen 1.x is installed" in out
    assert "uninstall.sh --keep-data" in out
    assert "Nothing has been changed" in out


def test_refuses_when_1x_code_exists(root):
    (root / "opt/HenWen").mkdir()
    (root / "opt/HenWen/app.py").write_text("")
    assert _run(root)[0] == 2


def test_refuses_when_2x_installed(root):
    (root / "etc/systemd/system/HenWen2.service").write_text("")
    (root / "opt/HenWen2").mkdir()
    rc, out = _run(root)
    assert rc == 3
    assert "already installed" in out
    assert "Launch Updater" in out and "--reinstall" in out


def test_reinstall_repairs_existing_2x(root):
    (root / "etc/systemd/system/HenWen2.service").write_text("")
    (root / "opt/HenWen2").mkdir()
    rc, out = _run(root, reinstall=True)
    assert rc == 0, out
    assert "MODE=reinstall" in out


def test_refuses_leftover_dir_without_unit(root):
    (root / "opt/HenWen2").mkdir()
    rc, out = _run(root)
    assert rc == 4
    assert "isn't installed there" in out
    assert "sudo mv /opt/HenWen2 /opt/HenWen2.old" in out


def test_running_from_the_install_dir_is_in_place(root):
    target = root / "opt/HenWen2"
    target.mkdir()
    rc, out = _run(root, src=target)
    assert rc == 0, out
    assert "MODE=in-place" in out


def test_refuses_without_asterisk_user(root):
    rc, out = _run(root, ast_user="no-such-user-henwen-test")
    assert rc == 5
    assert "AllStarLink 3" in out


def test_refuses_without_etc_asterisk(root):
    (root / "etc/asterisk/rpt.conf").unlink()
    (root / "etc/asterisk").rmdir()
    rc, out = _run(root)
    assert rc == 6


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to test as another user")
def test_refuses_when_asterisk_user_cannot_write_etc_asterisk(root):
    os.chmod(root / "etc/asterisk", 0o755)          # root-owned, not writable by nobody
    for d in [root, *root.parents]:
        if os.stat(d).st_mode & 0o001 == 0:
            pytest.skip("tmp path not traversable by other users")
    rc, out = _run(root, ast_user="nobody")
    assert rc == 7
    assert "can't write" in out


def test_notes_do_not_stop_the_install(root):
    (root / "etc/asterisk/rpt.conf").unlink()
    (root / "etc/asterisk/henwen.db").write_text("")
    (root / "etc/os-release").write_text('ID=debian\nVERSION_ID="12"\n')
    rc, out = _run(root)
    assert rc == 0, out
    assert "rpt.conf doesn't exist yet" in out
    assert "doesn't" in out and "henwen.db" in out
    assert "Debian 12" in out


# ── The 2.0 layout, agreed on everywhere ─────────────────────────────────

def test_installer_targets_2x():
    src = (REPO / "scripts/install.sh").read_text()
    assert 'INSTALL_DIR="/opt/HenWen2"' in src
    assert 'SERVICE_NAME="HenWen2"' in src
    assert "install-preflight.sh" in src
    assert 'cp "$INSTALL_DIR/systemd/HenWen2.service"' in src
    # Code is installed as a git checkout (Launch Updater needs one) and
    # root-owned (sudoers runs scripts from it as root).
    assert "git clone" in src
    assert 'chown -R root:root "$INSTALL_DIR"' in src
    # The preflight runs before anything is installed.
    assert src.index("henwen_preflight") < src.index("apt-get install")


def test_unit_template_is_2x():
    unit = (REPO / "systemd/HenWen2.service").read_text()
    assert "WorkingDirectory=/opt/HenWen2\n" in unit
    assert "ExecStart=/opt/HenWen2/venv/bin/gunicorn" in unit
    assert "DB_PATH=/etc/asterisk/henwen2.db" in unit
    assert "SECRET_KEY=henwen-change-me-in-production" in unit   # install.sh replaces it
    assert not (REPO / "systemd/HenWen.service").exists()


def test_uninstaller_targets_2x_only():
    src = (REPO / "scripts/uninstall.sh").read_text()
    assert "rm -rf /opt/HenWen2\n" in src
    assert "systemctl stop    HenWen2 " in src
    assert "/etc/asterisk/henwen2.db|" in src
    assert "henwen-sip-ws" in src
    # 1.x's install is left for 1.x's own uninstaller.
    assert "rm -rf /opt/HenWen\n" not in src
    assert "/etc/asterisk/henwen.db|" not in src


def test_app_default_db_is_2x():
    src = (REPO / "app.py").read_text()
    assert 'os.environ.get("DB_PATH",          "/etc/asterisk/henwen2.db")' in src


def test_scripts_are_valid_bash():
    for name in ("install.sh", "install-preflight.sh", "uninstall.sh"):
        p = subprocess.run(["bash", "-n", str(REPO / "scripts" / name)],
                           capture_output=True, text=True)
        assert p.returncode == 0, (name, p.stderr)
