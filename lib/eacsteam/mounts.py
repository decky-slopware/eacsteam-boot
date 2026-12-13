"""EAC boot only: make the vendor kernel's modules visible and the directories
EAC's installer writes to writable. Runs from two units, both with
ConditionKernelCommandLine=eacsteam.boot=eac: on SteamOS's own boots and the
Secure Boot SteamOS entry nothing here runs.

  eacsteam-eac-early.service  right after /home is mounted, before swap and
                              systemd-sysext: vendor modules (eac_boot_early)
  eacsteam-eac-boot.service   after systemd-sysext: writable dirs, EAC's units
                              (eac_boot_setup)

SteamOS's rootfs is read-only and replaced by updates, so nothing is written
there. Instead (everything vanishes at reboot):

  /usr/lib/modules         read-only overlay: the vendor tree from STATE on top of
                           SteamOS's own. Mounted early (so udev and SteamOS's zram
                           swap have the modules), and again after systemd-sysext,
                           whose merged /usr hides mounts made before it.
  /usr/lib/systemd/system  overlays with their upper dirs in STATE (EAC installs
  /usr/local/bin           its service here; error 4 if it can't), mounted after
                           the merge so they stay on top.

Not done (unverified): offering the modules to systemd-sysext as an extension in
/run/extensions would survive a manual `systemd-sysext refresh`, but a mistake there
could stop SteamOS's other extensions (e.g. InputPlumber) from merging.

Upper directories may only ADD files: before each mount, anything in an upper
dir that would hide a file SteamOS ships (after an update, say) is moved to a
quarantine directory, never deleted.
"""

import os
import shutil
import time

from . import artifacts
from .common import (STATE, CMDLINE_MARKER, Error, load_config, load_state, log, read_text,
                     run, save_state, warn)


def booted_entry():
    for a in (read_text("/proc/cmdline", "") or "").split():
        if a.startswith(CMDLINE_MARKER + "="):
            return a.split("=", 1)[1]
    return None


def _escape(path):
    return path.strip("/").replace("/", "-")


def overlay_dirs(target):
    base = os.path.join(STATE, "overlay", _escape(target))
    return os.path.join(base, "upper"), os.path.join(base, "work"), os.path.join(base, "quarantine")


def _is_overlay_mounted(target):
    """True if eacsteam's own overlay is the top mount on target (not e.g. the
    systemd-sysext overlay on /usr, which is read-only)."""
    from .common import mountinfo
    top = None
    for m in mountinfo():
        if m["mountpoint"] == target:
            top = m   # later entries are stacked on top
    return bool(top and top["fstype"] == "overlay" and top["source"].startswith("eacsteam-"))


def _prune_upper(upper, lower, quarantine):
    """Move anything that would shadow a SteamOS file (or whiteouts) out of upper."""
    moved = []
    for dirpath, dirnames, filenames in os.walk(upper):
        rel = os.path.relpath(dirpath, upper)
        for name in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
            p = os.path.join(dirpath, name)
            r = os.path.normpath(os.path.join(rel, name))
            st = os.lstat(p)
            whiteout = (st.st_mode & 0o170000) == 0o020000 and st.st_rdev == 0
            if whiteout or os.path.lexists(os.path.join(lower, r)):
                dst = os.path.join(quarantine, time.strftime("%Y%m%d-%H%M%S"), r)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(p, dst)
                moved.append(r)
    if moved:
        warn(f"kept SteamOS's own files visible; moved shadowing copies to {quarantine}: {', '.join(moved)}")
    return moved


def mount_modules(kver, target="/usr/lib/modules"):
    if os.path.isdir(os.path.join(target, kver)):
        log(f"{target}/{kver} already present")
        return True
    k = artifacts.kernel_by_release(kver)
    if not k:
        warn(f"no eacsteam kernel matches the running {kver}; modules unavailable")
        return False
    lower = os.path.join(artifacts.kernel_dir(k["id"]), "root", "usr", "lib", "modules")
    run(["mount", "-t", "overlay", "eacsteam-modules", "-o", f"ro,lowerdir={lower}:{target}", target])
    log(f"vendor modules for {kver} mounted over {target}")
    return True


def mount_writable(target):
    if not os.path.isdir(target):
        warn(f"{target} doesn't exist on this SteamOS image; can't make it writable")
        return False
    # Always overlay, whatever the mount flags say: SteamOS's rootfs is a btrfs
    # read-only snapshot under a systemd-sysext overlay, and either can look
    # "rw" in mountinfo. Files written there would also vanish on the next A/B
    # update; the upper dir in STATE survives.
    if _is_overlay_mounted(target):
        log(f"{target} is already writable (eacsteam overlay)")
        return True
    upper, work, quarantine = overlay_dirs(target)
    os.makedirs(upper, mode=0o755, exist_ok=True)
    os.makedirs(work, mode=0o700, exist_ok=True)
    _prune_upper(upper, target, quarantine)
    run(["mount", "-t", "overlay", "eacsteam-" + _escape(target), "-o",
         f"lowerdir={target},upperdir={upper},workdir={work}", target])
    log(f"{target} is writable for this boot (changes kept in {upper})")
    return True


