"""Update eacsteam (and its Decky plugin) from GitHub, atomically, with rollback.

Only code changes: STATE/app/releases/<version> gets the new code and
STATE/app/current is switched to it. Keys, enrolled certificates, kernels, the
boot menu and config are left as they are, so an update never needs anything
re-enrolled. Before switching, the new code must run (`--version`) and its
units are re-rendered; if anything fails the old release stays current.

Sources (HTTPS from GitHub; not signed, see docs):
  stable: the latest GitHub release of REPO (its source tarball)
  master: the tip of the master branch
"""

import json
import os
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request

from . import __version__, install
from .common import STATE, Actions, Error, esp_path, log, run, warn

REPO = "decky-slopware/eacsteam-boot"
UA = "eacsteam"
DECKY_PLUGINS = "/home/deck/homebrew/plugins"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=60)


def latest(channel="stable"):
    try:
        return _latest(channel)
    except urllib.error.HTTPError as e:
        if e.code == 404 and channel == "stable":
            raise Error("no eacsteam release is published yet; use --channel master")
        raise Error(f"GitHub answered {e.code}: {e.reason}")
    except (OSError, ValueError, KeyError) as e:
        raise Error(f"couldn't reach GitHub: {e}")


def _latest(channel):
    if channel == "master":
        with _get(f"https://api.github.com/repos/{REPO}/commits/master") as r:
            sha = json.load(r)["sha"]
        return {"version": f"master-{sha[:10]}", "tarball": f"https://codeload.github.com/{REPO}/tar.gz/{sha}",
                "plugin_zip": None}
    with _get(f"https://api.github.com/repos/{REPO}/releases/latest") as r:
        rel = json.load(r)
    zips = [a["browser_download_url"] for a in rel.get("assets", []) if a["name"].endswith("decky.zip")]
    return {"version": rel["tag_name"].lstrip("v"), "tarball": rel["tarball_url"],
            "plugin_zip": zips[0] if zips else None, "notes": rel.get("body", "")}


def releases():
    d = os.path.join(STATE, "app", "releases")
    cur = os.path.basename(os.path.realpath(os.path.join(STATE, "app", "current")))
    out = sorted((r for r in os.listdir(d) if not r.endswith(".tmp")),
                 key=lambda r: os.path.getmtime(os.path.join(d, r))) if os.path.isdir(d) else []
    return {"current": cur, "available": out}


def version_tuple(v):
    """'0.3.1' -> (0, 3, 1); anything that isn't a release number sorts lowest."""
    parts = v.lstrip("v").split("+")[0].split("-")[0].split(".")
    return tuple(int(x) for x in parts) if all(x.isdigit() for x in parts) else ()


def is_newer(latest_version, installed=__version__):
    if latest_version.startswith("master-"):
        return True  # a branch tip: no order, offer it unless it's what's installed
    return version_tuple(latest_version) > version_tuple(installed)


def check(channel="stable"):
    info = latest(channel)
    cur = releases()["current"]
    newer = info["version"] not in (__version__, cur) and is_newer(info["version"])
    return {"installed": __version__, "current_release": cur, **info, "update_available": newer}


def _safe_extract(tar, dest):
    for m in tar.getmembers():
        p = os.path.realpath(os.path.join(dest, m.name))
        if not p.startswith(os.path.realpath(dest) + os.sep) or m.isdev():
            raise Error(f"refusing suspicious archive member {m.name}")
    tar.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tar.extractall(dest)


def update(actions, channel="stable", force=False):
    info = check(channel)
    if not info["update_available"] and not force:
        log(f"eacsteam {info['installed']} is up to date ({channel})")
        return info
    version = info["version"]

    def do():
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            arc = os.path.join(tmp, "src.tar.gz")
            with _get(info["tarball"]) as r, open(arc, "wb") as f:
                shutil.copyfileobj(r, f)
            with tarfile.open(arc) as t:
                _safe_extract(t, os.path.join(tmp, "x"))
            tops = os.listdir(os.path.join(tmp, "x"))
            if len(tops) != 1:
                raise Error("unexpected archive layout")
            src = os.path.join(tmp, "x", tops[0])
            p = run(["/usr/bin/env", "python3", "-I", os.path.join(src, "bin", "eacsteam"), "--version"], check=False)
            if p.returncode != 0:
                raise Error(f"the new version doesn't start; staying on {__version__}: {p.stderr.strip()}")
            install.install_release(actions, src=src, version=version)
        _rerender_units()
        log(f"eacsteam is now {version} (previous release kept for `eacsteam update --undo`)")

    actions.do(f"update eacsteam {__version__} -> {version} from GitHub ({channel})", do)
    if info.get("plugin_zip") and os.path.isdir(os.path.join(DECKY_PLUGINS, "eacsteam")):
        actions.do("update the Decky plugin", update_plugin, info["plugin_zip"])
    return info


def rollback(actions):
    r = releases()
    others = [x for x in r["available"] if x != r["current"]]
    if not others:
        raise Error("no previous release to go back to")
    prev = others[-1]

    def do():
        cur = os.path.join(STATE, "app", "current")
        tmp = cur + ".tmp"
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(os.path.join("releases", prev), tmp)
        os.replace(tmp, cur)
        _rerender_units()

    actions.do(f"switch back from {r['current']} to {prev}", do)


def _rerender_units():
    """Units come from the current release's templates; refresh /etc if eacsteam is installed.
    (In-process: we hold the lock, so running `eacsteam repair` here would deadlock.)"""
    if not install.load_manifest().get("etc_files"):
        return
    try:
        install.install_etc(Actions(True), esp_path())
    except Error as e:
        warn(f"couldn't refresh the systemd units: {e} (run `sudo eacsteam repair --apply`)")


def update_plugin(url):
    """Swap the plugin directory atomically, then restart Decky's loader."""
    dest = os.path.join(DECKY_PLUGINS, "eacsteam")
    with tempfile.TemporaryDirectory(dir=DECKY_PLUGINS) as tmp:
        z = os.path.join(tmp, "p.zip")
        with _get(url) as r, open(z, "wb") as f:
            shutil.copyfileobj(r, f)
        import zipfile
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                p = os.path.realpath(os.path.join(tmp, "x", n))
                if not p.startswith(os.path.realpath(os.path.join(tmp, "x")) + os.sep):
                    raise Error(f"refusing suspicious zip member {n}")
            zf.extractall(os.path.join(tmp, "x"))
        new = os.path.join(tmp, "x", "eacsteam")
        with open(os.path.join(new, "plugin.json")) as f:
            if json.load(f).get("name") != "eacsteam":
                raise Error("that zip isn't the eacsteam plugin")
        st = os.stat(dest)
        for root, dirs, files in os.walk(new):
            for n in dirs + files:
                os.lchown(os.path.join(root, n), st.st_uid, st.st_gid)
        old = dest + ".old"
        shutil.rmtree(old, ignore_errors=True)
        os.replace(dest, old)
        os.replace(new, dest)
        shutil.rmtree(old, ignore_errors=True)
    # Restart the loader shortly, from outside the plugin's own process.
    p = run(["systemd-run", "--on-active=3", "--unit=eacsteam-decky-restart", "systemctl", "restart",
             "plugin_loader.service"], check=False)
    if p.returncode != 0:
        warn("restart Decky (or reboot) to load the new plugin")
