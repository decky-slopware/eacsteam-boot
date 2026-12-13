"""SteamOS A/B layout: which image boots next, and how Valve boots it.

Everything here only reads. The one thing that mounts is `mounted_ro`, which
mounts an inactive slot's partition read-only (and never while an update is
running) and unmounts it afterwards.

Valve's boot chain is: ESP steamcl.efi -> <efi-X>/EFI/steamos/grubx64.efi ->
grub.cfg on efi-X -> kernel + initramfs on rootfs-X:/boot. eacsteam reads that
same grub.cfg so its entries boot exactly what Valve's would, after every update.
"""

import contextlib
import os
import re
import shlex
import subprocess

from .common import Error, have, log, mounted_at, run

PARTSETS = "/dev/disk/by-partsets"
PARTLABEL = "/dev/disk/by-partlabel"
MNT = os.environ.get("EACSTEAM_MNT", "/run/eacsteam/mnt")


def is_steamos():
    osr = {}
    for p in ("/etc/os-release", "/usr/lib/os-release"):
        if os.path.exists(p):
            with open(p) as f:
                for line in f:
                    if "=" in line:
                        k, v = line.rstrip("\n").split("=", 1)
                        osr[k] = v.strip('"')
            break
    return osr.get("ID") == "steamos", osr


def partition(slot, name):
    """Block device of partition `name` (efi, rootfs, var) for slot A/B."""
    slot = slot.upper()
    for cand in (f"{PARTSETS}/{slot}/{name}", f"{PARTSETS}/{slot.lower()}/{name}",
                 f"{PARTLABEL}/{name}-{slot}"):
        if os.path.exists(cand):
            return os.path.realpath(cand)
    raise Error(f"can't find the {name} partition of image {slot} "
                f"(looked in {PARTSETS} and {PARTLABEL})")


def bootconf(*args):
    if not have("steamos-bootconf"):
        raise Error("steamos-bootconf is missing; is this SteamOS?")
    p = run(["steamos-bootconf", *args], check=False)
    if p.returncode != 0:
        raise Error(f"steamos-bootconf {' '.join(args)} failed: {(p.stderr or p.stdout).strip()}")
    return p.stdout.strip()


def _slot(value):
    v = value.strip().split()[-1] if value.strip() else ""
    if v.upper() in ("A", "B"):
        return v.upper()
    raise Error(f"unexpected image name from steamos-bootconf: {value!r}")


def selected_slot():
    """The image SteamOS's own boot entry will start next (after an update: the new one)."""
    override = os.environ.get("EACSTEAM_SELECTED_SLOT")
    if override:
        return override.upper()
    return _slot(bootconf("selected-image"))


def this_slot():
    override = os.environ.get("EACSTEAM_THIS_SLOT")
    if override:
        return override.upper()
    return _slot(bootconf("this-image"))


UPDATER_PROCS = re.compile(r"(steamos-atomupd|atomupd-client|rauc|steamos-update|casync|desync)")


def update_in_progress():
    """True while SteamOS is writing an image. eacsteam never reads a slot then."""
    if os.environ.get("EACSTEAM_IGNORE_UPDATER") == "1":
        return False
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        first = cmd.split(" ", 1)[0]
        if UPDATER_PROCS.search(os.path.basename(first)) or (
                "python" in first and UPDATER_PROCS.search(cmd)):
            # rauc runs as a daemon; only count it if it reports an operation.
            if "rauc" in first and _rauc_idle():
                continue
            return True
    return False


def _rauc_idle():
    if not have("rauc"):
        return True
    p = subprocess.run(["rauc", "status", "--output-format=shell"], capture_output=True, text=True)
    m = re.search(r"^RAUC_SYSTEM_OPERATION='?([a-z]+)", p.stdout or "", re.M)
    return not m or m.group(1) == "idle"


AUTOMOUNTS = ("/efi", "/esp", "/boot", "/boot/efi")


def _trigger_automounts():
    """SteamOS mounts /efi (the booted efi-X) and /esp through systemd
    automount. Touch them so the real mount shows up in mountinfo and gets
    reused instead of mounting the same partition a second time."""
    from .common import mountinfo
    for m in mountinfo():
        if m["fstype"] == "autofs" and m["mountpoint"] in AUTOMOUNTS:
            with contextlib.suppress(OSError):
                os.listdir(m["mountpoint"])


