"""EAC boot only: make the vendor kernel's modules visible to stock SteamOS. Runs from
two units, both with ConditionKernelCommandLine=eacsteam.boot=eac: on SteamOS's own
boots and the Secure Boot SteamOS entry nothing here runs.

  eacsteam-eac-early.service  right after /home is mounted, before swap and
                              systemd-sysext (eac_boot_early)
  eacsteam-eac-boot.service   after systemd-sysext (eac_boot_setup)

SteamOS's rootfs is read-only and replaced by updates, so nothing is written there.
/usr/lib/modules gets a read-only overlay, the vendor tree from STATE on top of
SteamOS's own, gone at reboot. Mounted early (so udev and SteamOS's zram swap have
the modules), and again after systemd-sysext, whose merged /usr hides mounts made
before it.

Easy Anti-Cheat needs nothing from here: Epic's setup installs it as a sysext image.

Not done (unverified): offering the modules to systemd-sysext as an extension in
/run/extensions would survive a manual `systemd-sysext refresh`, but a mistake there
could stop SteamOS's other extensions (e.g. InputPlumber) from merging.
"""

import os

from . import artifacts
from .common import CMDLINE_MARKER, log, read_text, run, warn


def booted_entry():
    for a in (read_text("/proc/cmdline", "") or "").split():
        if a.startswith(CMDLINE_MARKER + "="):
            return a.split("=", 1)[1]
    return None


def _is_overlay_mounted(target):
    """True if eacsteam's own overlay is the top mount on target (not e.g. the
    systemd-sysext overlay on /usr, which is read-only)."""
    from .common import mountinfo
    top = None
    for m in mountinfo():
        if m["mountpoint"] == target:
            top = m   # later entries are stacked on top
    return bool(top and top["fstype"] == "overlay" and top["source"].startswith("eacsteam-"))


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
    # systemd-sysext's merged /usr hides the early mount: mount the vendor modules
    # again on top (a no-op when there was no merge).
    if mount_modules(os.uname().release):
        # load what SteamOS lists in modules-load.d now that the modules exist
        run(["systemctl", "restart", "--no-block", "systemd-modules-load.service"], check=False)
        _replay_devices()


# Writable overlays older eacsteam versions mounted on the EAC entry.
OLD_WRITABLE_DIRS = ("/usr/lib/systemd/system", "/usr/local/bin")


def unmount_writable():
    """Take writable /usr overlays from older versions off this boot. Needed before a
    sysext refresh: an overlay mounted on the old /usr stays on top of the new one and
    hides what the refresh merged."""
    for d in OLD_WRITABLE_DIRS:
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
