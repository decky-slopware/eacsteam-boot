"""Install and manage Easy Anti-Cheat (EAC Linux v2) as a built-in step.

How EAC gets installed: the Epic launcher's anti-cheat bootstrapper runs the
installer that ships with the game, at the first game start, elevated with
pkexec. It writes a systemd unit and helpers into /usr/lib/systemd/system and
/usr/local/bin, which are writable only on the EAC entry (eacsteam's overlays).
In Game Mode pkexec has no password agent, and the deck user often has no
password at all, so that elevation fails ("ElevationDeclined").

eacsteam's `eac install`:
  1. requires the EAC entry (overlays mounted);
  2. opens a short approval window: a polkit rule that lets the desktop user's
     pkexec through without a prompt. The rule carries its own expiry time, so
     it stops working at the deadline even if nothing removes it; a timer also
     deletes it, and the watcher deletes it as soon as EAC's service appears;
  3. starts Fortnite through the launcher (the bootstrapper then installs EAC);
  4. a watcher waits for EAC's unit, closes the window, enables and starts it,
     and eacsteam keeps it enabled across SteamOS updates (mounts.manage_added_units).

The installer's file names aren't known in advance (they ship with the game),
so eacsteam recognises EAC by what appears in the overlay upper directories.

Standalone install (the default since Epic documented it; also what a Flatpak
launcher needs): eacsteam downloads Epic's service setup and runs
`easyanticheat_eos_setup install standalone --uid=<user>` as root. No launcher,
no game, no polkit window. On SteamOS (ID=steamos, read-only /usr) the setup
builds a systemd-sysext image, /var/lib/extensions/easyanticheat_eos.raw
(extension-release ID=_any, so it survives SteamOS version changes), holding
/usr/local/bin/easyanticheat_eos and the units easyanticheat_eos.{socket,service}
(socket-activated; the service only runs while a protected game does). Users
are authorized by files in /var/lib/easyanticheat_eos/authorizedusers/<uid>.
The setup runs `systemd-sysext refresh`, which re-mounts /usr: an overlay mounted on
the old /usr stays on top and hides the new units (seen on the device: socket "not
found"), so eacsteam takes its writable /usr overlays off first (they're off by
default now) and checks its modules overlay afterwards. The socket is static,
pulled in by a sockets.target.d drop-in inside the image.
Revert: `easyanticheat_eos uninstall standalone`. Facts from the setup's own
help text and strings (2026-12-13); not yet run on a device.
"""

import os
import time

from . import epic, mounts
from .common import STATE, Error, load_state, log, run, save_state, warn

RULE = "/etc/polkit-1/rules.d/49-eacsteam-eac-install.rules"
SETUP_URL = "https://modules-cdn.eac-prod.on.epicgames.com/service/linux_x64/easyanticheat_eos_setup"
SYSEXT_IMAGE = "/var/lib/extensions/easyanticheat_eos.raw"
SERVICE_BIN = "/usr/local/bin/easyanticheat_eos"
STANDALONE_UNITS = ("easyanticheat_eos.socket", "easyanticheat_eos.service")
AUTH_DIR = "/var/lib/easyanticheat_eos/authorizedusers"
UNIT_DIR = "/usr/lib/systemd/system"
BIN_DIR = "/usr/local/bin"
WINDOW_MIN = 15


def _added(target):
    upper, _, _ = mounts.overlay_dirs(target)
    if not os.path.isdir(upper):
        return []
    return sorted(os.path.relpath(os.path.join(r, f), upper) for r, _, fs in os.walk(upper) for f in fs)


def eac_units():
    """Units EAC added (anything new in the unit overlay that looks like EAC)."""
    return [u for u in _added(UNIT_DIR)
            if u.endswith(".service") and ("anticheat" in u.lower() or u.lower().startswith(("eac", "easyanti")))]


def _unit_state(u):
    en = run(["systemctl", "is-enabled", u], check=False).stdout.strip()
    ac = run(["systemctl", "is-active", u], check=False).stdout.strip()
    return {"unit": u, "enabled": en, "active": ac}