@contextlib.contextmanager
def mounted_ro(dev, fstype, name):
    """Yield a path where `dev` is visible: an existing mount, or a temporary
    read-only one under /run/eacsteam/mnt (unmounted on exit)."""
    _trigger_automounts()
    existing = mounted_at(dev)
    if existing:
        yield existing[0]
        return
    target = os.path.join(MNT, name)
    os.makedirs(target, exist_ok=True)
    opts = ["ro", "nodev", "nosuid", "noexec"]
    if fstype == "btrfs":
        opts.append("rescue=nologreplay")   # read-only mounts must never write
    p = run(["mount", "-t", fstype, "-o", ",".join(opts), dev, target], check=False)
    if p.returncode != 0 and fstype == "btrfs":
        p = run(["mount", "-t", fstype, "-o", "ro,nodev,nosuid,noexec", dev, target], check=False)
    if p.returncode != 0:
        # Mounted meanwhile (e.g. by an automount) -> a second, ro mount of the
        # same vfat is refused ("would change RO state"); use the existing one.
        existing = mounted_at(dev)
        with contextlib.suppress(OSError):
            os.rmdir(target)
        if existing:
            yield existing[0]
            return
        raise Error(f"can't mount {dev} read-only: {(p.stderr or p.stdout).strip()}")
    try:
        yield target
    finally:
        run(["umount", target], check=False)
        with contextlib.suppress(OSError):
            os.rmdir(target)


# --- Valve's grub.cfg ----------------------------------------------------------------


def find_grub_cfg(efi_root):
    """EFI/steamos/grub.cfg on an efi-X partition, matched case-insensitively (vfat)."""
    cur = efi_root
    for part in ("EFI", "steamos", "grub.cfg"):
        try:
            entries = os.listdir(cur)
        except OSError:
            return None
        match = next((e for e in entries if e.lower() == part.lower()), None)
        if match is None:
            return None
        cur = os.path.join(cur, match)
    return cur


def _split(line):
    try:
        return shlex.split(line, comments=False, posix=True)
    except ValueError as e:
        raise Error(f"can't parse grub.cfg line {line!r}: {e}")


KEEP_VARS = {"root"}  # left as-is; ($root) prefixes are handled after parsing


def _subst(token, variables, where):
    def rep(m):
        name = m.group(1) or m.group(2)
        if name in KEEP_VARS:
            return m.group(0)
        if name not in variables:
            raise Error(f"Valve's grub.cfg uses ${name} in {where}, which eacsteam can't resolve; "
                        "refusing to guess (nothing was changed)")
        return variables[name]
    return re.sub(r"\$\{(\w+)\}|\$(\w+)", rep, token)


def _words(line, variables, where):
    """Split a grub command line into words the way grub does: variables in
    double quotes stay one word, unquoted ones are split on whitespace,
    single quotes are literal."""
    words, cur, have, i = [], [], False, 0

    def flush():
        nonlocal cur, have
        if have:
            words.append("".join(cur))
        cur, have = [], False

    var = re.compile(r"\$\{(\w+)\}|\$(\w+)")
    while i < len(line):
        c = line[i]
        if c.isspace():
            flush()
            i += 1
        elif c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            have = True
            i += 2
        elif c == "'":
            j = line.find("'", i + 1)
            if j < 0:
                raise Error(f"unterminated quote in grub.cfg line {line!r}")
            cur.append(line[i + 1:j])
            have = True
            i = j + 1
        elif c == '"':
            j = i + 1
            buf = []
            while j < len(line) and line[j] != '"':
                if line[j] == "\\" and j + 1 < len(line):
                    buf.append(line[j + 1])
                    j += 2
                else:
                    buf.append(line[j])
                    j += 1
            if j >= len(line):
                raise Error(f"unterminated quote in grub.cfg line {line!r}")
            cur.append(_subst("".join(buf), variables, where))
            have = True
            i = j + 1
        elif c == "$":
            m = var.match(line, i)
            if not m:
                cur.append(c)
                have = True
                i += 1
                continue
            val = _subst(m.group(0), variables, where)
            parts = val.split() if m.group(0) != val else [val]
            if parts:
                cur.append(parts[0])
                have = True
                for extra in parts[1:]:
                    flush()
                    cur.append(extra)
                    have = True
                if val[-1:].isspace():
                    flush()
            i = m.end()
        else:
            cur.append(c)
            have = True
            i += 1
    flush()
    return words


