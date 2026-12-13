"""The initrd add-on: a small uncompressed cpio appended after SteamOS's own initramfs.

The EAC entry boots SteamOS's own initramfs for the selected image unchanged
(so its early-boot hooks always match that image) and appends this archive.
It holds the few vendor-signed modules needed before /home is mounted (overlay
for SteamOS's /etc overlay, vfat for /esp, nvme for CachyOS, ...) plus module
indexes for the vendor's kernel release. The kernel unpacks concatenated
archives in order, so this one only adds files under
usr/lib/modules/<kver>/, a directory SteamOS's initramfs doesn't have.

Modules are copied byte for byte: their signatures stay valid.
"""

import gzip
import os
import shutil
import stat
import tempfile

from .common import STATE, Error, atomic_write, have, log, run, warn


def _deps(modroot, kver):
    """{module name: relative path}, {relative path: [dep paths]} from modules.dep."""
    base = os.path.join(modroot, "usr", "lib", "modules", kver)
    by_name, deps = {}, {}
    with open(os.path.join(base, "modules.dep")) as f:
        for line in f:
            if ":" not in line:
                continue
            mod, rest = line.split(":", 1)
            mod = mod.strip()
            deps[mod] = rest.split()
            name = os.path.basename(mod).split(".ko")[0].replace("-", "_")
            by_name[name] = mod
    builtin = set()
    bpath = os.path.join(base, "modules.builtin")
    if os.path.exists(bpath):
        with open(bpath) as f:
            for line in f:
                builtin.add(os.path.basename(line.strip()).split(".ko")[0].replace("-", "_"))
    return base, by_name, deps, builtin


def resolve(modroot, kver, names):
    """Module paths (relative to the kver dir) for names and their dependencies.

    Returns (paths, builtin_names, missing_names).
    """
    base, by_name, deps, builtin = _deps(modroot, kver)
    want, seen, built, missing = [], set(), [], []
    for n in names:
        key = n.replace("-", "_")
        if key in builtin:
            built.append(n)
            continue
        if key not in by_name:
            missing.append(n)
            continue
        stack = [by_name[key]]
        while stack:
            m = stack.pop()
            if m in seen:
                continue
            seen.add(m)
            want.append(m)
            stack.extend(deps.get(m, []))
    return sorted(want), built, missing


def build(kernel_dir, kver, names, out_path):
    """Build the add-on cpio for one kernel. Returns a summary dict."""
    modroot = os.path.join(kernel_dir, "root")
    paths, built, missing = resolve(modroot, kver, names)
    if missing:
        warn(f"{kver} has no module named {', '.join(missing)}; left out of the initrd add-on")
    base = os.path.join(modroot, "usr", "lib", "modules", kver)
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        sub = os.path.join(tmp, "usr", "lib", "modules", kver)
        os.makedirs(sub)
        for p in paths:
            os.makedirs(os.path.join(sub, os.path.dirname(p)), exist_ok=True)
            shutil.copyfile(os.path.join(base, p), os.path.join(sub, p))
        _decompress_modules(sub)
        for idx in ("modules.builtin", "modules.builtin.modinfo", "modules.order"):
            if os.path.exists(os.path.join(base, idx)):
                shutil.copyfile(os.path.join(base, idx), os.path.join(sub, idx))
        os.symlink("usr/lib", os.path.join(tmp, "lib"))
        run(["depmod", "-b", tmp, kver])
        os.unlink(os.path.join(tmp, "lib"))
        data = newc_archive(tmp)
    atomic_write(out_path, data)
    log(f"initrd add-on for {kver}: {len(paths)} modules ({', '.join(os.path.basename(p) for p in paths)}), "
        f"{len(data) // 1024} KiB")
    return {"modules": [os.path.basename(p) for p in paths], "builtin": built, "missing": missing}


def _decompress_modules(tree):
    """Store modules uncompressed in the add-on, so loading them doesn't depend on
    the initramfs's module loader supporting zstd/xz (the signature is inside the
    uncompressed module either way; depmod re-indexes the new names)."""
    for dirpath, _, files in os.walk(tree):
        for f in files:
            p = os.path.join(dirpath, f)
            dst = p.rsplit(".", 1)[0]
            if f.endswith(".ko.gz"):
                with gzip.open(p, "rb") as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
            elif f.endswith(".ko.zst") and have("zstd"):
                run(["zstd", "-d", "-q", "-f", p, "-o", dst])
            elif f.endswith(".ko.xz") and have("xz"):
                run(["sh", "-c", 'xz -d -c "$1" > "$2"', "sh", p, dst])
            else:
                if f.endswith((".ko.zst", ".ko.xz")):
                    warn(f"{f} stays compressed (no {'zstd' if f.endswith('zst') else 'xz'} tool)")
                continue
            os.unlink(p)


def newc_archive(root):
    """A deterministic 'newc' cpio of everything under root (uid/gid 0, mtime 0)."""
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = os.path.relpath(dirpath, root)
        if rel != ".":
            entries.append(rel)
        for d in list(dirnames):  # symlinks to directories are entries, not walked
            if os.path.islink(os.path.join(dirpath, d)):
                entries.append(os.path.normpath(os.path.join(rel, d)))
                dirnames.remove(d)
        for fn in sorted(filenames):
            entries.append(os.path.normpath(os.path.join(rel, fn)))
    # Parent directories first, so the kernel can create every file.
    out = bytearray()
    ino = 1
    for rel in entries:
        full = os.path.join(root, rel)
        st = os.lstat(full)
        if stat.S_ISDIR(st.st_mode):
            mode, data = 0o040755, b""
        elif stat.S_ISREG(st.st_mode):
            mode = 0o100755 if st.st_mode & 0o111 else 0o100644
            with open(full, "rb") as f:
                data = f.read()
        elif stat.S_ISLNK(st.st_mode):
            mode, data = 0o120777, os.readlink(full).encode()
        else:
            raise Error(f"unexpected file type in initrd add-on: {rel}")
        out += _header(rel, mode, len(data), ino) + data
        out += b"\0" * ((4 - len(data) % 4) % 4)
        ino += 1
    out += _header("TRAILER!!!", 0, 0, 0)
    out += b"\0" * ((512 - len(out) % 512) % 512)
    return bytes(out)


def _header(name, mode, size, ino):
    nb = name.encode() + b"\0"
    nlink = 2 if mode & 0o040000 else 1
    fields = [ino, mode, 0, 0, nlink, 0, size, 0, 0, 0, 0, len(nb), 0]
    h = b"070701" + b"".join(b"%08X" % v for v in fields) + nb
    return h + b"\0" * ((4 - len(h) % 4) % 4)
