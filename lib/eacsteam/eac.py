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
"""

import os
import time

from . import epic, mounts
from .common import STATE, Error, load_state, log, run, save_state, warn

RULE = "/etc/polkit-1/rules.d/49-eacsteam-eac-install.rules"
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


def status():
    booted = mounts.booted_entry()
    return {
        "booted_eac": booted == "eac",
        "unit_dir_writable": mounts._is_overlay_mounted(UNIT_DIR),
        "units": [_unit_state(u) for u in eac_units()],
        "helpers": _added(BIN_DIR),
        "approval_window_open": window_open(),
        "approval_window_until": int(_rule_expiry()) if window_open() else None,
        "launcher_installed": epic.status()["installed"],
        "ready": bool(eac_units()) and all(_unit_state(u)["active"] == "active" for u in eac_units()),
    }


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