def parse_grub_cfg(text):
    """The first SteamOS menuentry of Valve's grub.cfg.

    Returns {"title", "kernel", "args": [...], "initrds": [...], "root_search"}.
    Paths are relative to the rootfs that grub's $root points at. Anything
    eacsteam doesn't understand raises Error, so the previous working config
    stays in place.
    """
    variables = {}
    entries = []
    cur = None
    depth = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if cur is None:
            m = re.match(r"^(?:set\s+)?(\w+)=(.*)$", line)
            if m and depth == 0:
                val = _split(m.group(2))
                variables[m.group(1)] = val[0] if val else ""
                continue
            if line.startswith("menuentry") and depth == 0:
                title = _split(line.split("{", 1)[0])[1:2]
                cur = {"title": title[0] if title else "", "lines": []}
                depth = line.count("{") - line.count("}")
                if depth <= 0:
                    entries.append(cur)
                    cur = None
                continue
            depth += line.count("{") - line.count("}")
            continue
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            entries.append(cur)
            cur = None
            continue
        cur["lines"].append(line)

    if not entries:
        raise Error("no menuentry found in Valve's grub.cfg")
    entry = next((e for e in entries if "steamos" in e["title"].lower()), entries[0])

    res = {"title": entry["title"], "kernel": None, "args": [], "initrds": [], "root_search": None,
           "steamenv": False}
    local = dict(variables)
    for line in entry["lines"]:
        tok = _split(line)
        if not tok:
            continue
        cmd = tok[0]
        steamenv = False
        if cmd == "steamenv_boot" and len(tok) >= 2:
            # Valve's grub module: `steamenv_boot linux ...` boots like `linux`
            # but rewrites the command line (see _steamenv_args).
            steamenv = True
            tok = tok[1:]
            line = line.split(None, 1)[1]
            cmd = tok[0]
        if cmd == "set" and len(tok) >= 2 and "=" in tok[1]:
            k, v = tok[1].split("=", 1)
            local[k] = v
        elif cmd == "search":
            res["root_search"] = tok[1:]
        elif cmd in ("linux", "linuxefi"):
            if len(tok) < 2:
                raise Error("linux line without a kernel in Valve's grub.cfg")
            w = _words(line, local, "the kernel command line")
            res["kernel"] = w[1]
            res["args"] = _steamenv_args(w[2:], local) if steamenv else w[2:]
            res["steamenv"] = steamenv
        elif cmd in ("initrd", "initrdefi"):
            res["initrds"] = _words(line, local, "the initrd path")[1:]
    if not res["kernel"]:
        raise Error(f"menuentry {entry['title']!r} in Valve's grub.cfg has no linux line")
    if not res["initrds"]:
        raise Error(f"menuentry {entry['title']!r} in Valve's grub.cfg has no initrd line")
    for p in [res["kernel"], *res["initrds"]]:
        if p.startswith("(") and not re.match(r"^\(\$?root\)", p):
            raise Error(f"Valve's grub.cfg loads {p} from an explicit device; not supported")
    res["kernel"] = re.sub(r"^\(\$?root\)", "", res["kernel"])
    res["initrds"] = [re.sub(r"^\(\$?root\)", "", p) for p in res["initrds"]]
    return res


def _steamenv_args(args, variables):
    """What Valve's `steamenv_boot` does to the command line, as observed on
    SteamOS 3.7-3.10 (the module's source isn't published, so this is
    reconstructed from grub.cfg and /proc/cmdline): the verbosity words of
    $steamenv_quiet are moved to the end (or replaced by $steamenv_noisy when
    $steamenv_verbosity asks for it). It also appends steamos.efi=PARTUUID=<the
    efi-X partition grub ran from>; that one is added by slot_boot_info, since
    eacsteam's grub runs from the ESP instead.
    """
    quiet = variables.get("steamenv_quiet", "").split()
    noisy = variables.get("steamenv_noisy", "").split()
    verbose = variables.get("steamenv_verbosity", "") not in ("", "quiet")
    tail = noisy if verbose and noisy else quiet
    drop = set(quiet) | set(noisy)
    return [a for a in args if a not in drop] + tail


def partuuid(dev):
    """GPT partition UUID of block device dev (lowercase), or None."""
    d = "/dev/disk/by-partuuid"
    real = os.path.realpath(dev)
    if os.path.isdir(d):
        for name in os.listdir(d):
            if os.path.realpath(os.path.join(d, name)) == real:
                return name.lower()
    if have("blkid"):
        p = run(["blkid", "-s", "PARTUUID", "-o", "value", real], check=False)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip().lower()
    return None


def _fs_label(dev):
    d = "/dev/disk/by-label"
    real = os.path.realpath(dev)
    if os.path.isdir(d):
        for name in os.listdir(d):
            if os.path.realpath(os.path.join(d, name)) == real:
                return name.replace("\\x20", " ")
    return None


