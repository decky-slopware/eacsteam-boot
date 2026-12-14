"""Epic Games Launcher (EGL v2, AppImage) for the desktop user, plus Fortnite launch info.

Everything lands in the user's home, owned by them:
  ~/Applications/EpicGamesLauncher.AppImage     the launcher (updates itself in place)
  ~/.local/share/eacsteam/egl.sh                wrapper used by Steam shortcuts and the URL handler
  ~/.local/share/applications/eacsteam-epic-games-launcher.desktop
                                                registers com.epicgames.launcher:// links

The AppImage comes from Epic's own download URL over HTTPS. Epic doesn't publish
checksums, so it can't be pinned; eacsteam checks that it is an AppImage and
records the hash it got.

Easy Anti-Cheat's service isn't the launcher's job here: eacsteam installs it with
Epic's standalone setup (eac.py).
"""

import json
import os
import pwd
import shlex
import shutil
import time
import urllib.request

from .common import STATE, Error, atomic_write, log, run, sha256_file, warn

EGL_URL = ("https://launcher-public-service-prod06.ol.epicgames.com/launcher/api/installer/download/"
           "EpicGamesLauncher-x86_64.AppImage")
SCHEME = "com.epicgames.launcher"
FORTNITE_URI = f"{SCHEME}://apps/fn%3A4fe75bbc5a674f4f9b356b5c90567da5%3AFortnite?action=launch&silent=true"
DESKTOP_NAME = "eacsteam-epic-games-launcher.desktop"
# EGL v2's argument parser knows "minimized" (seen in its strings, with StartHidden* startup
# modes); the exact spelling it wants is unverified on a device.
START_MINIMIZED = "-minimized"
UA = "eacsteam"


def desktop_user():
    """The person using the device (deck on SteamOS), never root."""
    for env in ("EACSTEAM_USER", "SUDO_USER", "DECKY_USER"):
        name = os.environ.get(env)
        if name and name != "root":
            try:
                return pwd.getpwnam(name)
            except KeyError:
                pass
    for name in ("deck",):
        try:
            return pwd.getpwnam(name)
        except KeyError:
            pass
    try:
        return pwd.getpwuid(1000)
    except KeyError:
        raise Error("can't tell which user the launcher is for; set EACSTEAM_USER")


def paths(user=None):
    u = user or desktop_user()
    h = u.pw_dir
    return {
        "user": u.pw_name, "home": h,
        "appimage": os.path.join(h, "Applications", "EpicGamesLauncher.AppImage"),
        "wrapper": os.path.join(h, ".local", "share", "eacsteam", "egl.sh"),
        "tmp": os.path.join(h, ".cache", "eacsteam-egl-tmp"),
        "desktop": os.path.join(h, ".local", "share", "applications", DESKTOP_NAME),
        "meta": os.path.join(h, ".local", "share", "eacsteam", "egl.json"),
        "secrets_dbus": os.path.join(h, ".local", "share", "dbus-1", "services", "org.freedesktop.secrets.service"),
    }


def _chown(path, u):
    os.chown(path, u.pw_uid, u.pw_gid)


def _mkdirs(path, u):
    """Create parents owned by the user (not root), as they would have."""
    missing = []
    d = path
    while not os.path.isdir(d):
        missing.append(d)
        d = os.path.dirname(d)
    for d in reversed(missing):
        os.mkdir(d, 0o755)
        _chown(d, u)


def status():
    p = paths()
    meta = {}
    try:
        with open(p["meta"]) as f:
            meta = json.load(f)
    except (OSError, ValueError):
        pass
    return {
        "installed": os.path.exists(p["appimage"]),
        "wrapper": os.path.exists(p["wrapper"]),
        "url_handler": os.path.exists(p["desktop"]),
        "appimage": p["appimage"], "wrapper_path": p["wrapper"],
        "fortnite_uri": FORTNITE_URI,
        "downloaded": meta.get("time"), "sha256": meta.get("sha256"), "source": meta.get("final_url"),
        "fuse": bool(shutil.which("fusermount") or shutil.which("fusermount3")),
        "shortcuts": shortcut_specs(p),
        "fortnite_dir": fortnite_dir(p),
    }


def fortnite_dir(p=None):
    """Where Fortnite is installed, or None. Guesswork: looks for a FortniteGame folder
    a few levels under ~/Games (the launcher's default library) and ~/."""
    p = p or paths()
    for root, depth in ((os.path.join(p["home"], "Games"), 4), (p["home"], 2)):
        if not os.path.isdir(root):
            continue
        base = root.count(os.sep)
        for d, subdirs, _ in os.walk(root):
            if "FortniteGame" in subdirs:
                return d
            if d.count(os.sep) - base >= depth:
                subdirs[:] = []
            else:
                subdirs[:] = [s for s in subdirs if not s.startswith(".") and s != "steamapps"]
    return None


def shortcut_specs(p=None):
    """What the Decky frontend passes to SteamClient.Apps.AddShortcut."""
    p = p or paths()
    # Fortnite only: the launcher needs Desktop Mode to sign in, and is in its app menu there.
    # The shortcut runs `eacsteam play`, which checks the setup before starting anything.
    return [
        {"name": "Fortnite", "exe": os.path.join(STATE, "bin", "eacsteam"), "start_dir": p["home"],
         "launch_options": "play"},
    ]


