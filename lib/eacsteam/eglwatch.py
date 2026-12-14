"""Game Mode only: keep the Epic launcher's window off screen during a Fortnite start.

The launcher "minimizes" itself when started for a launch link, but gamescope has no
minimized state and keeps showing the app's newest window, so Steam stays on the
launcher. The wrapper (egl.sh) starts this next to the launcher. It unmaps the launcher's
windows while Fortnite has a window or the launcher itself says it's hidden (its own log:
App.Window.ReadyStayedHidden). When the launcher reveals itself on purpose (sign-in, an
error) and Fortnite has no window yet, its windows are mapped again, so start problems
stay visible. Ends once no launcher process is left.
"""

import glob
import os
import subprocess
import time

LOG_DIR = os.path.expanduser("~/.local/share/com.epicgames.eglv2/logs")
# the launcher rewrites its command line ("EpicGamesLauncher -minimized ..."), but not its
# process name: the executable's name cut to 15 characters
LAUNCHER_COMM = "EpicGamesLaunch"
HIDDEN = ("App.Window.ReadyStayedHidden", "App.Startup.StartHiddenLinkActivation")
SHOWN = ("App.Window.ReadyRevealed", "DeepLink.HiddenStartRevealed", "App.Foreground.Presented")


def launcher_hidden(log_text):
    """True/False from the launcher's newest window event in its log, None if there's none."""
    state = None
    for line in log_text.splitlines():
        if any(k in line for k in HIDDEN):
            state = True
        elif any(k in line for k in SHOWN):
            state = False
    return state


def should_hide(fortnite_window, hidden):
    return bool(fortnite_window) or hidden is True


def _out(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return []


def launcher_pids(proc="/proc", uid=None):
    uid = os.getuid() if uid is None else uid
    out = []
    for p in os.listdir(proc):
        if not p.isdigit():
            continue
        try:
            if os.stat(os.path.join(proc, p)).st_uid != uid:
                continue
            with open(os.path.join(proc, p, "comm")) as f:
                if f.read().strip() == LAUNCHER_COMM:
                    out.append(p)
        except OSError:
            continue
    return out


def windows(pids):
    return sorted({w for p in pids for w in _out(["xdotool", "search", "--pid", p])})


def visible(wid):
    return "IsViewable" in " ".join(_out(["xwininfo", "-id", wid]))


def fortnite_window(exclude):
    found = set(_out(["xdotool", "search", "--onlyvisible", "--classname", "fortnite"])) | \
        set(_out(["xdotool", "search", "--onlyvisible", "--name", "^Fortnite"]))
    return bool(found - set(exclude))


def newest_log(since):
    logs = [f for f in glob.glob(os.path.join(LOG_DIR, "*.log")) if os.path.getmtime(f) >= since]
    return max(logs, key=os.path.getmtime) if logs else None


def watch(start_timeout=120, poll=1.0):
    started = time.time()
    seen = False
    unmapped = set()
    while True:
        pids = launcher_pids()
        if not pids:
            if seen or time.time() - started > start_timeout:
                return
            time.sleep(poll)
            continue
        seen = True
        log = newest_log(started - 5)
        try:
            text = open(log, errors="replace").read() if log else ""
        except OSError:
            text = ""
        wins = windows(pids)
        hide = should_hide(fortnite_window(wins), launcher_hidden(text))
        for w in wins:
            if hide and w not in unmapped and visible(w):
                subprocess.run(["xdotool", "windowunmap", w], capture_output=True)
                unmapped.add(w)
            elif not hide and w in unmapped:
                subprocess.run(["xdotool", "windowmap", w], capture_output=True)
                unmapped.discard(w)
        time.sleep(poll)
