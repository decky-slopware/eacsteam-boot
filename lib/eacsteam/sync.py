"""`eacsteam sync`: make eacsteam's menu boot what SteamOS will boot next.

Runs after every SteamOS update (path unit on SteamOS's boot config), on every
boot, and every few hours. It is idempotent and fails closed:

  * it never runs while SteamOS is writing an image;
  * it reads Valve's own grub.cfg for the selected image, so kernel arguments,
    kernel and initramfs paths follow Valve's changes automatically;
  * on its own it writes only <ESP>/EFI/eacsteam/menu.cfg (a few KB) and, if
    the user turned on the Secure Boot entry for Valve's kernel, that entry's
    signed kernel copy. Kernels are copied to the ESP only by commands the
    user confirms (install, kernels add/select, repair); a kernel whose ESP copy
    is stale is left out of the menu, never re-copied here;
  * the new menu replaces the old one in a single rename, after every file it
    references is in place. On any error the previous menu stays as it was.
"""

import json
import re
import os
import shutil
import time

from . import artifacts, bootcfg, efi, initrd, steamos
from .common import (ESP_BOOT_REL, STATE, Error, atomic_copy, atomic_write, esp_boot_dir, esp_path, esp_room_for, fs_uuid,
                     load_config, load_state, log, mount_of, read_text, run, same_content, save_state, warn)

GRUB_FS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "vfat"}


def boot_dir():
    """Where grub's files live: eacsteam's own folder on the ESP."""
    return esp_boot_dir()


def boot_location():
    """(filesystem UUID of the ESP, eacsteam's folder as grub sees it)."""
    m = mount_of(esp_path())
    return fs_uuid(m["source"]), ESP_BOOT_REL


def esp_kernel_rel(kid):
    return f"kernels/{kid}"


def esp_kernel_files(kid):
    """[(source in STATE, destination on the ESP)] for one kernel."""
    d = os.path.join(boot_dir(), esp_kernel_rel(kid))
    return [(os.path.join(artifacts.kernel_dir(kid), "vmlinuz"), os.path.join(d, "vmlinuz")),
            (addon_path(kid), os.path.join(d, "initrd-addon.cpio"))]


def esp_kernel_stale(kid):
    """Files of kernel `kid` whose ESP copy is missing or differs."""
    return [dst for src, dst in esp_kernel_files(kid) if not same_content(src, dst)]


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


def addon_modules(kid, cfg):
    """Read-only: the module names in a kernel's built add-on (what `sync` puts in
    rd.modules-load=), or None when the add-on isn't built for the current list."""
    have = json.loads(read_text(addon_path(kid) + ".json", "null") or "null")
    want = {"modules": cfg["EARLY_MODULES"].split(), "version": 1}
    if not (os.path.exists(addon_path(kid)) and have and have.get("request") == want):
        return None
    return _module_names(have["summary"])


def _module_names(summary):
    return [os.path.basename(m).split(".ko")[0] for m in summary["modules"]]


def sb_keys_ready():
    return os.path.exists(os.path.join(STATE, "sbctl", "keys", "db", "db.key"))


def owner_db_enrolled():
    cert = owner_db_cert()
    return bool(cert and cert in efi.certs_in(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB)))


def sb_entry_wanted(cfg):
    """The Valve-kernel entry, once the owner key is enrolled in db. Before that its signature
    means nothing to the firmware, so it's left out (setup keeps working towards it)."""
    if cfg.get("SB_ENTRY", "auto") == "no" or not sb_keys_ready():
        return False
    if not owner_db_enrolled():
        if cfg.get("SB_ENTRY") == "yes":
            log("the Valve-kernel Secure Boot entry is added once your key is enrolled")
        return False
    return True


def signed_valve_kernel(info):
    """A copy of Valve's kernel signed with the owner's db key, by content hash.

    Valve's own file is never modified: the copy is stashed while the slot's
    partition is mounted read-only, signed in STATE/cache, then copied to
    <ESP>/EFI/eacsteam/sb/ (only with SB_ENTRY=yes).
    """
    d = os.path.join(boot_dir(), "sb")
    name = f"valve-{info['kernel_sha256'][:16]}.efi"
    out = os.path.join(d, name)
    if os.path.exists(out) and _signed_by_owner(out):
        return out
    argv, env = artifacts.sbctl_cmd()
    work = os.path.join(STATE, "cache", "sb-sign")
    os.makedirs(work, exist_ok=True)
    tmp = os.path.join(work, name + ".tmp")
    shutil.copyfile(info["kernel_bytes_path"], tmp)
    try:
        run([*argv, "sign", "-o", tmp + ".signed", tmp], env=env)
        if not _signed_by_owner(tmp + ".signed"):
            raise Error("signing Valve's kernel copy produced no owner signature")
        # Old copies are pruned after the new menu is in place; count them as freed.
        old = sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d)) if os.path.isdir(d) else 0
        esp_room_for(os.path.getsize(tmp + ".signed"), replacing=old)
        os.makedirs(d, exist_ok=True)
        atomic_copy(tmp + ".signed", out)
        if not _signed_by_owner(out):
            raise Error(f"{out} doesn't read back correctly")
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