def _download(dst, u):
    req = urllib.request.Request(EGL_URL, headers={"User-Agent": UA})
    tmp = dst + ".part"
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as out:
        final = r.geturl()
        shutil.copyfileobj(r, out, 1 << 20)
    with open(tmp, "rb") as f:
        head = f.read(16)
    # ELF with the AppImage type-2 magic ("AI\x02" at offset 8).
    if head[:4] != b"\x7fELF" or head[8:11] != b"AI\x02":
        os.unlink(tmp)
        raise Error("the download isn't an AppImage; nothing was changed")
    os.chmod(tmp, 0o755)
    _chown(tmp, u)
    os.replace(tmp, dst)
    return final


SECRET_SERVICE_BINS = ("ksecretd", "kwalletd6", "kwalletd5")


def wrapper_script(p):
    tmp, app = shlex.quote(p["tmp"]), shlex.quote(p["appimage"])
    bins = " ".join(SECRET_SERVICE_BINS)
    watch = shlex.quote(os.path.join(STATE, "bin", "eacsteam"))
    return f"""#!/bin/bash
# Written by eacsteam. Starts the Epic Games Launcher AppImage.
# TMPDIR is on the same filesystem as the AppImage so its self-updater can replace it.
mkdir -p {tmp}
export TMPDIR={tmp}
APP={app}
if ! command -v fusermount >/dev/null 2>&1 && ! command -v fusermount3 >/dev/null 2>&1; then
  export APPIMAGE_EXTRACT_AND_RUN=1
fi
# The launcher keeps its sign-in in the Secret Service (KWallet). Desktop Mode runs KWallet,
# Game Mode doesn't: start it for as long as any launcher process runs, then stop it.
wallet=
if ! busctl --user status org.freedesktop.secrets >/dev/null 2>&1; then
  for d in {bins}; do
    if command -v "$d" >/dev/null 2>&1; then
      "$d" >/dev/null 2>&1 &
      wallet=$!
      for _ in $(seq 30); do busctl --user status org.freedesktop.secrets >/dev/null 2>&1 && break; sleep 0.1; done
      break
    fi
  done
fi
# Game Mode can't minimize: keep the launcher's window off screen while it's meant to be hidden
if [ "$XDG_CURRENT_DESKTOP" = gamescope ] && [ -x {watch} ]; then
  {watch} egl-watch >/dev/null 2>&1 &
fi
"$APP" "$@"
rc=$?
if [ -n "$wallet" ]; then
  # the launcher relaunches itself (self-updates, second instances): keep the wallet until
  # no launcher process is left
  # by process name: the launcher rewrites its command line
  while pgrep -u "$(id -u)" -x EpicGamesLaunch >/dev/null 2>&1; do sleep 2; done
  kill "$wallet" 2>/dev/null
fi
exit $rc
"""


def desktop_entry(p):
    return f"""[Desktop Entry]
Type=Application
Name=Epic Games Launcher
Comment=Installed by eacsteam
Exec={p['wrapper']} %u
Icon=applications-games
Terminal=false
Categories=Game;
MimeType=x-scheme-handler/{SCHEME};
"""


def install(actions, update=False):
    u = desktop_user()
    p = paths(u)
    if os.path.exists(p["appimage"]) and not update:
        log(f"Epic Games Launcher already at {p['appimage']} (it updates itself)")
    else:
        def fetch():
            _mkdirs(os.path.dirname(p["appimage"]), u)
            final = _download(p["appimage"], u)
            _mkdirs(os.path.dirname(p["meta"]), u)
            atomic_write(p["meta"], json.dumps({"time": int(time.time()), "final_url": final,
                                                "sha256": sha256_file(p["appimage"])}) + "\n")
            _chown(p["meta"], u)
        actions.do(f"download the Epic Games Launcher from epicgames.com to {p['appimage']}", fetch)

    def write_files():
        _mkdirs(os.path.dirname(p["wrapper"]), u)
        atomic_write(p["wrapper"], wrapper_script(p), mode=0o755)
        _chown(p["wrapper"], u)
        # older versions started KWallet for the whole session through this file
        try:
            with open(p["secrets_dbus"]) as f:
                if "Written by eacsteam" in f.read():
                    os.unlink(p["secrets_dbus"])
        except OSError:
            pass
        _mkdirs(os.path.dirname(p["desktop"]), u)
        atomic_write(p["desktop"], desktop_entry(p))
        _chown(p["desktop"], u)
        env = {"HOME": p["home"], "PATH": "/usr/local/bin:/usr/bin:/bin"}
        runuser = shutil.which("runuser")
        if not runuser:
            warn("runuser is missing; open the launcher once from the desktop to register its links")
            return
        run([runuser, "-u", u.pw_name, "--", "xdg-mime", "default", DESKTOP_NAME,
             f"x-scheme-handler/{SCHEME}"], check=False, env=env)
        run([runuser, "-u", u.pw_name, "--", "update-desktop-database",
             os.path.dirname(p["desktop"])], check=False, env=env)
    actions.do(f"write the launcher wrapper ({p['wrapper']}) and register {SCHEME}:// links for {u.pw_name}",
               write_files)


def uninstall(actions, keep_appimage=False):
    p = paths()
    for key in ("desktop", "wrapper", "meta", "secrets_dbus") + (() if keep_appimage else ("appimage",)):
        if os.path.exists(p[key]):
            if key == "secrets_dbus" and "Written by eacsteam" not in open(p[key]).read():
                continue  # not ours
            actions.do(f"remove {p[key]}", os.unlink, p[key])
    log("Epic's game files and login (~/.config/com.epicgames.eglv2, ~/Games) are left alone")
