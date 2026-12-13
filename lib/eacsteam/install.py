"""Install, repair and uninstall eacsteam's files outside STATE.

Everything eacsteam puts outside STATE is listed in STATE/manifest.json, and
uninstall removes exactly that list:

  /etc/systemd/system/eacsteam-*.{service,path,timer} and their enable symlinks
  /etc/atomic-update.conf.d/eacsteam.conf   SteamOS keep list: since SteamOS 3.6
                                            only /etc files on a keep list
                                            survive an update
  <ESP>/EFI/eacsteam/{shimx64,mmx64,grubx64}.efi, grub.cfg (static stub),
                    menu.cfg, grubenv, kernels/<id>/, sb/ (see bootcfg)
  one firmware boot entry "SteamOS EAC" (appended to BootOrder, never first)

Valve's files (steamcl, efi-A/B, rootfs, SteamOS/conf, SteamOS's boot entry)
are never written. The code itself lives in STATE/app/releases/<version>
with STATE/app/current pointing at the active one; units call STATE/bin/eacsteam.
"""

import json
import hashlib
import re
import os
import sys
import shutil
import tarfile
import time

from . import __version__, artifacts, bootcfg, efi
from .common import (Actions, BOOT_LABEL, ESP_BOOT_REL, ESP_DIRNAME, REPO_DIR, STATE, Error, atomic_copy, atomic_write,
                     confirm, esp_path, esp_room_for, fs_uuid, load_config, log, mount_of, run, same_content, sha256_file,
                     step, warn)

ETC_UNITS = "/etc/systemd/system"
KEEP_LIST = "/etc/atomic-update.conf.d/eacsteam.conf"
UNITS = {  # unit: target it's enabled under (None: started by another unit)
    "eacsteam-eac-early.service": "sysinit.target",
    "eacsteam-eac-boot.service": "sysinit.target",
    "eacsteam-boot-done.service": "multi-user.target",
    "eacsteam-sync.service": None,
    "eacsteam-sync.path": "multi-user.target",
    "eacsteam-sync.timer": "timers.target",
}
ESP_FILES = ("shimx64.efi", "mmx64.efi", "grubx64.efi")
LOADER = f"\\EFI\\{ESP_DIRNAME}\\shimx64.efi"


def manifest_path():
    return os.path.join(STATE, "manifest.json")


def load_manifest():
    try:
        with open(manifest_path()) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"etc_files": [], "esp_files": [], "boot_entries": []}


def save_manifest(m):
    atomic_write(manifest_path(), json.dumps(m, indent=2, sort_keys=True) + "\n")


def bin_path():
    return os.path.join(STATE, "bin", "eacsteam")


# --- code release (self-copy) ---------------------------------------------------------


CODE_DIRS = ("bin", "lib", "config", "units", "scripts")


def code_digest(root):
    h = hashlib.sha256()
    for d in CODE_DIRS:
        base = os.path.join(root, d)
        for r, dirs, files in sorted(os.walk(base)):
            dirs[:] = sorted(x for x in dirs if x not in ("__pycache__", "node_modules"))
            for f in sorted(files):
                if f.endswith(".pyc"):
                    continue
                path = os.path.join(r, f)
                h.update(os.path.relpath(path, root).encode() + b"\0")
                try:
                    with open(path, "rb") as fh:
                        h.update(fh.read())
                except OSError:
                    pass
    return h.hexdigest()


def _version_tuple(v):
    return tuple(int(x) if x.isdigit() else 0 for x in v.split("+")[0].split("."))


def installed_version():
    try:
        with open(os.path.join(STATE, "app", "current", "lib", "eacsteam", "__init__.py")) as f:
            m = re.search(r'__version__ = "([^"]+)"', f.read())
        return m.group(1) if m else None
    except OSError:
        return None


def refresh_release_if_stale():
    """Run from a different copy (a git checkout, the Decky plugin's bundled copy): make the
    installed copy, which the systemd units and the plugin use, match it. Never downgrades."""
    cur = os.path.join(STATE, "app", "current")
    if not os.path.isdir(cur) or os.path.realpath(REPO_DIR) == os.path.realpath(cur):
        return False
    inst = installed_version()
    if inst and _version_tuple(inst) > _version_tuple(__version__):
        return False
    if code_digest(REPO_DIR) == code_digest(cur):
        return False
    log(f"updating eacsteam's installed copy ({inst}) from {REPO_DIR} ({__version__})")
    install_release(Actions(True))
    return True