def plan_entries(cfg, st, info, boot_uuid, boot_rel, check_esp=True):
    kernels = artifacts.installed_kernels()
    if not kernels:
        raise Error("no EAC kernel is installed yet: run `eacsteam setup`")
    active = active_kernel_id(cfg, st)
    order = [k for k in kernels if k["id"] == active] + [k for k in kernels if k["id"] != active]
    for k in order:
        ensure_addon(k, cfg)
    if check_esp:
        stale = {k["id"] for k in order if esp_kernel_stale(k["id"])}
        if active in stale:
            raise Error(f"the ESP copy of kernel {active} is missing or out of date: run "
                        "`sudo eacsteam repair --apply` to copy it (sync never writes kernels on its own)")
        for kid in sorted(stale):
            warn(f"kernel {kid} left out of the menu: its ESP copy is out of date (`sudo eacsteam repair --apply`)")
        order = [k for k in order if k["id"] not in stale]
    slot = info["slot"]
    valve_initrds = [(info["files_uuid"], p) for p in info["initrds"]]
    entries = []
    for k in order:
        summary = ensure_addon(k, cfg)
        lsm = cfg["LSM"]
        args = bootcfg.eac_args(info["args"], lsm, _module_names(summary), cfg.get("EXTRA_EAC_ARGS", ""))
        kdir_rel = f"{boot_rel}/{esp_kernel_rel(k['id'])}"
        entries.append({
            "id": "eac" if k["id"] == active else f"eac-{k['id']}",
            "title": f"SteamOS EAC - {k['title']} (image {slot})",
            "kernel_fs_uuid": boot_uuid,
            "kernel": f"{kdir_rel}/vmlinuz",
            "args": args,
            "initrds": valve_initrds + [(boot_uuid, f"{kdir_rel}/initrd-addon.cpio")],
            "kernel_id": k["id"],
        })
    if sb_entry_wanted(cfg):
        signed = signed_valve_kernel(info)
        rel = f"{boot_rel}/sb/{os.path.basename(signed)}"
        entries.insert(1 if cfg["DEFAULT_ENTRY"] != "sb" else 0, {
            "id": "sb",
            "title": f"SteamOS - Valve kernel, Secure Boot (image {slot})",
            "kernel_fs_uuid": boot_uuid,
            "kernel": rel,
            "args": bootcfg.sb_args(info["args"]),
            "initrds": valve_initrds,
        })
    return entries


def describe_plan():
    """Read-only preview of the menu `sync` would write (for dry runs): what
    Valve boots for the next image and the EAC entry's command line."""
    cfg = load_config()
    slot = steamos.selected_slot()
    info = steamos.slot_boot_info(slot, stash=False)
    # Same module list as `sync`: the built add-on's (only modules this kernel
    # has as files; built-ins drop out). Before the first build: the requested list.
    mods = None
    try:
        kid = active_kernel_id(cfg, load_state())
        mods = addon_modules(kid, cfg) if kid else None
    except (Error, OSError, ValueError, KeyError):
        pass
    if mods is None:
        mods = cfg["EARLY_MODULES"].split()
    args = bootcfg.eac_args(info["args"], cfg["LSM"], mods, cfg.get("EXTRA_EAC_ARGS", ""))
    removed = [a for a in info["args"] if a not in args]
    added = [a for a in args if a not in info["args"]]
    return (f"write the boot menu to {boot_dir()}/menu.cfg for image {slot}:\n"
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
        boot_uuid, boot_rel = boot_location()
        if not os.path.isdir(boot_dir()):
            raise Error(f"{boot_dir()} doesn't exist: run `sudo eacsteam install --apply` first")
        slot = steamos.selected_slot()
        info = steamos.slot_boot_info(slot)
        entries = plan_entries(cfg, st, info, boot_uuid, boot_rel)
        ids = [e["id"] for e in entries]
        default = cfg["DEFAULT_ENTRY"] if cfg["DEFAULT_ENTRY"] in ids else ids[0]
        text = bootcfg.menu(entries, default, cfg["TIMEOUT"], boot_rel, boot_uuid)
        cfg_path = os.path.join(boot_dir(), "menu.cfg")
        if read_text(cfg_path) != text:
            esp_room_for(len(text.encode()))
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
    d = os.path.join(boot_dir(), "sb")
    if not os.path.isdir(d):
        return
    for f in os.listdir(d):
        if f.endswith(".efi") and f not in current:
            os.unlink(os.path.join(d, f))
            log(f"removed unused {f}")


def set_next(entry):
    """Make the eacsteam menu boot `entry` once (grubenv), or '' to clear."""
    if get_next() == entry and os.path.exists(os.path.join(boot_dir(), "grubenv")):
        return   # unchanged: don't write the ESP
    path = os.path.join(boot_dir(), "grubenv")
    atomic_write(path, bootcfg.grubenv({"next_entry": entry}))


def menu_entries():
    """Entry ids in the menu.cfg that's on the ESP now (not what the last sync remembered)."""
    try:
        with open(os.path.join(boot_dir(), "menu.cfg")) as f:
            return re.findall(r"^menuentry .* --id '?([A-Za-z0-9_-]+)'? \{", f.read(), re.M)
    except (OSError, Error):
        return []


def get_next():
    data = None
    try:
        with open(os.path.join(boot_dir(), "grubenv"), "rb") as f:
            data = f.read()
    except (OSError, Error):
        return ""
    return bootcfg.parse_grubenv(data).get("next_entry", "")