def _replay_devices():
    # Coldplug ran before the modules were visible: replay device events so drivers
    # bind now. No `udevadm settle`: this runs before sysinit.target, and udev events
    # can wait on units ordered after it (settle only ever hit its timeout).
    run(["udevadm", "trigger", "--type=subsystems", "--action=add"], check=False)
    run(["udevadm", "trigger", "--type=devices", "--action=add"], check=False)


# Modules whose /dev nodes userspace opens directly (InputPlumber and Steam Input create
# virtual gamepads through uinput/uhid). Neptune builds them in; Fedora kernels build them
# as modules, and their static nodes were never created (see _static_nodes).
DEVNODE_MODULES = ("uinput", "uhid")


def _static_nodes():
    # kmod-static-nodes.service ran before the vendor modules were visible, so /dev has no
    # nodes like /dev/uinput, /dev/uhid, /dev/fuse (opening such a node is what autoloads its
    # module). Redo what kmod-static-nodes + systemd-tmpfiles-setup-dev do, for this kernel.
    os.makedirs("/run/tmpfiles.d", exist_ok=True)
    run(["kmod", "static-nodes", "--format=tmpfiles",
         "--output=/run/tmpfiles.d/static-nodes.conf"], check=False)
    run(["systemd-tmpfiles", "--prefix=/dev", "--create", "--boot"], check=False)
    run(["modprobe", "-a", *DEVNODE_MODULES], check=False)


def eac_boot_early():
    if booted_entry() != "eac":
        log("not the EAC entry; nothing to do")
        return
    if mount_modules(os.uname().release):
        _static_nodes()
        _replay_devices()


def eac_boot_setup():
    if booted_entry() != "eac":
        log("not the EAC entry; nothing to do")
        return
    cfg = load_config()
    kver = os.uname().release
    # systemd-sysext's merged /usr hides the early mount: mount the vendor modules
    # again on top (a no-op when there was no merge).
    have_modules = mount_modules(kver)
    for d in cfg["WRITABLE_DIRS"].split():
        try:
            mount_writable(d)
        except Error as e:
            warn(str(e))
    if have_modules:
        # Load what SteamOS lists in modules-load.d now that the modules exist.
        run(["systemctl", "restart", "--no-block", "systemd-modules-load.service"], check=False)
        _replay_devices()
    # Units EAC installed into the writable unit directory weren't visible when
    # systemd started: load them, and start the ones that are enabled.
    run(["systemctl", "daemon-reload"], check=False)
    manage_added_units()


OLD_WRITABLE_DIRS = ("/usr/lib/systemd/system", "/usr/local/bin")


def unmount_writable():
    """Take eacsteam's writable /usr overlays off this boot (their changes stay in STATE).
    Needed before a sysext refresh: an overlay mounted on the old /usr stays on top of the
    new one and hides what the refresh merged."""
    cfg = load_config()
    for d in sorted(set(OLD_WRITABLE_DIRS) | set(cfg["WRITABLE_DIRS"].split())):
        while _is_overlay_mounted(d):
            r = run(["umount", d], check=False)
            if r.returncode != 0:
                warn(f"couldn't unmount eacsteam's overlay on {d}: {(r.stderr or '').strip()}")
                break
            log(f"took eacsteam's writable overlay off {d}")


def after_sysext_refresh():
    """After something ran `systemd-sysext refresh` on the EAC entry: make sure the vendor
    modules are still visible, and that systemd sees the merged units."""
    if booted_entry() == "eac":
        mount_modules(os.uname().release)
    run(["systemctl", "daemon-reload"], check=False)


def manage_added_units():
    """Start units EAC installed (they live in our overlay's upper dir), and keep
    them enabled: their enable symlinks sit in /etc, which a SteamOS update may
    drop, so eacsteam remembers what was enabled and re-enables it."""
    upper, _, _ = overlay_dirs("/usr/lib/systemd/system")
    if not os.path.isdir(upper):
        return []
    st = load_state()
    remembered = set(st.get("eac_units_enabled", []))
    started = []
    for f in sorted(os.listdir(upper)):
        if not f.endswith((".service", ".socket", ".timer", ".path")):
            continue
        state = run(["systemctl", "is-enabled", f], check=False).stdout.strip()
        if state == "enabled":
            remembered.add(f)
        elif f in remembered and state in ("disabled", ""):
            run(["systemctl", "enable", f], check=False)
            log(f"re-enabled {f} (its enable link was lost, probably by a SteamOS update)")
        else:
            continue
        run(["systemctl", "start", "--no-block", f], check=False)
        log(f"started {f}")
        started.append(f)
    remembered &= set(os.listdir(upper))
    if sorted(remembered) != st.get("eac_units_enabled"):
        st["eac_units_enabled"] = sorted(remembered)
        save_state(st)
    return started