def install_release(actions, src=REPO_DIR, version=__version__):
    """Copy the code to STATE/app/releases/<version> and switch `current` to it.

    State (keys, kernels, config, manifest) lives elsewhere in STATE and is never
    touched by this, so updating eacsteam never means re-enrolling anything.
    """
    rel = os.path.join(STATE, "app", "releases", version)
    cur = os.path.join(STATE, "app", "current")
    if os.path.realpath(src) == os.path.realpath(rel):
        return rel

    def do():
        tmp = rel + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        for d in ("bin", "lib", "config", "units", "scripts", "decky"):
            if os.path.isdir(os.path.join(src, d)):
                shutil.copytree(os.path.join(src, d), os.path.join(tmp, d), symlinks=True,
                                ignore=shutil.ignore_patterns("__pycache__", "node_modules", "*.pyc"))
        shutil.rmtree(rel, ignore_errors=True)
        os.replace(tmp, rel)
        link_tmp = cur + ".tmp"
        if os.path.lexists(link_tmp):
            os.unlink(link_tmp)
        os.symlink(os.path.join("releases", version), link_tmp)
        os.replace(link_tmp, cur)
        os.makedirs(os.path.dirname(bin_path()), exist_ok=True)
        if not os.path.lexists(bin_path()):
            os.symlink(os.path.join("..", "app", "current", "bin", "eacsteam"), bin_path())
        _prune_releases(keep=3)

    actions.do(f"install eacsteam {version} to {rel} and make it current", do)
    return rel


def _prune_releases(keep):
    d = os.path.join(STATE, "app", "releases")
    cur = os.path.basename(os.path.realpath(os.path.join(STATE, "app", "current")))
    rels = sorted((os.path.getmtime(os.path.join(d, r)), r) for r in os.listdir(d) if not r.endswith(".tmp"))
    for _, r in rels[:-keep]:
        if r != cur:
            shutil.rmtree(os.path.join(d, r), ignore_errors=True)


# --- units ------------------------------------------------------------------------------


def render_unit(name, esp):
    src = os.path.join(os.path.realpath(os.path.join(STATE, "app", "current")), "units", name)
    if not os.path.exists(src):
        src = os.path.join(REPO_DIR, "units", name)
    with open(src) as f:
        text = f.read()
    return text.replace("@STATE@", STATE).replace("@BIN@", bin_path()).replace("@ESP@", esp)


def desired_etc(esp):
    """{path: ("file", content) | ("link", target)} for everything eacsteam keeps in /etc."""
    want = {}
    for unit, target in UNITS.items():
        want[os.path.join(ETC_UNITS, unit)] = ("file", render_unit(unit, esp))
        if target:
            want[os.path.join(ETC_UNITS, f"{target}.wants", unit)] = ("link", os.path.join(ETC_UNITS, unit))
    keep = sorted(list(want) + [KEEP_LIST])
    want[KEEP_LIST] = ("file", "# eacsteam: keep these across SteamOS updates (one path per line).\n"
                               "# Written by `eacsteam install`; removed by `eacsteam uninstall`.\n"
                       + "".join(p + "\n" for p in keep))
    return want


def etc_problems(esp):
    out = []
    for path, (kind, val) in desired_etc(esp).items():
        if kind == "file":
            cur = None
            try:
                with open(path) as f:
                    cur = f.read()
            except FileNotFoundError:
                pass
            if cur != val:
                out.append(path)
        elif not (os.path.islink(path) and os.readlink(path) == val):
            out.append(path)
    return out


def install_etc(actions, esp):
    want = desired_etc(esp)
    todo = etc_problems(esp)
    m = load_manifest()

    def apply_one(path, kind, val):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if kind == "file":
            atomic_write(path, val)
        else:
            if os.path.lexists(path):
                os.unlink(path)
            os.symlink(val, path)

    for path in todo:
        kind, val = want[path]
        actions.do(f"{'write' if kind == 'file' else 'link'} {path}", apply_one, path, kind, val)
    if actions.apply:
        m["etc_files"] = sorted(set(m.get("etc_files", [])) | set(want))
        save_manifest(m)
        if todo:
            run(["systemctl", "daemon-reload"], check=False)
            for unit in ("eacsteam-sync.path", "eacsteam-sync.timer"):
                run(["systemctl", "start", unit], check=False)
    return todo


# --- ESP ----------------------------------------------------------------------------------


def esp_dir(esp):
    return os.path.join(esp, "EFI", ESP_DIRNAME)


