"""`eacsteam sync`: make eacsteam's menu boot what SteamOS will boot next.

Runs after every SteamOS update (path unit on SteamOS's boot config), on every
boot, and every few hours. It is idempotent and fails closed:

  * it never runs while SteamOS is writing an image;
  * it reads Valve's own grub.cfg for the selected image, so kernel arguments,
    kernel and initramfs paths follow Valve's changes automatically;
  * it writes only under STATE (on /home); the ESP is untouched;
  * the new menu replaces the old one in a single rename, after every file it
    references is in place. On any error the previous menu stays as it was.
"""

import json
import os
import shutil
import time

from . import artifacts, bootcfg, efi, initrd, steamos
from .common import (STATE, Error, atomic_copy, atomic_write, fs_uuid, load_config, load_state, log,
                     mount_of, path_in_fs, read_text, run, save_state, sha256_file, warn)

GRUB_FS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "vfat"}


def boot_dir():
    return os.path.join(STATE, "boot")


def home_location():
    """(fs uuid, path of STATE inside that filesystem) for grub."""
    m = mount_of(STATE)
    if m["fstype"] not in GRUB_FS:
        raise Error(f"{STATE} is on {m['fstype']}, which Fedora's grub can't read")
    if m["source"].startswith("/dev/mapper/") or m["source"].startswith("/dev/dm-"):
        raise Error(f"{STATE} is on an encrypted or mapped device; grub can't read it")
    return fs_uuid(m["source"]), path_in_fs(STATE)


def active_kernel_id(cfg, st):
    kernels = {k["id"]: k for k in artifacts.installed_kernels()}
    kid = st.get("active_kernel")
    if kid in kernels:
        return kid
    default = artifacts.pins().get("default_kernel")
    if default in kernels:
        return default
    return next(iter(sorted(kernels)), None)


def addon_path(kid):
    return os.path.join(artifacts.kernel_dir(kid), "initrd-addon.cpio")


def ensure_addon(kmeta, cfg):
    """(Re)build a kernel's initrd add-on if the module list changed."""
    names = cfg["EARLY_MODULES"].split()
    path = addon_path(kmeta["id"])
    stamp = path + ".json"
    want = {"modules": names, "version": 1}
    have = json.loads(read_text(stamp, "null") or "null")
    if os.path.exists(path) and have and have.get("request") == want:
        return have["summary"]
    summary = initrd.build(artifacts.kernel_dir(kmeta["id"]), kmeta["kver"], names, path)
    atomic_write(stamp, json.dumps({"request": want, "summary": summary}) + "\n")
    return summary


def sb_keys_ready():
    return os.path.exists(os.path.join(STATE, "sbctl", "keys", "db", "db.key"))


def sb_entry_wanted(cfg):
    v = cfg.get("SB_ENTRY", "auto")
    if v == "no":
        return False
    if v == "yes":
        if not sb_keys_ready():
            raise Error("SB_ENTRY=yes but there are no Secure Boot keys yet: run `eacsteam sb create-keys`")
        return True
    return sb_keys_ready()


def signed_valve_kernel(info):
    """A copy of Valve's kernel signed with the owner's db key, by content hash.

    Valve's own file is never modified: the copy is stashed while the slot's
    partition is mounted read-only, then signed into STATE/boot/sb/.
    """
    d = os.path.join(boot_dir(), "sb")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, f"valve-{info['kernel_sha256'][:16]}.efi")
    if os.path.exists(out) and _signed_by_owner(out):
        return out
    argv, env = artifacts.sbctl_cmd()
    tmp = out + ".tmp"
    shutil.copyfile(info["kernel_bytes_path"], tmp)
    try:
        run([*argv, "sign", "-o", tmp + ".signed", tmp], env=env)
        if not _signed_by_owner(tmp + ".signed"):
            raise Error("signing Valve's kernel copy produced no owner signature")
        os.replace(tmp + ".signed", out)
    finally:
        for f in (tmp, tmp + ".signed"):
            if os.path.exists(f):
                os.unlink(f)
    log(f"signed a copy of Valve's kernel ({info['kernel']}) with your db key")
    return out


def owner_db_cert():
    p = os.path.join(STATE, "sbctl", "keys", "db", "db.pem")
    if not os.path.exists(p):
        return None
    import base64
    import re
    pem = read_text(p)
    m = re.search(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem, re.S)
    return base64.b64decode("".join(m.group(1).split())) if m else None


def _signed_by_owner(path):
    cert = owner_db_cert()
    with open(path, "rb") as f:
        blobs = efi.authenticode_blobs(f.read())
    return bool(blobs and cert and any(cert in b for b in blobs))


