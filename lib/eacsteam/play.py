"""`eacsteam play`: what the Fortnite shortcut in Steam runs, as the desktop user.

Checks what Fortnite needs, then starts the Epic launcher minimized with Fortnite's launch
link. If something is missing it starts nothing, and leaves the reason in
$XDG_RUNTIME_DIR/eacsteam-play.json, where the Decky plugin picks it up when the shortcut
exits and shows how to fix it. Reads only; never needs root.
"""

import json
import os
import time

from . import eac, epic, mounts
from .common import STATE, Error, log, warn

RESULT = "eacsteam-play.json"


def result_path(uid=None):
    uid = os.getuid() if uid is None else uid
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}", RESULT)


def _last_checks():
    """Failing checks from the last SteamOS + EAC boot, or [] if state can't be read (not root)."""
    try:
        with open(os.path.join(STATE, "state.json")) as f:
            res = (json.load(f).get("last_check") or {}).get("results") or []
    except (OSError, ValueError):
        return []
    return [r["requirement"] for r in res if r.get("status") == "fail"]


def preflight():
    """None when Fortnite can start, else {code, message}."""
    if mounts.booted_entry() != "eac":
        return {"code": "not-eac", "message": "Fortnite only runs on SteamOS + EAC."}
    if not epic.status()["installed"]:
        return {"code": "no-launcher", "message": "The Epic Games Launcher isn't installed."}
    if not eac.installed():
        return {"code": "no-anticheat", "message": "Easy Anti-Cheat's service isn't installed."}
    # the authorized-users folder may not be readable as the user: only trust a clear no
    auth_dir = eac.AUTH_DIR
    if os.access(auth_dir, os.R_OK | os.X_OK) and not eac.user_authorized(os.getuid()):
        return {"code": "no-anticheat", "message": "Easy Anti-Cheat's service doesn't know this user yet."}
    if not epic.fortnite_dir():
        return {"code": "no-fortnite", "message": "Fortnite isn't installed yet: sign in to the Epic launcher "
                                                  "in Desktop Mode and install it there."}
    bad = _last_checks()
    if bad:
        return {"code": "checks-failed", "message": "Anti-cheat checks fail: " + ", ".join(bad) + "."}
    return None


def play():
    problem = preflight()
    out = {"time": int(time.time()), "ok": problem is None, **(problem or {})}
    try:
        with open(result_path(), "w") as f:
            json.dump(out, f)
    except OSError as e:
        warn(f"couldn't write {result_path()}: {e}")
    if problem:
        raise Error(problem["message"])
    p = epic.paths()
    log("starting the Epic launcher (minimized) with Fortnite")
    os.execv(p["wrapper"], [p["wrapper"], epic.START_MINIMIZED, epic.FORTNITE_URI])