def backup_esp(esp):
    d = os.path.join(STATE, "backup")
    os.makedirs(d, mode=0o700, exist_ok=True)
    out = os.path.join(d, time.strftime("esp-%Y%m%d-%H%M%S.tar"))
    with tarfile.open(out + ".tmp", "w") as t:
        t.add(esp, arcname="esp")
    os.replace(out + ".tmp", out)
    log(f"backed up the whole ESP to {out}")
    return out


# shim 16.1 + MokManager + grub 2.12 are ~4.5 MiB together; used only by a dry run before download.
ESP_ESTIMATE = 8 << 20


def esp_problems(esp, stub):
    chain = artifacts.chain_dir()
    out = [f for f in ESP_FILES if not same_content(os.path.join(chain, f), os.path.join(esp_dir(esp), f))]
    try:
        with open(os.path.join(esp_dir(esp), "grub.cfg")) as f:
            if f.read() != stub:
                out.append("grub.cfg")
    except FileNotFoundError:
        out.append("grub.cfg")
    return out


def esp_stub_text(esp):
    return bootcfg.esp_stub(fs_uuid(mount_of(esp)["source"]), ESP_BOOT_REL)


def install_esp(actions, esp, assume_yes):
    stub = esp_stub_text(esp)
    todo = esp_problems(esp, stub)
    if not todo:
        log(f"{esp_dir(esp)} is up to date")
        return []
    chain = artifacts.chain_dir()
    if all(os.path.exists(os.path.join(chain, f)) for f in ESP_FILES):
        need = sum(os.path.getsize(os.path.join(chain, f)) for f in ESP_FILES) + (1 << 20)
    elif actions.apply:
        raise Error(f"boot files missing from {chain}; run `sudo eacsteam fetch` first. Nothing was written.")
    else:
        need = ESP_ESTIMATE   # dry run before anything was downloaded
    esp_room_for(need, esp)
    print(f"\nThe EFI system partition ({esp}) gets one new folder, EFI/{ESP_DIRNAME}/, with:\n"
          "  shimx64.efi, mmx64.efi  Fedora's shim and MokManager (signed by Microsoft)\n"
          "  grubx64.efi             Fedora's grub (signed by Fedora)\n"
          "  grub.cfg                a small stub that loads the menu (menu.cfg) from the same folder\n"
          "and next, the EAC kernel and the menu (asked separately). Everything stays in that folder;\n"
          "Valve's files are never touched. The whole ESP is backed up to /home first.")
    if actions.apply and not confirm(f"Write {', '.join(todo)} to {esp_dir(esp)}?", assume_yes):
        raise Error("cancelled; nothing was written to the ESP")
    m = load_manifest()
    if not m.get("esp_backup"):
        used = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(esp) for f in fs)
        actions.do(f"back up the whole ESP ({used >> 10} KiB) to {STATE}/backup/esp-<date>.tar", lambda: None)
        if actions.apply:
            m["esp_backup"] = backup_esp(esp)
            save_manifest(m)
    if not actions.apply:
        print("  grub.cfg stub (exact contents):\n" + "".join(f"    | {l}\n" for l in stub.splitlines()),
              file=sys.stderr, end="")

    def write():
        os.makedirs(esp_dir(esp), exist_ok=True)
        for f in ESP_FILES:
            src = os.path.join(artifacts.chain_dir(), f)
            dst = os.path.join(esp_dir(esp), f)
            if not same_content(src, dst):
                atomic_copy(src, dst)
                if sha256_file(dst) != sha256_file(src):
                    raise Error(f"{dst} doesn't read back correctly")
        atomic_write(os.path.join(esp_dir(esp), "grub.cfg"), stub)
        m2 = load_manifest()
        m2["esp_files"] = sorted({*m2.get("esp_files", []), *(f"EFI/{ESP_DIRNAME}/{f}" for f in (*ESP_FILES, "grub.cfg"))})
        save_manifest(m2)

    actions.do(f"write {', '.join(todo)} to {esp_dir(esp)}", write)
    return todo


# --- EAC kernels on the ESP ------------------------------------------------------------------