def window_open():
    return os.path.exists(RULE) and _rule_expiry() > time.time()


def _rule_expiry():
    try:
        with open(RULE) as f:
            for line in f:
                if line.startswith("// expires-ms:"):
                    return int(line.split(":", 1)[1]) / 1000
    except (OSError, ValueError):
        pass
    return 0


def standalone_installed():
    return os.path.exists(SYSEXT_IMAGE) or os.path.exists(SERVICE_BIN) and \
        os.path.exists(os.path.join(UNIT_DIR, "easyanticheat_eos.socket"))


def status():
    booted = mounts.booted_entry()
    uid = epic.desktop_user().pw_uid
    standalone = standalone_installed()
    units = [_unit_state(u) for u in eac_units()]
    if standalone:
        units = [_unit_state(u) for u in STANDALONE_UNITS] + [u for u in units if u["unit"] not in STANDALONE_UNITS]
    sock = _unit_state("easyanticheat_eos.socket") if standalone else None
    return {
        "booted_eac": booted == "eac",
        "unit_dir_writable": mounts._is_overlay_mounted(UNIT_DIR),
        "units": units,
        "standalone": standalone,
        "sysext_image": os.path.exists(SYSEXT_IMAGE),
        "user_authorized": os.path.exists(os.path.join(AUTH_DIR, str(uid))),
        "helpers": _added(BIN_DIR),
        "approval_window_open": window_open(),
        "approval_window_until": int(_rule_expiry()) if window_open() else None,
        "launcher_installed": epic.status()["installed"],
        "ready": (bool(sock) and sock["active"] == "active" and os.path.exists(os.path.join(AUTH_DIR, str(uid))))
                 or (bool(eac_units()) and all(_unit_state(u)["active"] == "active" for u in eac_units())),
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


def install_standalone(actions):
    """Epic's documented standalone install: the service for every game, no launcher needed."""
    uid = epic.desktop_user().pw_uid
    if standalone_installed() and os.path.exists(os.path.join(AUTH_DIR, str(uid))):
        log("Easy Anti-Cheat's service is already installed (standalone) and the user is authorized")
        return status()
    holder = {}
    actions.do(f"download Epic's EAC service setup from {SETUP_URL}",
               lambda: holder.__setitem__("p", _fetch_setup()))
    setup = holder.get("p", "<downloaded setup>")
    if mounts.booted_entry() == "eac":
        actions.do("take eacsteam's writable /usr overlays off this boot, if mounted (they would hide "
                   "the units the setup merges)", mounts.unmount_writable)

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
    if actions.apply:
        st = status()
        if not st["standalone"] or not st["user_authorized"]:
            raise Error("Easy Anti-Cheat's service isn't fully installed; see the setup's output above and "
                        "/home/deck/.cache/com.epicgames.easyanticheat/service.log")
        log("Easy Anti-Cheat's service is installed; it starts by itself when a protected game launches")
        return st
    return status()


def uninstall_standalone(actions):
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


def rule_text(user, expires_ms):
    return f"""// Written by eacsteam (`eacsteam eac install`). Temporary: lets {user} run pkexec
// without a password so the Epic launcher can install Easy Anti-Cheat in Game Mode.
// It stops applying at the time below even if this file is never removed.
// expires-ms:{expires_ms}
polkit.addRule(function(action, subject) {{
    if (action.id == "org.freedesktop.policykit.exec" && subject.user == "{user}" &&
        subject.local && subject.active && Date.now() < {expires_ms}) {{
        polkit.log("eacsteam: allowing pkexec " + action.lookup("program") + " for the EAC install");
        return polkit.Result.YES;
    }}
}});
"""


def open_window(actions, minutes=WINDOW_MIN):
    user = epic.desktop_user().pw_name
    expires = int((time.time() + minutes * 60) * 1000)

    def write():
        os.makedirs(os.path.dirname(RULE), exist_ok=True)
        tmp = RULE + ".tmp"
        with open(tmp, "w") as f:
            f.write(rule_text(user, expires))
        os.chmod(tmp, 0o644)
        os.replace(tmp, RULE)
        # Belt and braces: delete it at the deadline too.
        run(["systemd-run", f"--on-active={minutes * 60 + 5}", "--unit=eacsteam-eac-window-close",
             "--collect", "/bin/rm", "-f", RULE], check=False)
        st = load_state()
        st["eac_window_until"] = expires // 1000
        save_state(st)

    actions.do(f"allow {user}'s pkexec without a password for {minutes} minutes (polkit rule {RULE}, "
               "self-expiring), so the launcher can install Easy Anti-Cheat", write)


def close_window(actions=None):
    if os.path.exists(RULE):
        if actions:
            actions.do(f"remove {RULE}", os.unlink, RULE)
        else:
            os.unlink(RULE)
            log("closed the EAC approval window")


def launch_fortnite(actions):
    """Start Fortnite through the launcher in the user's session (best effort)."""
    p = epic.paths()
    u = epic.desktop_user()
    cmd = ["systemd-run", f"--machine={u.pw_name}@.host", "--user", "--collect", "--unit=eacsteam-fortnite",
           p["wrapper"], epic.FORTNITE_URI]
    actions.cmd(cmd, "start Fortnite through the Epic launcher (it installs Easy Anti-Cheat on first start)")


def install(actions, minutes=WINDOW_MIN, launch=True, watch=True):
    if mounts.booted_entry() != "eac":
        raise Error("Easy Anti-Cheat can only be installed while running the EAC entry: "
                    "restart into it (`sudo eacsteam boot eac --reboot`) and run this again")
    if not mounts._is_overlay_mounted(UNIT_DIR):
        raise Error(f"{UNIT_DIR} isn't writable on this boot (eacsteam-eac-boot.service didn't run?); "
                    "check `systemctl status eacsteam-eac-boot`")
    if not epic.status()["installed"]:
        epic.install(actions)
    if eac_units():
        log(f"Easy Anti-Cheat is already installed ({', '.join(eac_units())})")
        if actions.apply:
            mounts.manage_added_units()
        return status()
    open_window(actions, minutes)
    if watch:
        actions.cmd(["systemd-run", "--unit=eacsteam-eac-watch", "--collect", os.path.join(STATE, "bin", "eacsteam"),
                     "eac", "wait", "--timeout", str(minutes * 60)],
                    "watch for Easy Anti-Cheat's service, then close the window and enable it")
    if launch and game_mode_running():
        log("Game Mode is running: apps started from here stay invisible there, so start Fortnite "
            "from Steam now (Decky plugin: 'Add launcher and Fortnite to Steam')")
    elif launch:
        launch_fortnite(actions)
    if actions.apply:
        print(f"\nNow sign in to the Epic launcher if asked, and start Fortnite (installing it first if needed).\n"
              f"Easy Anti-Cheat installs without a password prompt for the next {minutes} minutes.")
    return status()


def game_mode_running():
    """gamescope only shows windows of apps Steam started."""
    return run(["pgrep", "-x", "gamescope-wl"], check=False).returncode == 0 or \
        run(["pgrep", "-x", "gamescope"], check=False).returncode == 0


def wait(timeout=WINDOW_MIN * 60):
    """Wait for EAC's unit to appear; then close the window and enable/start it."""
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            if eac_units():
                time.sleep(5)  # let the installer finish writing
                run(["systemctl", "daemon-reload"], check=False)
                close_window()
                started = mounts.manage_added_units()
                for u in eac_units():
                    if u not in started:
                        run(["systemctl", "enable", "--now", u], check=False)
                log(f"Easy Anti-Cheat installed: {', '.join(eac_units())}")
                return True
            time.sleep(3)
        warn("no Easy Anti-Cheat service appeared before the window closed; run `eacsteam eac install` again")
        return False
    finally:
        close_window()


def start(actions):
    if mounts.booted_entry() != "eac":
        raise Error("EAC's service only runs on the EAC entry")
    for u in eac_units():
        actions.cmd(["systemctl", "enable", "--now", u], f"enable and start {u}")