def _resolve_root(search, candidates, file_exists):
    """Which of the slot's partitions grub's $root points at.

    `search` is Valve's `search ...` arguments (None: no search, so $root is
    the partition grub was loaded from, i.e. efi-X). candidates is
    {name: (dev, uuid)}. Anything unexpected raises Error.
    """
    if not search:
        return "efi"
    kind, value = "file", None
    for tok in search:
        if tok in ("--fs-uuid", "-u"):
            kind = "uuid"
        elif tok == "--part-uuid":
            kind = "partuuid"
        elif tok in ("--label", "-l"):
            kind = "label"
        elif tok in ("--file", "-f"):
            kind = "file"
        elif tok.startswith("--set") or tok.startswith("-") or tok == "root":
            continue
        else:
            value = tok
    if value is None:
        raise Error(f"can't understand Valve's grub search line: {' '.join(search)}")
    for name, (dev, uuid) in candidates.items():
        if kind == "uuid" and uuid and uuid.lower() == value.lower():
            return name
        if kind == "partuuid" and (partuuid(dev) or "") == value.lower():
            return name
        if kind == "label" and _fs_label(dev) == value:
            return name
        if kind == "file" and file_exists(name, value):
            return name
    raise Error(f"Valve's grub.cfg searches for {kind} {value!r}, which isn't on image's "
                f"efi or rootfs partition; refusing to guess")


def slot_boot_info(slot, need_files=True, stash=True):
    """How Valve boots `slot`: its grub.cfg entry, and which filesystem the
    kernel and initramfs live on (by device and UUID).

    Mounts the slot's efi (vfat) and, if needed, rootfs (btrfs) partitions
    read-only when they aren't mounted already, and checks the files exist.
    """
    from .common import fs_uuid
    devs = {"efi": partition(slot, "efi"), "rootfs": partition(slot, "rootfs")}
    fstypes = {"efi": "vfat", "rootfs": "btrfs"}
    candidates = {n: (d, fs_uuid(d)) for n, d in devs.items()}
    with contextlib.ExitStack() as stack:
        mounts = {}

        def mnt(name):
            if name not in mounts:
                mounts[name] = stack.enter_context(
                    mounted_ro(devs[name], fstypes[name], f"{name}-{slot}"))
            return mounts[name]

        cfg_path = find_grub_cfg(mnt("efi"))
        if cfg_path is None:
            raise Error(f"no EFI/steamos/grub.cfg on image {slot}'s efi partition ({devs['efi']})")
        with open(cfg_path) as f:
            text = f.read()
        info = parse_grub_cfg(text)

        def exists(name, path):
            return os.path.isfile(os.path.join(mnt(name), path.lstrip("/")))

        where = _resolve_root(info["root_search"], candidates, exists)
        if info["steamenv"] and not any(a.startswith("steamos.efi=") for a in info["args"]):
            efi_pu = partuuid(devs["efi"])
            if not efi_pu:
                raise Error(f"can't read the PARTUUID of image {slot}'s efi partition "
                            f"({devs['efi']}); SteamOS needs it as steamos.efi=")
            info["args"].append(f"steamos.efi=PARTUUID={efi_pu}")
        files = [info["kernel"], *info["initrds"]]
        if need_files:
            missing = [p for p in files if not exists(where, p)]
            if missing:
                raise Error(f"image {slot}: {', '.join(missing)} not found on its {where} partition")
        kernel_local = os.path.join(mnt(where), info["kernel"].lstrip("/"))
        info.update({
            "slot": slot, "files_on": where, "files_dev": devs[where],
            "files_uuid": candidates[where][1], "grub_cfg_text": text,
            # Read now, while mounted: the daily Secure Boot entry signs a copy.
            "kernel_sha256": _sha(kernel_local) if need_files else None,
        })
        if need_files and stash:
            info["kernel_bytes_path"] = _stash_kernel(kernel_local, info["kernel_sha256"])
    log(f"image {slot}: Valve boots {info['kernel']} (on {where}) with {len(info['args'])} arguments")
    return info


def _sha(path):
    from .common import sha256_file
    return sha256_file(path)


def _stash_kernel(path, sha):
    """Copy Valve's kernel to a private temp file before the partition is unmounted."""
    import shutil
    from .common import STATE
    d = os.path.join(STATE, "cache", "stash")
    os.makedirs(d, mode=0o700, exist_ok=True)
    dst = os.path.join(d, f"valve-{sha}.efi")
    if not os.path.exists(dst):
        shutil.copyfile(path, dst + ".tmp")
        os.replace(dst + ".tmp", dst)
    return dst