def install_esp_kernels(actions, kids, assume_yes):
    """Copy kernels (vmlinuz + initrd add-on) to <ESP>/EFI/eacsteam/kernels/<id>/.
    Asks first; keeps ESP_MIN_FREE free; reads every file back."""
    from . import sync
    cfg = load_config()
    todo = []
    for kid in kids:
        sync.ensure_addon(artifacts.kernel_meta(kid), cfg)
        todo += [(kid, src, dst) for src, dst in sync.esp_kernel_files(kid) if not same_content(src, dst)]
    if not todo:
        log("EAC kernels on the ESP are up to date")
        return []
    need = sum(os.path.getsize(src) for _, src, _ in todo)
    freed = sum(os.path.getsize(dst) for _, _, dst in todo if os.path.exists(dst))
    esp_room_for(need, replacing=freed)
    print(f"\nCopy the EAC kernel to the ESP ({need >> 20} MiB; grub can't read SteamOS's /home):\n" +
          "".join(f"  {dst}\n" for _, _, dst in todo), end="")
    if actions.apply and not confirm(f"Write {len(todo)} file(s) to {esp_dir(esp_path())}/kernels?", assume_yes):
        raise Error("cancelled; no kernel was copied to the ESP")

    def write():
        for kid, src, dst in todo:
            atomic_copy(src, dst)
            if sha256_file(dst) != sha256_file(src):
                raise Error(f"{dst} doesn't read back correctly")

    actions.do(f"copy {', '.join(sorted({k for k, _, _ in todo}))} to {esp_dir(esp_path())}/kernels/", write)
    return todo


def remove_esp_kernel(actions, kid):
    from . import sync
    d = os.path.join(sync.boot_dir(), sync.esp_kernel_rel(kid))
    if os.path.isdir(d):
        actions.do(f"remove {d}", shutil.rmtree, d)


def remove_old_home_boot(actions):
    """eacsteam < 0.2 kept the menu in STATE/boot on /home (unreadable for grub
    on casefold ext4). Nothing reads it any more."""
    d = os.path.join(STATE, "boot")
    if os.path.isdir(d):
        actions.do(f"remove the old, unused {d}", shutil.rmtree, d)


# --- firmware boot entry --------------------------------------------------------------------


def esp_disk_part(esp):
    src = os.path.realpath(mount_of(esp)["source"])
    part = os.path.basename(src)
    with open(f"/sys/class/block/{part}/partition") as f:
        number = f.read().strip()
    disk = os.path.basename(os.path.dirname(os.path.realpath(f"/sys/class/block/{part}")))
    return f"/dev/{disk}", number


def our_entries():
    return efi.find_entries(loader_path=LOADER)


def install_boot_entry(actions, esp, assume_yes):
    existing = our_entries()
    order = efi.boot_order()
    if existing:
        e = existing[0]
        if e["num"] not in order:
            _append(actions, e["num"], assume_yes)
        else:
            log(f"firmware entry Boot{e['num']:04X} '{e['label']}' exists")
        return e["num"]
    disk, part = esp_disk_part(esp)
    cmd = ["efibootmgr", "--create-only", "--disk", disk, "--part", part, "--label", BOOT_LABEL, "--loader", LOADER]
    print(f"\nA firmware boot entry '{BOOT_LABEL}' -> {LOADER} will be created and added to the END of the\n"
          "boot order. Your current default (SteamOS) stays first.")
    if actions.apply and not confirm("Create the firmware boot entry?", assume_yes):
        raise Error("cancelled; no boot entry was created")
    actions.cmd(cmd, f"create firmware entry '{BOOT_LABEL}'")
    if not actions.apply:
        order = efi.boot_order()
        if order:
            cur = ",".join(f"{n:04X}" for n in order)
            print(f"  [dry run] append the new entry to the end of BootOrder\n"
                  f"      $ efibootmgr --bootorder {cur},<new>", file=sys.stderr)
        else:
            print("  [dry run] BootOrder is empty: the new entry would NOT be added to it", file=sys.stderr)
        return None
    new = our_entries()
    if not new:
        raise Error("efibootmgr reported success but the entry isn't there")
    num = new[0]["num"]
    m = load_manifest()
    m["boot_entries"] = sorted(set(m.get("boot_entries", [])) | {num})
    save_manifest(m)
    _append(actions, num, True)
    return num


def _valve_entries(ours):
    return [e["num"] for e in efi.boot_entries() if "\\efi\\steamos\\" in e["path"].lower() and e["num"] not in ours]


def firmware_default():
    """'eacsteam', 'stock' or 'other': whose entry is first in BootOrder."""
    order = efi.boot_order()
    if not order:
        return "other"
    ours = [e["num"] for e in our_entries()]
    if order[0] in ours:
        return "eacsteam"
    return "stock" if order[0] in _valve_entries(ours) else "other"


