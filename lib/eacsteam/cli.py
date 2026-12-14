"""Command line for eacsteam. `eacsteam setup` is the guided path for everyone."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

from . import __version__, artifacts, check, eac, efi, epic, install, mok, mounts, secureboot, selfupdate, steamos, sync
from .common import (BOOT_LABEL, STATE, Actions, Error, confirm, esp_path, load_config, load_state, lock, log,
                     require_root, run, save_config_value, save_state, set_quiet, step, warn, steam_deck, STEAM_DECK_WARNING, set_preconfirmed)


def out(args, data, text=None):
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True, default=str))
    elif text is not None:
        print(text)


# --- status -----------------------------------------------------------------------------------


def gather_status():
    st = load_state()
    cfg = load_config()
    sb = efi.secure_boot_state()
    try:
        esp = esp_path()
    except Error:
        esp = None
    entries = install.our_entries() if os.path.isdir(efi.EFIVARS) else []
    order = efi.boot_order() if os.path.isdir(efi.EFIVARS) else []
    return {
        "version": __version__,
        "state_dir": STATE,
        "booted": mounts.booted_entry(),
        "secure_boot": sb["secure_boot"],
        "setup_mode": sb["setup_mode"],
        "sb_keys_created": secureboot.keys_exist(),
        "esp": esp,
        "esp_installed": bool(esp and os.path.isdir(install.esp_dir(esp))),
        "esp_free_mib": shutil.disk_usage(esp).free >> 20 if esp else None,
        "esp_used_by_eacsteam_mib": (sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in
                                         os.walk(install.esp_dir(esp)) for f in fs) >> 20)
                                    if esp and os.path.isdir(install.esp_dir(esp)) else 0,
        "boot_entry": [{"num": f"{e['num']:04X}", "in_order": e["num"] in order,
                        "position": order.index(e["num"]) if e["num"] in order else None} for e in entries],
        "etc_problems": install.etc_problems(esp) if esp else None,
        "kernels": [{"id": k["id"], "kver": k["kver"], "trust": k["trust"], "title": k.get("title", k["id"])}
                    for k in artifacts.installed_kernels()],
        "active_kernel": sync.active_kernel_id(cfg, st) if artifacts.installed_kernels() else None,
        "last_sync": st.get("last_sync"),
        "next_boot": sync.get_next(),
        "mok_pending": mok.pending() if os.path.isdir(efi.EFIVARS) else False,
        "mok_enrolled": active_mok_enrolled(cfg, st),
        "setup_step": st.get("setup_step"),
        "setup_failed": st.get("setup_failed"),
        "last_check": st.get("last_check"),
        "steam_deck": steam_deck(),
        "menu_entries": _safe(sync.menu_entries) or [],
        "boot_files_version": st.get("boot_files_version"),
        "firmware_default": _safe(lambda: {"eacsteam": cfg["DEFAULT_ENTRY"]}.get(install.firmware_default(),
                                                                                 install.firmware_default()))
                            if entries else None,
        "boot_update_needed": _safe(lambda: boot_files_outdated(esp)) if esp and entries else False,
    }


def journey(s=None):
    """Where setup stands and the one thing to do next, for `status` and the Decky plugin.
    Steps: install, key, secure-boot, eac, epic, play. Each next action is one the plugin can
    run directly (setup, own-keys-clear, reboot-bios, reboot-eac, switch-desktop, play)."""
    s = s or gather_status()
    cfg = load_config()
    st = load_state()
    ep = epic.status() if _safe(lambda: epic.desktop_user()) else {"installed": False, "fortnite_dir": None}
    ea = _safe(eac.status) or {}
    installed = bool(s["esp_installed"] and s["boot_entry"] and s["kernels"])
    trust = next((k["trust"] for k in s["kernels"] if k["id"] == s["active_kernel"]), None)
    mok_needed = trust == "mok" and not s["mok_enrolled"] and not s["mok_pending"] and \
        not (s["mok_enrolled"] is None and st.get("mok_queued"))
    sbs = _safe(secureboot.status) or {}
    mode = _safe(lambda: secureboot.key_mode(cfg, trust, sbs)) if trust and sbs else None
    eac_ok = bool(ea.get("standalone") and ea.get("user_authorized"))
    checks = (s.get("last_check") or {}).get("results") or []
    failed = [c for c in checks if c["status"] == "fail"]
    steps = {
        "install": installed,
        "key": installed and (mode == "factory" or (bool(sbs.get("owner_db_enrolled")) and
                                                    (not s["setup_mode"] or bool(sbs.get("owner_pk_enrolled"))))) and
               (trust != "mok" or bool(s["mok_enrolled"]) or (s["mok_enrolled"] is None and bool(st.get("mok_queued"))
                                                               and not s["mok_pending"])),
        "secure-boot": bool(s["secure_boot"]),
        "eac": eac_ok,
        "epic": bool(ep.get("installed") and ep.get("fortnite_dir")),
    }

    def nxt(step, action, title, detail):
        if s.get("steam_deck") and not installed:
            step, action, title, detail = "install", "unsupported", f"Not for the {s['steam_deck']}", \
                STEAM_DECK_WARNING
        return {"step": step, "action": action, "title": title, "detail": detail,
                "steps": steps, "key_mode": mode, "fortnite_dir": ep.get("fortnite_dir"),
                "epic_installed": bool(ep.get("installed")), "eac_ready": eac_ok,
                "failed_checks": [c["requirement"] for c in failed]}

    if not installed or not ep.get("installed") or not eac_ok or mok_needed:
        return nxt("install", "setup", "Set up eacsteam" if not installed else "Finish setting up",
                   "Installs the signed boot entry, the Epic Games Launcher and Easy Anti-Cheat"
                   + (", and asks for a one-time password for the kernel's key" if mok_needed else "") + ".")
    if s.get("boot_update_needed"):
        return nxt("install", "repair", "Update the boot files",
                   f"eacsteam is now {s['version']}. Refresh its boot files and menu to match "
                   "(a dry run shows exactly what changes).")
    if s["setup_mode"] and sbs.get("owner_pk_enrolled"):
        return nxt("secure-boot", "reboot-bios", "Turn Secure Boot on",
                   "Your keys are enrolled; the firmware applies them at the next restart. Restarts into the "
                   "BIOS: turn Secure Boot on, save.")
    if s["setup_mode"] and (mode == "owner" or sbs.get("owner_db_enrolled")):
        return nxt("key", "setup", "Finish enrolling your keys",
                   "The firmware is still in Setup Mode (everything boots). Run setup again to enroll "
                   "the rest; it picks up where it stopped.")
    if mode == "owner" and not sbs.get("owner_db_enrolled"):
        if not s["setup_mode"]:
            return nxt("key", "own-keys-clear", "Clear the factory keys",
                       "Restart into the BIOS, clear the Secure Boot keys once. Everything is backed up first.")
        return nxt("key", "setup", "Enroll your keys", "The firmware is in Setup Mode: enroll Microsoft's, "
                   "the vendor's and your own keys.")
    if not s["secure_boot"]:
        return nxt("secure-boot", "reboot-bios", "Turn Secure Boot on",
                   "Restarts into the BIOS. Turn Secure Boot on, save, and it starts SteamOS + EAC."
                   + (" A blue screen asks you to confirm the key (needs a USB keyboard)." if s["mok_pending"] else ""))
    if s["mok_pending"]:
        return nxt("key", "reboot-eac", "Confirm the kernel's key",
                   "Restart into SteamOS + EAC; a blue screen asks for your one-time password (USB keyboard).")
    if s["booted"] != "eac":
        return nxt("play", "reboot-eac", "Restart into SteamOS + EAC", "Anti-cheat games only run there.")
    if failed:
        return nxt("play", "check", "Something doesn't pass",
                   "Failing: " + ", ".join(c["requirement"] for c in failed))
    if not ep.get("fortnite_dir"):
        return nxt("epic", "switch-desktop", "Sign in to Epic and install Fortnite",
                   "Switch to Desktop Mode, open Epic Games Launcher, sign in and install Fortnite.")
    return nxt("play", "play", "Ready", "Everything Epic checks for passes on this boot.")


def _safe(fn):
    try:
        return fn()
    except Exception:  # status must never fail because one part can't be read
        return None


def active_mok_enrolled(cfg, st):
    """For a MOK-trusted active kernel: True/False, or None when unknown (no shim in
    this boot's chain) or not applicable."""
    try:
        kid = sync.active_kernel_id(cfg, st) if artifacts.installed_kernels() else None
        if not kid or not os.path.isdir(efi.EFIVARS):
            return None
        meta = artifacts.kernel_meta(kid)
        if meta["trust"] != "mok":
            return None
        with open(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"), "rb") as f:
            return mok.is_enrolled(f.read())
    except (Error, OSError, KeyError):
        return None


def cmd_play(args):
    from . import play
    if args.check:
        problem = play.preflight()
        out(args, problem or {"ok": True}, problem["message"] if problem else "ready")
        return 1 if problem else 0
    play.play()


def cmd_egl_watch(args):
    from . import eglwatch
    eglwatch.watch()


def cmd_switch_desktop(args):
    """Game Mode -> Desktop Mode, as the session's user."""
    require_root()
    u = epic.desktop_user()
    run(["systemd-run", f"--machine={u.pw_name}@.host", "--user", "--collect", "--quiet",
         "steamos-session-select", "plasma"])


def cmd_status(args):
    s = gather_status()
    lines = [
        f"eacsteam {s['version']}  (state in {s['state_dir']})",
        f"booted entry:    {({'eac': 'SteamOS + EAC', 'sb': 'SteamOS (Secure Boot)'}).get(s['booted'], 'SteamOS')}",
        f"Secure Boot:     {fmt_bool(s['secure_boot'])}" + ("  (Setup Mode)" if s["setup_mode"] else ""),
        f"own SB keys:     {'created' if s['sb_keys_created'] else 'not yet'}",
        f"ESP files:       {'installed' if s['esp_installed'] else 'not installed'} ({s['esp'] or 'ESP not found'})"
        + (f", eacsteam uses {s['esp_used_by_eacsteam_mib']} MiB, {s['esp_free_mib']} MiB free" if s["esp"] else ""),
        f"firmware entry:  {', '.join('Boot' + e['num'] for e in s['boot_entry']) or 'none'}",
        f"kernels:         {', '.join(k['id'] for k in s['kernels']) or 'none'}  (active: {s['active_kernel']})",
    ]
    ls = s["last_sync"] or {}
    if ls:
        lines.append(f"last menu sync:  {'ok' if ls.get('ok') else 'deferred' if ls.get('ok') is None else 'FAILED'}"
                     f" {ls.get('message', '')} {('image ' + ls['slot']) if ls.get('slot') else ''}")
    if s["etc_problems"]:
        lines.append(f"needs repair:    {len(s['etc_problems'])} file(s) in /etc (run `sudo eacsteam repair --apply`)")
    s["next"] = journey(s)
    s["progress"] = _safe(lambda: setup_progress(s)) or []
    n = s["next"]
    if os.geteuid() != 0:
        lines.append("(not root: some of eacsteam's state can't be read; `sudo eacsteam status` shows all)")
    else:
        lines.append(f"next:            {n['title']}: {n['detail']}")
    out(args, s, "\n".join(lines))


def fmt_bool(v):
    return {True: "on", False: "off", None: "unknown"}[v]


# --- fetch / kernels --------------------------------------------------------------------------


def cmd_fetch(args):
    require_root()
    with lock():
        artifacts.fetch_chain()
        artifacts.fetch_tools()
        cfg = load_config()
        if args.kernel:
            kid = args.kernel
        elif artifacts.installed_kernels():
            kid = sync.active_kernel_id(cfg, load_state())
        else:
            kid = default_kernel()
        if not os.path.isdir(artifacts.kernel_dir(kid)):
            artifacts.fetch_kernel(kid, extra_kmods=extra_kmods(cfg, kid))
    log("everything downloaded and verified")


def default_kernel():
    p = artifacts.pins()
    return p.get("default_kernel") or next(iter(p["kernels"]))


def extra_kmods(cfg, kid):
    return cfg["BAZZITE_EXTRA_KMODS"].split() if kid.startswith("bazzite") else []


def cmd_kernels(args):
    cfg = load_config()
    st = load_state()
    if args.action == "list":
        ks = artifacts.installed_kernels()
        active = sync.active_kernel_id(cfg, st) if ks else None
        out(args, {"installed": ks, "active": active},
            "\n".join(f"{'*' if k['id'] == active else ' '} {k['id']:<36} {k['kver']:<32} trust={k['trust']}"
                      for k in ks) or "no kernels installed")
    elif args.action == "available":
        pinned = [{"id": k, "pinned": True, **{x: v[x] for x in ("title",) if x in v}}
                  for k, v in artifacts.pins()["kernels"].items()]
        found = artifacts.discover() if args.online else []
        out(args, {"pinned": pinned, "discovered": found},
            "\n".join([f"  {k['id']}  (pinned)" for k in pinned] +
                      [f"  {k['id']}  (newer, unpinned: add with --allow-unpinned)" for k in found]))
    elif args.action in ("add", "remove", "use") and not args.apply:
        verb = {"add": f"download and verify {args.id}, copy it to the ESP's eacsteam folder and add it to "
                       "the boot menu",
                "remove": f"take {args.id} out of the boot menu, then delete its files (ESP copy included)",
                "use": f"make {args.id} the EAC entry's kernel (copies it to the ESP if needed) and "
                          "rewrite the boot menu"}[args.action]
        print(f"  [dry run] {verb}", file=sys.stderr)
        print("\nThat was a dry run. Run again with --apply to do it.")
    elif args.action == "add":
        require_root()
        with lock():
            spec = None
            if args.id not in artifacts.pins()["kernels"]:
                if not args.allow_unpinned:
                    raise Error(f"{args.id} isn't pinned; re-run with --allow-unpinned to trust the vendor's "
                                "signature check alone")
                spec = next((k["spec"] for k in artifacts.discover() if k["id"] == args.id), None)
                if spec is None:
                    raise Error(f"no kernel called {args.id}; see `eacsteam kernel available --online`")
            artifacts.fetch_kernel(args.id, spec, extra_kmods(cfg, args.id))
            warn_trust(args.id)
            install.install_esp_kernels(Actions(True), [args.id], True)
            sync.sync()
    elif args.action == "remove":
        require_root()
        with lock():
            if args.id == sync.active_kernel_id(cfg, st) and len(artifacts.installed_kernels()) == 1:
                raise Error("that's the only kernel; add another one first")
            artifacts.remove_kernel(args.id)
            if st.get("active_kernel") == args.id:
                st.pop("active_kernel")
                save_state(st)
            sync.sync()   # menu without it first, then its files
            install.remove_esp_kernel(Actions(True), args.id)
    elif args.action == "use":
        require_root()
        if args.id not in {k["id"] for k in artifacts.installed_kernels()}:
            raise Error(f"{args.id} isn't installed (`eacsteam kernel add {args.id} --apply`)")
        with lock():
            install.install_esp_kernels(Actions(True), [args.id], True)
            st["active_kernel"] = args.id
            save_state(st)
            warn_trust(args.id)
            sync.sync()


def warn_trust(kid):
    meta = artifacts.kernel_meta(kid)
    if meta["trust"] == "mok" and mok.is_enrolled(open(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"),
                                                       "rb").read()) is False:
        warn(f"{kid} needs its vendor's MOK enrolled: run `sudo eacsteam keys mok`")
    if meta["trust"] == "db" and not secureboot.status()["cachyos_ca_enrolled"]:
        warn(f"{kid} needs the CachyOS EAC CA in db: enroll keys with `sudo eacsteam keys enroll --with-cachyos-ca`")


# --- install / repair / uninstall / sync ----------------------------------------------------------


def cmd_install(args):
    require_root()
    acts = Actions(args.apply)
    with lock():
        do_install(acts, args.yes)
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


def do_install(acts, assume_yes):
    esp = esp_path()
    step("Installing eacsteam's code to /home")
    install.install_release(acts)
    step("Downloading and verifying shim, grub and the kernel")
    if acts.apply:
        artifacts.fetch_chain()
        artifacts.fetch_tools()
        if not artifacts.installed_kernels():
            kid = default_kernel()
            artifacts.fetch_kernel(kid, extra_kmods=extra_kmods(load_config(), kid))
    else:
        for line in artifacts.fetch_plan(None if artifacts.installed_kernels() else default_kernel()):
            print(f"  [dry run] {line}", file=sys.stderr)
    step("Installing systemd units and the SteamOS keep list in /etc")
    install.install_etc(acts, esp)
    step("Installing the boot loader on the ESP")
    install.install_esp(acts, esp, assume_yes)
    step("Copying the EAC kernel to the ESP")
    if artifacts.installed_kernels():
        install.install_esp_kernels(acts, [sync.active_kernel_id(load_config(), load_state())], assume_yes)
    else:
        print("  [dry run] copy the downloaded kernel (~20 MiB: vmlinuz + initrd add-on) to "
              f"{install.esp_dir(esp)}/kernels/ (asks first)", file=sys.stderr)
    step("Writing the boot menu to the ESP")
    if acts.apply:
        sync.sync()
        install.remove_old_home_boot(acts)
    else:
        try:
            print("  [dry run] " + sync.describe_plan(), file=sys.stderr)
        except Error as e:
            # Read-only preview; the real run stops here instead of writing a bad menu.
            print(f"  [dry run] PROBLEM: {e}", file=sys.stderr)
        install.remove_old_home_boot(acts)
    step("Adding the firmware boot entry")
    install.install_boot_entry(acts, esp, assume_yes)
    if acts.apply:
        mark_boot_files_current()


def cmd_repair(args):
    """Put back anything missing (after a SteamOS update dropped /etc files, say)."""
    require_root()
    acts = Actions(args.apply)
    with lock():
        esp = esp_path()
        install.install_etc(acts, esp)
        if args.etc_only:
            return
        if install.load_manifest().get("esp_files"):
            install.install_esp(acts, esp, args.yes)
            if artifacts.installed_kernels():
                install.install_esp_kernels(acts, [k["id"] for k in artifacts.installed_kernels()], args.yes)
            if acts.apply:
                sync.sync()
            install.remove_old_home_boot(acts)
            install.install_boot_entry(acts, esp, args.yes)
        if acts.apply:
            sync.sync()
            mark_boot_files_current()
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


def boot_files_outdated(esp):
    """True when eacsteam's files on the ESP differ from what this version installs: the
    boot loader, its stub, or a kernel. The menu isn't counted, sync rewrites it by itself."""
    if not os.path.isdir(install.esp_dir(esp)):
        return False
    if install.esp_problems(esp, install.esp_stub_text(esp)):
        return True
    return any(sync.esp_kernel_stale(k["id"]) for k in artifacts.installed_kernels())


def mark_boot_files_current():
    st = load_state()
    st["boot_files_version"] = __version__
    save_state(st)


def cmd_uninstall(args):
    require_root()
    acts = Actions(args.apply)
    if args.apply and not confirm("Remove eacsteam's boot entry, ESP folder and units?", args.yes):
        raise Error("cancelled")
    with lock():
        install.uninstall(acts, purge=args.purge, assume_yes=args.yes)
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


def cmd_sync(args):
    require_root()
    if args.unit:
        set_quiet(False)
    with lock():
        r = sync.sync(settle=args.settle, quiet_if_deferred=args.unit)
    out(args, r)


def cmd_eac_boot_early(args):
    require_root()
    mounts.eac_boot_early()


def cmd_eac_boot_setup(args):
    require_root()
    mounts.eac_boot_setup()


def cmd_boot_done(args):
    """Runs late in every boot: clear the one-shot choice and look for drift."""
    require_root()
    try:
        if sync.get_next():
            sync.set_next("")
    except OSError as e:
        warn(f"couldn't clear the one-shot boot choice: {e}")
    if mounts.booted_entry() == "eac":
        # Finish the guided setup by itself on the first EAC boot (the user needn't
        # re-run anything): record Epic's checks for `status` and the Decky plugin.
        try:
            res = check.run_checks()
            st = load_state()
            st["last_check"] = {"time": int(time.time()), "results": res}
            if all(x["status"] == check.PASS for x in res):
                if st.get("setup_step") != "done":
                    log("setup finished: all of Epic's requirements pass on this boot")
                st["setup_step"] = "done"
            save_state(st)
        except Exception as e:  # never fail the boot unit over this
            warn(f"couldn't run the checks: {e}")
    try:
        problems = install.etc_problems(esp_path())
        if problems:
            warn(f"{len(problems)} eacsteam file(s) in /etc are missing or changed; repairing")
            install.install_etc(Actions(True), esp_path())
    except Error as e:
        warn(str(e))


# --- boot choice ----------------------------------------------------------------------------------


def cmd_boot(args):
    require_root()
    with lock():
        target = args.target
        sb = efi.secure_boot_state()["secure_boot"]
        if target == "stock":
            if sb and not args.force:
                raise Error("Secure Boot is on, and SteamOS's own boot loader isn't signed: it wouldn't start. "
                            "Use `eacsteam restart secure --later` for the Valve kernel under Secure Boot, or turn Secure Boot "
                            "off in the BIOS.")
            steam = [e for e in efi.boot_entries() if "steamos" in e["path"].lower() and e not in install.our_entries()]
            if not steam:
                raise Error("SteamOS's firmware entry wasn't found")
            sync.set_next("")
            run(["efibootmgr", "--bootnext", f"{steam[0]['num']:04X}"])
            log(f"next boot: stock SteamOS (Boot{steam[0]['num']:04X})")
        else:
            ours = install.our_entries()
            if not ours:
                raise Error("eacsteam isn't installed (`sudo eacsteam setup`)")
            ids = sync.menu_entries()
            if target not in ids:
                raise Error(f"the boot menu has no '{target}' entry (have: {', '.join(ids) or 'none'})"
                            + ("; the Valve-kernel entry needs your own keys" if target == "sb" else ""))
            sync.set_next(target)
            run(["efibootmgr", "--bootnext", f"{ours[0]['num']:04X}"])
            log(f"next boot: {target} (once; afterwards the normal default applies)")
    if args.firmware_setup:
        # keys may get cleared in there: never go without a current backup
        d = secureboot.backup_vars()
        log(f"Secure Boot keys backed up ({d})")
        run(["systemctl", "reboot", "--firmware-setup"])
    elif args.reboot:
        run(["systemctl", "reboot"])


def cmd_default(args):
    """What the device starts on power-on: eac, sb (eacsteam's entry first in BootOrder, and
    that entry picked in eacsteam's menu) or stock (SteamOS's own entry first again)."""
    require_root()
    acts = Actions(args.apply)
    target = args.entry
    with lock():
        if target in ("eac", "sb"):
            ids = sync.menu_entries()
            if target not in ids:
                raise Error(f"the boot menu has no '{target}' entry (have: {', '.join(ids) or 'none'})"
                            + ("; the Valve-kernel entry needs your own keys" if target == "sb" else ""))
            label = {"eac": "SteamOS + EAC", "sb": "SteamOS (Secure Boot)"}[target]
            if load_config()["DEFAULT_ENTRY"] != target:
                def menu():
                    save_config_value("DEFAULT_ENTRY", target)
                    sync.sync()
                acts.do(f"make '{label}' the default in eacsteam's menu", menu)
            install.set_firmware_default(acts, "eacsteam")
        else:
            install.set_firmware_default(acts, "stock")
            if efi.secure_boot_state()["secure_boot"]:
                warn("Secure Boot is on, and SteamOS's own loader isn't signed: on power-on the firmware "
                     "skips it and starts the next entry until Secure Boot is turned off")
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


# --- Secure Boot / MOK ------------------------------------------------------------------------


def cmd_sb(args):
    if args.action == "status":
        s = secureboot.status()
        s["backups"] = [os.path.basename(d) for d, _ in secureboot.backups()]
        s["vendor_certs_to_keep"] = {k: [efi.common_name(d) for d in v] for k, v in secureboot.vendor_certs().items()}
        out(args, s, "\n".join(f"{k:<20} {v}" for k, v in s.items()))
        return
    require_root()
    acts = Actions(args.apply)
    with lock():
        if args.action == "create":
            secureboot.create_keys(acts)
        elif args.action == "enroll":
            secureboot.enroll(acts, with_cachyos_ca=args.with_cachyos_ca, assume_yes=args.yes,
                              keep_vendor=load_config().get("SB_KEEP_VENDOR_CERTS", "yes") != "no")
        elif args.action == "own":
            def switch():
                save_config_value("SB_KEYS", "owner")
                save_config_value("SB_ENTRY", "yes")
            acts.do("use your own Secure Boot keys (SB_KEYS=owner) and add the Valve-kernel Secure Boot "
                    "entry (SB_ENTRY=yes: a signed ~15 MB copy of Valve's kernel on the ESP, refreshed "
                    "after SteamOS updates)", switch)
            if args.apply:
                print("\nNext: `sudo eacsteam setup --apply` creates your keys and guides you through "
                      "clearing the factory keys once.")
        elif args.action == "backup":
            acts.do("save every Secure Boot variable to " + secureboot.backup_root(),
                    secureboot.backup_vars, True)
        elif args.action == "mok":
            kid = sync.active_kernel_id(load_config(), load_state())
            cert = os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der")
            if not os.path.exists(cert):
                raise Error(f"{kid} doesn't use a MOK")
            if mok.request_enroll(cert, acts):
                boot_next_ours(acts)
        elif args.action == "mok-cancel":
            mok.cancel_request(acts)
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


def cmd_check(args):
    res = check.run_checks()
    out(args, res, check.format_results(res))
    return 0 if all(r["status"] in (check.PASS, check.WARN) for r in res) else 1


def cmd_eac(args):
    if args.action == "status":
        st = eac.status()
        lines = [f"running EAC entry:  {'yes' if st['booted_eac'] else 'no'}",
                 f"service:            {'installed' if st['standalone'] else 'not installed'}"
                 + (f" (user {'authorized' if st['user_authorized'] else 'NOT authorized'})" if st["standalone"] else ""),
                 "units:              " + (", ".join(f"{u['unit']} ({u['enabled']}, {u['active']})" for u in st["units"])
                                          or "-")]
        out(args, st, "\n".join(lines))
        return
    require_root()
    acts = Actions(args.apply)
    {"install": eac.install, "remove": eac.uninstall, "start": eac.start}[args.action](acts)
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


def cmd_epic(args):
    if args.action == "status":
        s = epic.status()
        out(args, s, "\n".join(f"{k:<14} {v}" for k, v in s.items() if k != "shortcuts"))
        return
    require_root()
    acts = Actions(args.apply)
    if args.action in ("install", "update"):
        epic.install(acts, update=args.action == "update")
        if args.apply:
            print(EPIC_READY)
    elif args.action == "remove":
        epic.uninstall(acts, keep_appimage=args.keep_appimage)
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


def cmd_self_update(args):
    if args.check:
        c = selfupdate.check(args.channel)
        out(args, c, f"installed {c['installed']}, latest {c['version']} ({args.channel})"
            + ("  -> update available" if c["update_available"] else ""))
        return
    require_root()
    acts = Actions(args.apply)
    with lock():
        if args.rollback:
            selfupdate.rollback(acts)
            changed = True
        else:
            info = selfupdate.update(acts, channel=args.channel, force=args.force)
            changed = bool(info.get("update_available") or args.force)
    boot = changed and bool(install.load_manifest().get("esp_files"))
    if not args.apply:
        if boot:
            print("  [dry run] then refresh the boot files and menu with the new code "
                  "(`eacsteam repair`, which shows and asks before any ESP write)", file=sys.stderr)
        print("\nThat was a dry run. Run again with --apply to do it.")
        return
    if boot:
        # the new code's repair, in a new process: it's newer than this one and we released the lock
        step("Refreshing the boot files with the new version")
        r = subprocess.run([install.bin_path(), "repair", "--apply"] + (["--yes"] if args.yes else []))
        if r.returncode != 0:
            raise Error("the update is in place, but refreshing the boot files failed; "
                        "run `sudo eacsteam repair --apply`")


EPIC_READY = """
Epic Games Launcher is ready. If Easy Anti-Cheat's service isn't installed yet:
    sudo eacsteam anticheat install --apply
(or 'Install Easy Anti-Cheat' in the Decky plugin). It doesn't need the launcher or a game.
"""


# --- guided setup ---------------------------------------------------------------------------------

WIZARD = """
eacsteam setup
==============
This adds a second way to start SteamOS: same system, same games and files, but on a
signed kernel with Secure Boot, so games using Easy Anti-Cheat's Linux v2 checks
(Fortnite) can run. Your normal SteamOS entry stays exactly as it is.

You run this once. It shows everything it will change, asks, then:
  * downloads Fedora's signed boot loader and the kernel (verified by checksum) and installs
    them to /home and a small folder on the EFI partition, plus a boot entry
  * installs the Epic Games Launcher and Easy Anti-Cheat's service (Epic's standalone setup)
  * asks the firmware to trust the kernel vendor's key: you pick a one-time password
Then ONE reboot, into the BIOS: turn Secure Boot on, save. The Ally starts "SteamOS + EAC";
a blue screen asks you to confirm the key once (needs a USB keyboard for the password).
After that: Desktop Mode, sign in to the Epic launcher, install Fortnite, play from Game Mode.
"""


def _mok_cert(kid):
    with open(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"), "rb") as f:
        return f.read()


SETUP_STEPS = [
    ("install", "Boot files and boot entry"),
    ("apps", "Epic Games Launcher and Easy Anti-Cheat"),
    ("keys", "Secure Boot keys"),
    ("mok", "Kernel key (MOK)"),
    ("secure-boot", "Secure Boot on"),
    ("checks", "Epic's checks pass on SteamOS + EAC"),
    ("fortnite", "Fortnite installed"),
]


def setup_progress(s=None):
    """[{id, title, state, detail}] from what's actually on the machine; state is done, todo,
    waiting (needs a restart or the BIOS), failed (last run stopped here) or skip."""
    s = s or gather_status()
    st = load_state()
    cfg = load_config()
    j = s.get("next") or journey(s)
    sbs = _safe(secureboot.status) or {}
    trust = next((k["trust"] for k in s["kernels"] if k["id"] == s["active_kernel"]), None)
    checks = (s.get("last_check") or {}).get("results") or []
    failed = st.get("setup_failed") or {}
    out = []

    def add(i, state, detail=""):
        if failed.get("step") == i and state != "done":
            state, detail = "failed", failed.get("error", "")
        out.append({"id": i, "title": dict(SETUP_STEPS)[i], "state": state, "detail": detail})

    add("install", "done" if j["steps"]["install"] else "todo")
    add("apps", "done" if j["epic_installed"] and j["eac_ready"] else "todo")
    if j["key_mode"] == "owner":
        if sbs.get("owner_pk_enrolled") and sbs.get("owner_db_enrolled"):
            add("keys", "done", "your own keys" + (" (applied at the next restart)" if s["setup_mode"] else ""))
        elif s["setup_mode"]:
            add("keys", "todo", "Setup Mode: ready to enroll")
        else:
            add("keys", "waiting", "clear the factory keys in the BIOS once")
    else:
        add("keys", "done" if j["key_mode"] == "factory" else "todo",
            "factory keys" if j["key_mode"] == "factory" else "")
    if trust != "mok":
        add("mok", "skip", "not needed for this kernel")
    elif s["mok_enrolled"]:
        add("mok", "done")
    elif s["mok_pending"] or (s["mok_enrolled"] is None and st.get("mok_queued")):
        add("mok", "waiting", "confirm it on the blue screen at the next SteamOS + EAC start")
    else:
        add("mok", "todo")
    add("secure-boot", "done" if s["secure_boot"] else "waiting", "" if s["secure_boot"] else "turn it on in the BIOS")
    # last_check is written on SteamOS + EAC boots only, so it holds on other entries too
    if checks:
        bad = [c["requirement"] for c in checks if c["status"] == "fail"]
        add("checks", "failed" if bad else "done", ", ".join(bad))
    else:
        add("checks", "waiting", "checked by itself on the next SteamOS + EAC start")
    add("fortnite", "done" if j["fortnite_dir"] else "todo", "" if j["fortnite_dir"] else
        "Desktop Mode: sign in to Epic, install Fortnite")
    return out


PROGRESS_MARK = {"done": "[x]", "todo": "[ ]", "waiting": "[~]", "failed": "[!]", "skip": "[-]"}


def print_progress(steps, title="Progress"):
    print(f"\n{title}:")
    for p in steps:
        print(f"  {PROGRESS_MARK[p['state']]} {p['title']}" + (f"  ({p['detail']})" if p["detail"] else ""))


class track:
    """Record which setup step is running; a failure is kept in state until that step succeeds."""

    def __init__(self, step_id):
        self.id = step_id

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        st = load_state()
        if et is None:
            if (st.get("setup_failed") or {}).get("step") == self.id:
                st.pop("setup_failed")
        elif issubclass(et, Error):
            st["setup_failed"] = {"step": self.id, "error": str(ev), "time": int(time.time())}
        save_state(st)
        return False


def cmd_setup(args):
    try:
        return _setup(args)
    finally:
        if getattr(args, "apply", False):
            after = _safe(setup_progress)
            if after:
                print_progress(after, "Progress now")


def _setup(args):
    require_root()
    if not steamos.is_steamos() and not args.force:
        raise Error("this isn't SteamOS (use --force to continue anyway)")
    deck = steam_deck()
    if deck:
        print(f"\n*** {deck} detected ***\n{STEAM_DECK_WARNING}\n", file=sys.stderr)
        if not args.force:
            raise Error("stopped: not supported on a Steam Deck")
        if args.apply and not confirm("Set up eacsteam on a Steam Deck anyway, at your own risk?",
                                      False, strong=True):
            raise Error("stopped")
    print(WIZARD)
    acts = Actions(args.apply)
    with lock():
        cfg = load_config()
        step("Boot files, kernel and boot entry")
        if not args.apply:
            do_install(acts, args.yes)
            print(setup_preview(cfg))
            prog = _safe(setup_progress)
            if prog:
                print_progress(prog, "Where things stand")
            print("\nThat was a dry run. Run `sudo eacsteam setup --apply` to do it.")
            return
        before = _safe(setup_progress) or []
        if before:
            print_progress(before, "Where things stand")
        todo = [p["title"] for p in before if p["state"] in ("todo", "failed")]
        if todo:
            print("\nThis run does what it can now: " + "; ".join(todo) + ".")
        if not (args.yes or os.environ.get("EACSTEAM_CONFIRMED") == "1"):
            if not confirm("Go ahead? (the PK step, if it comes up, still asks you to type 'yes')"):
                raise Error("cancelled; nothing was changed")
        set_preconfirmed(True)
        with track("install"):
            do_install(acts, args.yes)
        if efi.is_uefi():
            secureboot.backup_vars()  # no-op when nothing changed since the last one
        st = load_state()
        if st.get("setup_step") != "done":
            st["setup_step"] = "installed"
        save_state(st)

        kid = sync.active_kernel_id(cfg, st)
        meta = artifacts.kernel_meta(kid)
        sb = secureboot.status()
        mode = secureboot.key_mode(cfg, meta["trust"], sb)

        step("Epic Games Launcher and Easy Anti-Cheat's service")
        with track("apps"):
            epic.install(acts)
            eac.install(acts)

        if mode == "owner":
            # Advanced route (SB_KEYS=owner): own keys in db, needs Setup Mode once.
            step("Your own Secure Boot keys")
            secureboot.create_keys(acts)
            sync.sync()  # adds the Secure Boot entry for the Valve kernel now that keys exist
            if not (sb["owner_db_enrolled"] and (not sb["setup_mode"] or sb["owner_pk_enrolled"])):
                if not sb["setup_mode"]:
                    secureboot.backup_vars(force=True)
                    print(SETUP_MODE_HOWTO)
                    if not args.no_reboot and confirm("Reboot into the BIOS now?", args.yes):
                        secureboot.backup_vars()
                        run(["systemctl", "reboot", "--firmware-setup"])
                    return
                with track("keys"):
                    secureboot.enroll(acts, with_cachyos_ca=(meta["trust"] == "db"), assume_yes=args.yes,
                                      keep_vendor=cfg.get("SB_KEEP_VENDOR_CERTS", "yes") != "no")
                sync.sync()  # the Valve-kernel entry, now that the key is in db
        else:
            step("Secure Boot keys: keeping the factory keys")
            log("the firmware's db has Microsoft's UEFI CA, which signs Fedora's shim: nothing to enroll")

        mok_ok = True
        if meta["trust"] == "mok":
            step("Trusting the kernel vendor's key (MOK)")
            known = mok.is_enrolled(_mok_cert(kid))
            if known:
                log("already trusted")
            elif mok.pending():
                log("already queued: the blue screen appears on the next boot through SteamOS + EAC")
                mok_ok = False
            elif known is None and st.get("mok_queued"):
                # This boot didn't go through shim, so the list can't be read; the request
                # was queued before and is gone, so the blue screen handled it.
                log("queued earlier and confirmed on the blue screen (checked again on the EAC entry)")
            else:
                with track("mok"):
                    mok.request_enroll(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"), acts)
                st = load_state()
                st["mok_queued"] = int(time.time())
                save_state(st)
                mok_ok = False

        sb_on = efi.secure_boot_state()["secure_boot"]
        if sb_on and mok_ok and mounts.booted_entry() == "eac":
            step("Checking Epic's requirements on this boot")
            res = check.run_checks()
            print(check.format_results(res))
            if all(x["status"] == check.PASS for x in res):
                st = load_state()
                st["setup_step"] = "done"
                save_state(st)
            print(FINISH)
            return

        # One reboot left. Make it land in eacsteam's entry (BootNext), through the BIOS
        # when Secure Boot still has to be turned on.
        step("Next boot")
        sync.set_next("eac")
        boot_next_ours(acts)
        if not sb_on:
            print(REBOOT_BIOS_HOWTO.format(mok=MOK_STEP if not mok_ok else "", finish=FINISH))
            if not args.no_reboot and confirm("Reboot into the BIOS now?", args.yes):
                secureboot.backup_vars()
                run(["systemctl", "reboot", "--firmware-setup"])
        else:
            print(REBOOT_EAC_HOWTO.format(mok=MOK_STEP if not mok_ok else "", finish=FINISH))
            if not args.no_reboot and confirm("Reboot into SteamOS + EAC now?", args.yes):
                run(["systemctl", "reboot"])


def setup_preview(cfg):
    """What the rest of `setup --apply` will do on this machine (read-only)."""
    sb = secureboot.status()
    kid = default_kernel()
    trust = artifacts.pins()["kernels"][kid]["trust"]
    mode = secureboot.key_mode(cfg, trust, sb)
    lines = ["", "Then `setup --apply` also:",
             "  * installs the Epic Games Launcher (from epicgames.com) and Easy Anti-Cheat's service\n"
             "    (Epic's standalone setup; on SteamOS a system extension in /var/lib/extensions)"]
    if mode == "factory":
        lines.append("  * keeps the factory Secure Boot keys (their Microsoft UEFI CA trusts Fedora's shim)")
    else:
        lines.append("  * creates your own Secure Boot keys and enrolls them (db, KEK, PK last; needs Setup Mode)")
    if trust == "mok" and active_mok_enrolled(cfg, load_state()) is not True:
        lines.append(f"  * queues the kernel vendor's key ({kid.split('-')[0]}) for the blue MokManager screen:\n"
                     "    you pick a one-time password now and type it there once")
    if mode == "owner" and not sb["owner_db_enrolled"] and not sb["setup_mode"]:
        lines.append("  * backs up your Secure Boot keys and offers to restart into the BIOS, where you clear\n"
                     "    the factory keys once; run setup again afterwards and it enrolls the new ones")
    else:
        lines.append("  * sets the next boot to SteamOS + EAC and offers to reboot "
                     + ("into the BIOS, where you turn Secure Boot on" if not sb["secure_boot"] else "now"))
    return "\n".join(lines)


def boot_next_ours(acts):
    """MokManager only runs when booting through shim: make the next boot use eacsteam's entry."""
    ours = install.our_entries()
    if ours:
        acts.cmd(["efibootmgr", "--bootnext", f"{ours[0]['num']:04X}"],
                 f"boot eacsteam's entry once, so MokManager can show (Boot{ours[0]['num']:04X})")


MOK_STEP = """
  * A blue "Shim UEFI key management" screen appears (USB keyboard plugged in): press a key
    within 10 seconds, "Enroll MOK" > "Continue" > "Yes", type your one-time password, "Reboot".
    If you miss it, nothing breaks: run `sudo eacsteam setup --apply` again."""

REBOOT_BIOS_HOWTO = """
Last part: one reboot, into the BIOS.
  * The BIOS opens by itself (if not: power off, hold Volume Down + Power).
  * Security > Secure Boot > Secure Boot: Enabled. Save and exit (F10).
  * It then starts SteamOS + EAC.{mok}
  * If the Ally shows a Secure Boot error or doesn't start after that: hold Volume Down + Power,
    open the Boot Menu and pick "SteamOS + EAC". (Stock SteamOS can't start with Secure Boot on;
    turn Secure Boot off again whenever you want it back.)
Once SteamOS + EAC is up, eacsteam checks everything by itself. Then:
""" + "{finish}"

REBOOT_EAC_HOWTO = """
Last part: reboot into SteamOS + EAC.{mok}
Once it's up, eacsteam checks everything by itself. Then:
""" + "{finish}"

FINISH = """
  1. Steam > Power > Switch to Desktop. Start "Epic Games Launcher" (in the app menu), sign in
     (it uses the web browser, which Game Mode doesn't have; it remembers you afterwards).
  2. Install Fortnite there, and add it to Steam (the launcher's own option, or the Decky
     plugin's "Add launcher and Fortnite to Steam").
  3. Back to Game Mode and play Fortnite from your library, on SteamOS + EAC.
  `eacsteam status` / `eacsteam check` (or the Decky plugin) show whether everything passed.
"""

SETUP_MODE_HOWTO = """
Next: clear the factory Secure Boot keys so yours can be enrolled. The current ones are backed
up in /home/.eacsteam/backup; ASUS's own certs and the revocation list (dbx) are put back
from there or from the factory defaults.
  1. `sudo systemctl reboot --firmware-setup` (or power off, hold Volume Down + Power).
  2. Advanced mode (F7 / the on-screen button) > Security > Secure Boot.
  3. Secure Boot Mode: Custom. Key Management > "Clear Secure Boot keys" (or "Delete all keys").
  4. Leave the Secure Boot switch as it is. Save and exit (F10).
  5. SteamOS starts (with no keys the firmware boots everything). Run
     `sudo eacsteam setup --apply` again: it enrolls Microsoft's, ASUS's and your keys.
If the Secure Boot switch turned itself off, turn it back on in the BIOS afterwards.
"Restore factory keys" in the same menu brings the ASUS defaults back at any time.
"""


# --- argument parsing -----------------------------------------------------------------------------


# User-facing target names; the old ids keep working.
TARGETS = {"eac": "eac", "secure": "sb", "sb": "sb", "steamos": "stock", "stock": "stock"}
# old action names -> current ones, per command
ACTION_ALIASES = {
    "kernel": {"select": "use"},
    "keys": {"use-own-keys": "own", "create-keys": "create", "mok-enroll": "mok", "mok-cancel": "mok-cancel"},
    "anticheat": {"uninstall": "remove"},
    "launcher": {"uninstall": "remove"},
}
# old command names, still accepted
OLD_COMMANDS = {"boot": "restart", "self-update": "update", "kernels": "kernel", "sb": "keys",
                "eac": "anticheat", "epic": "launcher", "switch-to-desktop": "desktop"}


def rename_old(argv):
    argv = list(argv)
    for i, a in enumerate(argv):
        if a.startswith("-"):
            continue
        if a in OLD_COMMANDS:
            argv[i] = OLD_COMMANDS[a]
            if a == "boot" and "--reboot" not in argv and "--firmware-setup" not in argv:
                argv.append("--later")
        break
    return argv


def _target(v):
    if v not in TARGETS:
        raise argparse.ArgumentTypeError("eac, secure or steamos")
    return TARGETS[v]


def build_parser():
    p = argparse.ArgumentParser(
        prog="eacsteam", description=__doc__,
        epilog="Targets: eac = SteamOS + EAC, secure = SteamOS (Secure Boot, own keys only), "
               "steamos = SteamOS (Valve's own entry, needs Secure Boot off).")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("-q", "--quiet", action="store_true")
    visible = ["setup", "status", "check", "play", "restart", "default", "update", "repair", "uninstall",
               "kernel", "keys", "anticheat", "launcher", "desktop"]
    sub = p.add_subparsers(dest="cmd", required=True, metavar="{" + ",".join(visible) + "}")

    def add(name, fn, help=None, apply=False, aliases=()):
        sp = sub.add_parser(name, aliases=list(aliases), **({"help": help} if help else {}))
        sp.set_defaults(fn=fn)
        if apply:
            sp.add_argument("--apply", action="store_true", help="actually do it (default is a dry run)")
            sp.add_argument("-y", "--yes", action="store_true", help="answer yes to ordinary confirmations "
                            "(never to the Secure Boot PK step)")
        return sp

    sp = add("setup", cmd_setup, "guided install and setup; start here, re-run any time", apply=True)
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--no-reboot", action="store_true", help="never offer to reboot at the end (Decky plugin)")
    add("status", cmd_status, "what's installed, how this boot started, what's next")
    add("check", cmd_check, "Epic's anti-cheat requirements, checked on this boot")

    sp = add("restart", cmd_boot, "restart into eac, secure or steamos (this boot only)")
    sp.add_argument("target", type=_target, metavar="{eac,secure,steamos}")
    sp.add_argument("--bios", "--firmware-setup", dest="firmware_setup", action="store_true",
                    help="restart into the BIOS first (it then starts the target)")
    sp.add_argument("--later", action="store_true", help="only set the next boot, don't restart now")
    sp.add_argument("--reboot", action="store_true", help=argparse.SUPPRESS)
    sp.add_argument("--force", action="store_true")
    sp = add("default", cmd_default, "what starts on power-on: eac, secure or steamos", apply=True)
    sp.add_argument("entry", type=_target, metavar="{eac,secure,steamos}")

    sp = add("update", cmd_self_update, "update eacsteam (boot files are refreshed after)", apply=True)
    sp.add_argument("--check", action="store_true", help="only report whether an update exists")
    sp.add_argument("--undo", "--rollback", dest="rollback", action="store_true", help="go back to the previous version")
    sp.add_argument("--channel", choices=["stable", "master"], default="stable")
    sp.add_argument("--force", action="store_true")
    sp = add("repair", cmd_repair, "put back anything missing or outdated", apply=True)
    sp.add_argument("--etc-only", action="store_true", help=argparse.SUPPRESS)
    sp = add("uninstall", cmd_uninstall, "remove the boot entry and eacsteam's files", apply=True)
    sp.add_argument("--everything", "--purge", dest="purge", action="store_true",
                    help="also kernels and eacsteam's code (keys and backups stay)")

    sp = add("kernel", cmd_kernels, "SteamOS + EAC kernels: list, available, add, remove, use", apply=True)
    sp.add_argument("action", choices=["list", "available", "add", "remove", "use", "select"], metavar="ACTION")
    sp.add_argument("id", nargs="?")
    sp.add_argument("--online", action="store_true", help="also look for newer kernels")
    sp.add_argument("--allow-unpinned", action="store_true")
    sp = add("keys", cmd_sb, "Secure Boot keys: status, backup, own, mok, mok-cancel", apply=True)
    sp.add_argument("action", metavar="ACTION", choices=[
        "status", "backup", "own", "create", "enroll", "mok", "mok-cancel",
        "use-own-keys", "create-keys", "mok-enroll"])
    sp.add_argument("--with-cachyos-ca", action="store_true")
    sp = add("anticheat", cmd_eac, "Easy Anti-Cheat's service: status, install, remove", apply=True)
    sp.add_argument("action", nargs="?", default="status", metavar="ACTION",
                    choices=["status", "install", "remove", "start", "uninstall"])
    sp = add("launcher", cmd_epic, "Epic Games Launcher: status, install, update, remove", apply=True)
    sp.add_argument("action", nargs="?", default="status", metavar="ACTION",
                    choices=["status", "install", "update", "remove", "uninstall"])
    sp.add_argument("--keep-appimage", action="store_true")
    add("desktop", cmd_switch_desktop, "switch Game Mode to Desktop Mode")
    sp = add("play", cmd_play, "start Fortnite (what its Steam shortcut runs)")
    sp.add_argument("--check", action="store_true", help="only say whether it can start")

    # internal: setup, units and the plugin use these
    sp = add("install", cmd_install, apply=True)
    sp = add("fetch", cmd_fetch)
    sp.add_argument("--kernel")
    sp = add("sync", cmd_sync)
    sp.add_argument("--unit", action="store_true")
    sp.add_argument("--settle", type=int, default=0)
    add("eac-boot-early", cmd_eac_boot_early)
    add("eac-boot-setup", cmd_eac_boot_setup)
    add("boot-done", cmd_boot_done)
    add("egl-watch", cmd_egl_watch)
    return p


def normalize(args):
    """Map old command and action names onto the current ones."""
    if hasattr(args, "action") and args.cmd in ACTION_ALIASES:
        args.action = ACTION_ALIASES[args.cmd].get(args.action, args.action)
    if args.cmd == "restart" and not args.later:
        args.reboot = True
    return args


def main(argv=None):
    args = normalize(build_parser().parse_args(rename_old(sys.argv[1:] if argv is None else argv)))
    if args.quiet or args.json:
        set_quiet(True)
    for name in ("id",):
        if args.cmd == "kernel" and args.action in ("add", "remove", "use") and not getattr(args, name, None):
            print(f"eacsteam: kernel {args.action} needs a kernel id", file=sys.stderr)
            return 2
    try:
        if getattr(args, "apply", False) and os.geteuid() == 0:
            try:
                install.refresh_release_if_stale()
            except (Error, OSError) as e:
                warn(f"couldn't update the installed copy: {e}")
        return args.fn(args) or 0
    except Error as e:
        if args.json:
            print(json.dumps({"error": str(e)}))
        print(f"eacsteam: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ncancelled", file=sys.stderr)
        return 130
