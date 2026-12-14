"""Easy Anti-Cheat's system service, installed with Epic's standalone setup.

eacsteam downloads Epic's service setup and runs
`easyanticheat_eos_setup install standalone --uid=<user>` as root: the service for
every game, no launcher or game needed. It's also the only way that works with the
Flatpak launcher, Epic's officially supported one, which can't install it itself.

On SteamOS (ID=steamos, read-only /usr) the setup builds a systemd-sysext image,
/var/lib/extensions/easyanticheat_eos.raw (extension-release ID=_any, so it survives
SteamOS version changes), holding /usr/local/bin/easyanticheat_eos and the units
easyanticheat_eos.{socket,service}. The socket is static, pulled in by a
sockets.target.d drop-in inside the image; the service only runs while a protected
game does. Users are authorized by files in /var/lib/easyanticheat_eos/authorizedusers/.

The setup runs `systemd-sysext refresh`, which re-mounts /usr. Any overlay mounted on
the old /usr stays on top and hides the new units (seen on the device: socket "not
found"), so eacsteam takes older versions' writable overlays off first and remounts
its modules overlay afterwards.

Revert: `easyanticheat_eos uninstall standalone` (`eacsteam anticheat remove`).
"""

import os

from . import artifacts, epic, mounts
from .common import Error, log, run, warn

SETUP_URL = "https://modules-cdn.eac-prod.on.epicgames.com/service/linux_x64/easyanticheat_eos_setup"
SYSEXT_IMAGE = "/var/lib/extensions/easyanticheat_eos.raw"
SERVICE_BIN = "/usr/local/bin/easyanticheat_eos"
UNITS = ("easyanticheat_eos.socket", "easyanticheat_eos.service")
AUTH_DIR = "/var/lib/easyanticheat_eos/authorizedusers"
# written by eacsteam <= 0.1 for the launcher-driven install
OLD_RULE = "/etc/polkit-1/rules.d/49-eacsteam-eac-install.rules"


def _unit_state(u):
    en = run(["systemctl", "is-enabled", u], check=False).stdout.strip()
    ac = run(["systemctl", "is-active", u], check=False).stdout.strip()
    return {"unit": u, "enabled": en, "active": ac}


def installed():
    return os.path.exists(SYSEXT_IMAGE) or os.path.exists(SERVICE_BIN)


def user_authorized(uid=None):
    uid = epic.desktop_user().pw_uid if uid is None else uid
    return os.path.exists(os.path.join(AUTH_DIR, str(uid)))


def status():
    inst = installed()
    units = [_unit_state(u) for u in UNITS] if inst else []
    sock = units[0] if units else None
    auth = user_authorized()
    return {
        "booted_eac": mounts.booted_entry() == "eac",
        "standalone": inst,
        "sysext_image": os.path.exists(SYSEXT_IMAGE),
        "user_authorized": auth,
        "units": units,
        "launcher_installed": epic.status()["installed"],
        "ready": bool(inst and auth and sock and sock["active"] == "active"),
    }


def _fetch_setup():
    """Download Epic's current service setup (not pinnable: Epic updates it in place)."""
    from . import artifacts
    path = artifacts.download(SETUP_URL)
    with open(path, "rb") as f:
        head = f.read(4)
    if head != b"\x7fELF":
        os.unlink(path)
        raise Error("the EAC service setup download isn't a Linux program; nothing was installed")
    os.chmod(path, 0o755)
    log(f"EAC service setup sha256 {artifacts.sha256_file(path)}")
    return path


def install(actions):
    """Epic's documented standalone install: the service for every game, no launcher needed."""
    uid = epic.desktop_user().pw_uid
    if installed() and os.path.exists(os.path.join(AUTH_DIR, str(uid))):
        log("Easy Anti-Cheat's service is already installed (standalone) and the user is authorized")
        return status()
    holder = {}
    actions.do(f"download Epic's EAC service setup from {SETUP_URL}",
               lambda: holder.__setitem__("p", _fetch_setup()))
    setup = holder.get("p", "<downloaded setup>")
    if mounts.booted_entry() == "eac":
        actions.do("take older eacsteam versions' writable /usr overlays off this boot, if mounted "
                   "(they would hide the units the setup merges)", mounts.unmount_writable)

    def run_setup():
        r = run([holder["p"], "install", "standalone", f"--uid={uid}"], check=False, capture=False)
        if r.returncode != 0:
            warn(f"Epic's setup exited with {r.returncode}; checking what it managed to install")

    actions.do("install Easy Anti-Cheat's service for every game (on SteamOS: a systemd-sysext image in "
               f"{os.path.dirname(SYSEXT_IMAGE)}, then `systemd-sysext refresh`)\n"
               f"      $ {setup} install standalone --uid={uid}", run_setup)
    actions.do("make sure Bazzite's modules are still mounted and systemd sees the new units",
               mounts.after_sysext_refresh)
    # The socket is static: the image's sockets.target.d drop-in pulls it in at every boot
    # (nothing in /etc, so SteamOS updates can't drop it). Just start it for this boot.
    actions.cmd(["systemctl", "start", "easyanticheat_eos.socket"],
                "start EAC's socket now (the service itself starts with a protected game)")
    if os.path.exists(OLD_RULE):
        actions.do(f"remove an old polkit rule ({OLD_RULE})", os.unlink, OLD_RULE)
    if actions.apply:
        st = status()
        if not st["standalone"] or not st["user_authorized"]:
            raise Error("Easy Anti-Cheat's service isn't fully installed; see the setup's output above and "
                        "/home/deck/.cache/com.epicgames.easyanticheat/service.log")
        log("Easy Anti-Cheat's service is installed; it starts by itself when a protected game launches")
        return st
    return status()


def uninstall(actions):
    if os.path.exists(SERVICE_BIN):
        actions.cmd([SERVICE_BIN, "uninstall", "standalone"], "uninstall Easy Anti-Cheat's standalone service")
    else:
        holder = {}
        actions.do(f"download Epic's EAC service setup from {SETUP_URL}",
                   lambda: holder.__setitem__("p", _fetch_setup()))
        actions.cmd([holder.get("p", "<downloaded setup>"), "uninstall", "standalone"],
                    "uninstall Easy Anti-Cheat's standalone service")
    actions.do("make sure Bazzite's modules are still mounted and systemd is up to date",
               mounts.after_sysext_refresh)


def start(actions):
    if not installed():
        raise Error("Easy Anti-Cheat's service isn't installed (`eacsteam anticheat install --apply`)")
    actions.cmd(["systemctl", "start", "easyanticheat_eos.socket"], "start EAC's socket")