def set_firmware_default(actions, target):
    """target 'eacsteam': our entry first. 'stock': SteamOS's entries first, ours last again.
    Only ever on an explicit request; nothing else reorders BootOrder."""
    order = efi.boot_order()
    ours = [e["num"] for e in our_entries()]
    if not ours:
        raise Error("eacsteam's firmware entry is missing (`sudo eacsteam repair --apply`)")
    num = ours[0]
    rest = [n for n in order if n != num]
    if target == "eacsteam":
        new = [num] + rest
        what = f"make Boot{num:04X} (SteamOS EAC) the first entry of BootOrder"
    else:
        valve = [n for n in rest if n in _valve_entries(ours)]
        if not valve:
            raise Error("SteamOS's own firmware entry wasn't found in BootOrder")
        new = valve + [n for n in rest if n not in valve] + [num]
        what = "put SteamOS's own entry first again and eacsteam's last"
    if new == order:
        log("BootOrder already starts the right way")
        return
    actions.cmd(["efibootmgr", "--bootorder", ",".join(f"{n:04X}" for n in new)], what)


def _append(actions, num, assume_yes):
    order = efi.boot_order()
    if num in order:
        return
    if not order:
        warn("BootOrder is empty; not adding eacsteam's entry (it would become the default)")
        return
    new = order + [num]
    actions.cmd(["efibootmgr", "--bootorder", ",".join(f"{n:04X}" for n in new)],
                f"append Boot{num:04X} to the end of BootOrder")


# --- uninstall ----------------------------------------------------------------------------------


def uninstall(actions, purge=False, assume_yes=False):
    m = load_manifest()
    esp = None
    try:
        esp = esp_path()
    except Error as e:
        warn(str(e))
    step("Removing eacsteam's units and keep list from /etc")
    for unit in UNITS:
        actions.cmd(["systemctl", "disable", "--no-reload", unit], f"disable {unit}") if os.path.exists(
            os.path.join(ETC_UNITS, unit)) else None
    for path in sorted(m.get("etc_files", []), key=len, reverse=True):
        if os.path.lexists(path):
            actions.do(f"remove {path}", os.unlink, path)
    actions.cmd(["systemctl", "daemon-reload"], "reload systemd")

    step("Removing the firmware boot entry")
    for e in our_entries():
        actions.cmd(["efibootmgr", "--bootnum", f"{e['num']:04X}", "--delete-bootnum"],
                    f"delete Boot{e['num']:04X} '{e['label']}' ({e['path']})")

    if esp:
        step(f"Removing {esp_dir(esp)}")
        d = esp_dir(esp)
        if os.path.isdir(d):
            known = set(ESP_FILES) | {"grub.cfg", "menu.cfg", "grubenv"}
            known_dirs = {"kernels", "sb"}
            extra = [f for f in os.listdir(d) if f not in known | known_dirs and not f.startswith(".tmp-")]
            for f in os.listdir(d):
                p = os.path.join(d, f)
                if f in known_dirs and os.path.isdir(p):
                    actions.do(f"remove {p}/", shutil.rmtree, p)
                elif f in known or f.startswith(".tmp-"):
                    actions.do(f"remove {p}", os.unlink, p)
            if extra:
                warn(f"left {d} in place: it holds files eacsteam didn't write: {', '.join(extra)}")
            else:
                actions.do(f"remove {d}", os.rmdir, d)

    if actions.apply:
        m.update({"etc_files": [], "esp_files": [], "boot_entries": []})
        save_manifest(m)
    if purge:
        step(f"Removing {STATE} (keys and backups are kept in {STATE}/keep-*)")
        actions.do(f"remove kernels, boot files, tools and code from {STATE}", _purge)
    print("\nStock SteamOS is untouched. Secure Boot keys and MOKs you enrolled stay enrolled:\n"
          "  * MOK: `mokutil --delete <cert>` (or MokManager) removes Universal Blue's key.\n"
          "  * db/KEK/PK: 'Restore factory keys' in the BIOS returns to ASUS's defaults.\n"
          "With Secure Boot off, SteamOS's own entry boots as before.")


def _purge():
    keep = {"sbctl", "backup", "eacsteam.conf"}
    for name in os.listdir(STATE):
        if name in keep:
            os.replace(os.path.join(STATE, name), os.path.join(STATE, f"keep-{name}")) \
                if not os.path.exists(os.path.join(STATE, f"keep-{name}")) else None
            continue
        if name.startswith("keep-"):
            continue
        p = os.path.join(STATE, name)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.unlink(p)