def plan_entries(cfg, st, info, home_uuid, state_rel):
    kernels = artifacts.installed_kernels()
    if not kernels:
        raise Error("no EAC kernel is installed yet: run `eacsteam setup`")
    active = active_kernel_id(cfg, st)
    order = [k for k in kernels if k["id"] == active] + [k for k in kernels if k["id"] != active]
    slot = info["slot"]
    valve_initrds = [(info["files_uuid"], p) for p in info["initrds"]]
    entries = []
    for k in order:
        summary = ensure_addon(k, cfg)
        lsm = cfg["LSM"]
        args = bootcfg.eac_args(info["args"], lsm, [os.path.basename(m).split(".ko")[0] for m in summary["modules"]],
                                cfg.get("EXTRA_EAC_ARGS", ""))
        kdir_rel = f"{state_rel}/store/kernels/{k['id']}"
        entries.append({
            "id": "eac" if k["id"] == active else f"eac-{k['id']}",
            "title": f"SteamOS EAC - {k['title']} (image {slot})",
            "kernel_fs_uuid": home_uuid,
            "kernel": f"{kdir_rel}/vmlinuz",
            "args": args,
            "initrds": valve_initrds + [(home_uuid, f"{kdir_rel}/initrd-addon.cpio")],
            "kernel_id": k["id"],
        })
    if sb_entry_wanted(cfg):
        signed = signed_valve_kernel(info)
        rel = f"{state_rel}/boot/sb/{os.path.basename(signed)}"
        entries.insert(1 if cfg["DEFAULT_ENTRY"] != "sb" else 0, {
            "id": "sb",
            "title": f"SteamOS - Valve kernel, Secure Boot (image {slot})",
            "kernel_fs_uuid": home_uuid,
            "kernel": rel,
            "args": bootcfg.sb_args(info["args"]),
            "initrds": valve_initrds,
        })
    return entries


def describe_plan():
    """Read-only preview of the menu `sync` would write (for dry runs): what
    Valve boots for the next image and the EAC entry's command line."""
    cfg = load_config()
    home_uuid, state_rel = home_location()
    slot = steamos.selected_slot()
    info = steamos.slot_boot_info(slot, stash=False)
    args = bootcfg.eac_args(info["args"], cfg["LSM"], cfg["EARLY_MODULES"].split(), cfg.get("EXTRA_EAC_ARGS", ""))
    removed = [a for a in info["args"] if a not in args]
    added = [a for a in args if a not in info["args"]]
    return (f"write the boot menu to {boot_dir()}/grub.cfg for image {slot}:\n"
            f"      Valve boots {info['kernel']} + {', '.join(info['initrds'])} (on {info['files_on']}-{slot})\n"
            f"      Valve's arguments: {' '.join(info['args'])}\n"
            f"      EAC entry drops:   {' '.join(removed) or '-'}\n"
            f"      EAC entry adds:    {' '.join(added)}")


def sync(settle=0, quiet_if_deferred=False):
    """Returns a status dict (also stored in state.json)."""
    cfg = load_config()
    st = load_state()
    if settle:
        log(f"waiting {settle}s for SteamOS to finish writing its boot configuration")
        time.sleep(settle)
    if steamos.update_in_progress():
        msg = "a SteamOS update is running; sync deferred (the timer retries)"
        (log if quiet_if_deferred else warn)(msg)
        st["last_sync"] = {"time": int(time.time()), "ok": None, "message": msg}
        save_state(st)
        return st["last_sync"]
    try:
        home_uuid, state_rel = home_location()
        slot = steamos.selected_slot()
        info = steamos.slot_boot_info(slot)
        entries = plan_entries(cfg, st, info, home_uuid, state_rel)
        ids = [e["id"] for e in entries]
        default = cfg["DEFAULT_ENTRY"] if cfg["DEFAULT_ENTRY"] in ids else ids[0]
        text = bootcfg.menu(entries, default, cfg["TIMEOUT"], state_rel, home_uuid)
        cfg_path = os.path.join(boot_dir(), "grub.cfg")
        if read_text(cfg_path) != text:
            if os.path.exists(cfg_path):
                atomic_copy(cfg_path, cfg_path + ".prev")
            atomic_write(cfg_path, text)
            log(f"menu updated for image {slot}: {', '.join(ids)}")
        else:
            log(f"menu already up to date for image {slot}")
        if not os.path.exists(os.path.join(boot_dir(), "grubenv")):
            atomic_write(os.path.join(boot_dir(), "grubenv"), bootcfg.grubenv({"next_entry": ""}))
        _prune(text)
        st["last_sync"] = {
            "time": int(time.time()), "ok": True, "slot": slot, "entries": ids, "default": default,
            "valve_kernel": info["kernel"], "valve_kernel_sha256": info["kernel_sha256"],
            "valve_args": info["args"],
        }
        st["active_kernel"] = active_kernel_id(cfg, st)
    except Error as e:
        warn(f"sync failed, the previous menu is unchanged: {e}")
        st["last_sync"] = {"time": int(time.time()), "ok": False, "message": str(e)}
        save_state(st)
        raise
    finally:
        stash = os.path.join(STATE, "cache", "stash")
        shutil.rmtree(stash, ignore_errors=True)
    save_state(st)
    return st["last_sync"]


def _prune(current):
    """Delete signed Valve-kernel copies no menu (current or previous) uses."""
    prev = read_text(os.path.join(boot_dir(), "grub.cfg.prev"), "")
    d = os.path.join(boot_dir(), "sb")
    if not os.path.isdir(d):
        return
    for f in os.listdir(d):
        if f.endswith(".efi") and f not in current and f not in prev:
            os.unlink(os.path.join(d, f))
            log(f"removed unused {f}")


def set_next(entry):
    """Make the eacsteam menu boot `entry` once (grubenv), or '' to clear."""
    path = os.path.join(boot_dir(), "grubenv")
    atomic_write(path, bootcfg.grubenv({"next_entry": entry}))


def get_next():
    data = None
    try:
        with open(os.path.join(boot_dir(), "grubenv"), "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return ""
    return bootcfg.parse_grubenv(data).get("next_entry", "")
