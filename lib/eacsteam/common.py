"""Shared helpers: paths, config, logging, safe file writes, running commands.

Safety rules that every module follows (see docs/design.md):
  * eacsteam writes only to paths it owns: STATE (/home/.eacsteam),
    <ESP>/EFI/eacsteam, and its own units/config under /etc.
  * Nothing that changes the system runs unless `apply` is true. Without it,
    every action is printed and skipped (dry run).
  * Files are written through a temporary file, fsync and rename, so an
    interruption leaves either the old or the new file, never half of one.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile

STATE = os.environ.get("EACSTEAM_STATE", "/home/.eacsteam")
ESP_DIRNAME = "eacsteam"            # <ESP>/EFI/eacsteam
BOOT_LABEL = "SteamOS EAC"          # firmware boot entry name
ESP_BOOT_REL = f"/EFI/{ESP_DIRNAME}"  # the same folder as grub sees it on the ESP
# Never let eacsteam's writes leave less than this free on the ESP (Valve's updates and
# the firmware need room too).
ESP_MIN_FREE = 32 << 20
CMDLINE_MARKER = "eacsteam.boot"    # eacsteam.boot=eac | eacsteam.boot=sb
LIB_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(os.path.dirname(LIB_DIR))

DEFAULT_CONFIG = {
    # Which entry the eacsteam grub menu boots when nothing else was requested.
    "DEFAULT_ENTRY": "eac",          # eac | sb
    # grub menu timeout in seconds (the Decky plugin / `eacsteam boot` skip it).
    "TIMEOUT": "0",
    # Offer "SteamOS (Valve kernel, Secure Boot)": a copy of Valve's kernel
    # signed with your own db key. Needs `eacsteam sb create-keys` + enrollment.
    # Which Secure Boot keys the wizard uses. factory: keep the vendor's keys (their
    # Microsoft UEFI CA trusts Fedora's shim); only the kernel vendor's MOK is added,
    # and the stock entry needs Secure Boot off. owner: enroll your own keys too (db,
    # KEK, PK), so Valve's kernel can be signed and boot with Secure Boot on.
    # auto: factory when it works (MOK-trusted kernel, Microsoft UEFI CA in db, own
    # key not enrolled), else owner. Switching factory -> owner later is supported.
    "SB_KEYS": "auto",
    # Owner keys: also keep the firmware vendor's own certs (ASUS's db and KEK certs).
    "SB_KEEP_VENDOR_CERTS": "yes",
    "SB_ENTRY": "no",                # yes: also a Secure Boot entry for Valve's kernel (writes a
                                     # ~15 MB signed copy to the ESP after each SteamOS update)
    # LSMs for the EAC kernel. Must contain bpf. Arch/SteamOS default + bpf.
    "LSM": "landlock,lockdown,yama,integrity,bpf",
    # Modules put into the small initrd add-on, needed before /home is mounted
    # (SteamOS mounts /etc as overlayfs inside the initramfs; /esp is vfat).
    "EARLY_MODULES": "overlay vfat fat nls_cp437 nls_iso8859_1 nls_ascii nls_utf8 "
                     "nvme nvme_core ext4 btrfs zram loop",
    # Universal Blue kmods to include with Bazzite kernels.
    "BAZZITE_EXTRA_KMODS": "xone xpadneo v4l2loopback vhba",
    # Extra kernel arguments for the EAC entry only (after the required ones).
    "EXTRA_EAC_ARGS": "",
}


class Error(Exception):
    """A problem the user should read; printed without a traceback."""


# --- output -------------------------------------------------------------------

_quiet = False


def set_quiet(q):
    global _quiet
    _quiet = q


def log(msg):
    if not _quiet:
        print(f"eacsteam: {msg}", file=sys.stderr)


def warn(msg):
    print(f"eacsteam: WARNING: {msg}", file=sys.stderr)


def step(msg):
    if not _quiet:
        print(f"\n==> {msg}", file=sys.stderr)


# --- config / state -------------------------------------------------------------


def config_path():
    return os.path.join(STATE, "eacsteam.conf")


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    path = config_path()
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                cfg[k.strip()] = v
    return cfg


def save_config_value(key, value):
    path = config_path()
    lines = []
    if os.path.exists(path):
        with open(path) as f:
            lines = f.read().splitlines()
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key:
            out.append(f'{key}="{value}"')
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f'{key}="{value}"')
    atomic_write(path, "\n".join(out) + "\n")


def state_file():
    return os.path.join(STATE, "state.json")


def load_state():
    try:
        with open(state_file()) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(st):
    atomic_write(state_file(), json.dumps(st, indent=2, sort_keys=True) + "\n")


# --- files ----------------------------------------------------------------------


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass  # vfat: directory fsync isn't supported everywhere; best effort


def atomic_write(path, data, mode=0o644):
    if isinstance(data, str):
        data = data.encode()
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        _fsync_dir(d)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def atomic_copy(src, dst, mode=0o644):
    d = os.path.dirname(dst)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
        _fsync_dir(d)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def same_content(a, b):
    if not (os.path.exists(a) and os.path.exists(b)):
        return False
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    return sha256_file(a) == sha256_file(b)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text(path, default=None):
    try:
        with open(path) as f:
            return f.read()
    except (FileNotFoundError, PermissionError):
        return default


@contextlib.contextmanager
def lock(name="lock"):
    """Serialise eacsteam runs (units, Decky and the CLI may overlap)."""
    os.makedirs(STATE, exist_ok=True)
    fd = os.open(os.path.join(STATE, f".{name}"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another eacsteam run is in progress; waiting for it")
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# --- commands -------------------------------------------------------------------


def run(cmd, check=True, capture=True, input=None, env=None):
    """Run a command (list). Raises Error with its output on failure."""
    try:
        p = subprocess.run(cmd, check=False, text=True, input=input, env=env,
                           capture_output=capture)
    except FileNotFoundError:
        raise Error(f"command not found: {cmd[0]}")
    if check and p.returncode != 0:
        out = ((p.stdout or "") + (p.stderr or "")).strip()
        raise Error(f"`{shlex.join(cmd)}` failed ({p.returncode}): {out}")
    return p


def have(cmd):
    return shutil.which(cmd) is not None


class Actions:
    """Collects system-changing actions; runs them only when apply is set.

    Every action is printed in plain words first. Dry run is the default
    everywhere: nothing outside STATE's scratch areas changes without --apply.
    """

    def __init__(self, apply):
        self.apply = apply

    def do(self, description, fn, *args, **kwargs):
        tag = "" if self.apply else "[dry run] "
        print(f"  {tag}{description}", file=sys.stderr)
        if self.apply:
            return fn(*args, **kwargs)
        return None

    def cmd(self, cmd, description=None):
        desc = f"{description}\n      $ {shlex.join(cmd)}" if description else f"run: {shlex.join(cmd)}"
        return self.do(desc, run, cmd)


_PRECONFIRMED = False


def set_preconfirmed(on=True):
    """The user approved the whole plan up front (setup): later ordinary confirmations pass.
    Strong ones (the PK) still ask."""
    global _PRECONFIRMED
    _PRECONFIRMED = on


def confirm(question, assume_yes=False, strong=False):
    """Ask before something outward-facing. strong=True requires typing 'yes'."""
    if (assume_yes or _PRECONFIRMED) and not strong:
        return True
    if os.environ.get("EACSTEAM_CONFIRMED") == "1":
        # Set only by the Decky plugin, after it showed this exact plan (the dry-run
        # output) in a confirmation dialog and the user accepted it.
        print(f"\n{question}\n(confirmed in the Decky plugin)", file=sys.stderr)
        return True
    if not sys.stdin.isatty():
        raise Error(f"needs confirmation but no terminal is attached: {question}")
    print(f"\n{question}", file=sys.stderr)
    if strong:
        ans = input("Type 'yes' to continue, anything else cancels: ").strip()
        return ans == "yes"
    ans = input("Continue? [y/N] ").strip().lower()
    return ans in ("y", "yes")


STEAM_DECK_MODELS = {"Jupiter": "Steam Deck LCD", "Galileo": "Steam Deck OLED"}
STEAM_DECK_WARNING = (
    "This is a Steam Deck. Its firmware only half supports Secure Boot, and the step that "
    "makes the firmware trust the EAC kernel (the MOK key screen) can leave SteamOS unable "
    "to start, with no easy way back. eacsteam is made for other handhelds (it's tested on "
    "a ROG Ally X); please don't use it on a Steam Deck.")


def steam_deck():
    """'Steam Deck LCD' / 'Steam Deck OLED' when running on one, else None."""
    vendor = (read_text("/sys/class/dmi/id/sys_vendor", "") or "").strip()
    product = (read_text("/sys/class/dmi/id/product_name", "") or "").strip()
    if vendor != "Valve":
        return None
    return STEAM_DECK_MODELS.get(product, f"Valve {product or 'device'}")


def require_root():
    if os.geteuid() != 0:
        raise Error("this needs root: run it with sudo")


# --- mounts ---------------------------------------------------------------------


def mountinfo():
    """[(mount_id, major:minor, root, mountpoint, options, fstype, source, superopts)]"""
    out = []
    with open("/proc/self/mountinfo") as f:
        for line in f:
            pre, post = line.rstrip("\n").split(" - ", 1)
            p = pre.split()
            q = post.split()
            out.append({
                "id": p[0], "dev": p[2], "root": _unescape(p[3]), "mountpoint": _unescape(p[4]),
                "options": p[5], "fstype": q[0], "source": _unescape(q[1]) if len(q) > 1 else "",
                "superopts": q[2] if len(q) > 2 else "",
            })
    return out


def _unescape(s):
    return s.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def mount_of(path):
    """The mount entry containing path (longest mountpoint prefix)."""
    path = os.path.realpath(path)
    best = None
    for m in mountinfo():
        mp = m["mountpoint"]
        if path == mp or path.startswith(mp.rstrip("/") + "/") or mp == "/":
            if best is None or len(mp) >= len(best["mountpoint"]):
                best = m
    return best


def path_in_fs(path):
    """Path of `path` relative to the root of the filesystem it lives on."""
    m = mount_of(path)
    path = os.path.realpath(path)
    rel = path[len(m["mountpoint"].rstrip("/")):] or "/"
    root = m["root"].rstrip("/")
    return (root + rel) if root else rel


def is_readonly_mount(path):
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)


def device_majmin(dev):
    st = os.stat(dev)
    return f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"


def mounted_at(dev):
    """Mountpoints where block device dev is mounted (fs root only)."""
    mm = device_majmin(dev)
    return [m["mountpoint"] for m in mountinfo() if m["dev"] == mm and m["root"] == "/"]


def fs_uuid(dev):
    """Filesystem UUID from /dev/disk/by-uuid (no probing, read-only)."""
    real = os.path.realpath(dev)
    d = "/dev/disk/by-uuid"
    if os.path.isdir(d):
        for name in os.listdir(d):
            if os.path.realpath(os.path.join(d, name)) == real:
                return name
    if have("blkid"):
        p = run(["blkid", "-p", "-s", "UUID", "-o", "value", real], check=False)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    raise Error(f"can't find the filesystem UUID of {dev}")


def esp_boot_dir(esp=None):
    """<ESP>/EFI/eacsteam: shim, grub, the menu, grubenv and the EAC kernels.
    (/home can't hold them: SteamOS formats it with ext4 casefold, which grub
    refuses to read.)"""
    return os.path.join(esp or esp_path(), "EFI", ESP_DIRNAME)


def esp_room_for(need, esp=None, replacing=0):
    """Raise unless writing `need` bytes (minus `replacing` bytes freed) keeps
    ESP_MIN_FREE free on the ESP."""
    free = shutil.disk_usage(esp or esp_path()).free + replacing
    if free - need < ESP_MIN_FREE:
        raise Error(f"the ESP would drop below {ESP_MIN_FREE >> 20} MiB free ({free >> 20} MiB free, "
                    f"{need >> 20} MiB needed). Nothing was written; remove a kernel "
                    "(`eacsteam kernels remove`) or free space on the ESP.")


def esp_path():
    """Mountpoint of the ESP (partition labelled 'esp', SteamOS's /esp)."""
    override = os.environ.get("EACSTEAM_ESP")
    if override:
        return override
    for cand in ("/esp", "/boot/efi", "/efi"):
        if os.path.ismount(cand):
            # SteamOS automounts /esp: touching it replaces the autofs entry with vfat.
            with contextlib.suppress(OSError):
                os.listdir(cand)
            m = mount_of(cand)
            if m["fstype"] == "vfat" and _is_esp_device(m["source"]):
                return cand
    raise Error("can't find the mounted EFI system partition (/esp). Is this SteamOS?")


def _is_esp_device(dev):
    try:
        real = os.path.realpath(dev)
    except OSError:
        return False
    d = "/dev/disk/by-partlabel"
    if os.path.isdir(d):
        lab = os.path.join(d, "esp")
        if os.path.exists(lab) and os.path.realpath(lab) == real:
            return True
    # Fallback: the ESP GPT type GUID via sysfs/udev.
    p = run(["lsblk", "-no", "PARTTYPE", real], check=False) if have("lsblk") else None
    return bool(p and p.stdout.strip().lower() == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b")
