"""Command line for eacsteam. `eacsteam setup` is the guided path for everyone."""

import argparse
import json
import os
import shutil
import sys

from . import __version__, artifacts, check, eac, efi, epic, install, mok, mounts, secureboot, selfupdate, steamos, sync
from .common import (BOOT_LABEL, STATE, Actions, Error, confirm, esp_path, load_config, load_state, lock, log,
                     require_root, run, save_config_value, save_state, set_quiet, step, warn)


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
    }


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


def cmd_status(args):
    s = gather_status()
    lines = [
        f"eacsteam {s['version']}  (state in {s['state_dir']})",
        f"booted entry:    {s['booted'] or 'stock SteamOS'}",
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
                    raise Error(f"no kernel called {args.id}; see `eacsteam kernels available --online`")
            artifacts.fetch_kernel(args.id, spec, extra_kmods(cfg, args.id))
            warn_trust(args.id)
            install.install_esp_kernels(Actions(True), [args.id], False)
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
    elif args.action == "select":
        require_root()
        if args.id not in {k["id"] for k in artifacts.installed_kernels()}:
            raise Error(f"{args.id} isn't installed (`eacsteam kernels add {args.id}`)")
        with lock():
            install.install_esp_kernels(Actions(True), [args.id], False)
            st["active_kernel"] = args.id
            save_state(st)
            warn_trust(args.id)
            sync.sync()


def warn_trust(kid):
    meta = artifacts.kernel_meta(kid)
    if meta["trust"] == "mok" and mok.is_enrolled(open(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"),
                                                       "rb").read()) is False:
        warn(f"{kid} needs its vendor's MOK enrolled: run `sudo eacsteam sb mok-enroll`")
    if meta["trust"] == "db" and not secureboot.status()["cachyos_ca_enrolled"]:
        warn(f"{kid} needs the CachyOS EAC CA in db: enroll keys with `sudo eacsteam sb enroll --with-cachyos-ca`")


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
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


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
                            "Use `eacsteam boot sb` for the Valve kernel under Secure Boot, or turn Secure Boot "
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
            ids = (load_state().get("last_sync") or {}).get("entries", [])
            if target not in ids:
                raise Error(f"the boot menu has no '{target}' entry (have: {', '.join(ids) or 'none'})"
                            + ("; the Secure Boot entry needs your own keys" if target == "sb" else ""))
            sync.set_next(target)
            run(["efibootmgr", "--bootnext", f"{ours[0]['num']:04X}"])
            log(f"next boot: {target} (once; afterwards the normal default applies)")
    if args.reboot:
        run(["systemctl", "reboot"])


def cmd_default(args):
    """Which entry eacsteam's own menu picks by default."""
    require_root()
    save_config_value("DEFAULT_ENTRY", args.entry)
    with lock():
        sync.sync()


# --- Secure Boot / MOK ------------------------------------------------------------------------


def cmd_sb(args):
    if args.action == "status":
        s = secureboot.status()
        out(args, s, "\n".join(f"{k:<20} {v}" for k, v in s.items()))
        return
    require_root()
    acts = Actions(args.apply)
    with lock():
        if args.action == "create-keys":
            secureboot.create_keys(acts)
        elif args.action == "enroll":
            secureboot.enroll(acts, with_cachyos_ca=args.with_cachyos_ca, assume_yes=args.yes)
        elif args.action == "mok-enroll":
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
                 f"standalone service: {'installed' if st['standalone'] else 'no'}"
                 + (f" (sysext image, user {'authorized' if st['user_authorized'] else 'NOT authorized'})"
                    if st['standalone'] else ""),
                 f"unit dir writable:  {'yes' if st['unit_dir_writable'] else 'no'}",
                 f"approval window:    {'open' if st['approval_window_open'] else 'closed'}",
                 "services:           " + (", ".join(f"{u['unit']} ({u['enabled']}, {u['active']})" for u in st["units"])
                                          or "not installed yet")]
        out(args, st, "\n".join(lines))
        return
    require_root()
    if args.action == "wait":
        return 0 if eac.wait(args.timeout) else 1
    acts = Actions(args.apply)
    if args.action == "install":
        if args.via_launcher:
            eac.install(acts, minutes=args.minutes, launch=not args.no_launch)
        else:
            eac.install_standalone(acts)
    elif args.action == "uninstall":
        eac.uninstall_standalone(acts)
    elif args.action == "cancel":
        eac.close_window(acts)
    elif args.action == "start":
        eac.start(acts)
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
    elif args.action == "uninstall":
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
        else:
            selfupdate.update(acts, channel=args.channel, force=args.force)
    if not args.apply:
        print("\nThat was a dry run. Run again with --apply to do it.")


EPIC_READY = """
Epic Games Launcher is ready. If Easy Anti-Cheat's service isn't installed yet:
    sudo eacsteam eac install --apply
(or 'Install Easy Anti-Cheat' in the Decky plugin). It doesn't need the launcher or a game.
"""


# --- guided setup ---------------------------------------------------------------------------------

WIZARD = """
eacsteam setup
==============
This adds a second way to start SteamOS: same system, same games and files, but on a
signed kernel with Secure Boot, so games using Easy Anti-Cheat's Linux v2 checks
(Fortnite) can run. Your normal SteamOS entry stays exactly as it is.

What happens (each step asks first; nothing is changed in a dry run):
  1. download Fedora's signed boot loader and the kernel, verified by checksum
  2. install them to /home and a small folder on the EFI partition, plus a boot entry
  3. only with your own keys: create them (kept in /home/.eacsteam/sbctl)
  4. ask the firmware to trust the kernel vendor's key (one screen after a reboot)
  5. only with your own keys: enroll them (factory keys are cleared in the BIOS first)
  6. turn Secure Boot on, reboot into "SteamOS EAC", and check everything
  7. install the Epic Games Launcher and Easy Anti-Cheat's service (Epic's standalone setup)
"""


def cmd_setup(args):
    require_root()
    if not steamos.is_steamos() and not args.force:
        raise Error("this isn't SteamOS (use --force to continue anyway)")
    print(WIZARD)
    acts = Actions(args.apply)
    with lock():
        st = load_state()
        cfg = load_config()

        step("1-2. Install")
        if not args.apply:
            do_install(acts, args.yes)
            print(setup_preview(cfg))
            print("\nThat was a dry run of the install. Run `sudo eacsteam setup --apply` to do it.")
            return
        do_install(acts, args.yes)
        st = load_state()
        st["setup_step"] = "installed"
        save_state(st)

        kid = sync.active_kernel_id(cfg, st)
        meta = artifacts.kernel_meta(kid)
        sb = secureboot.status()
        mode = secureboot.key_mode(cfg, meta["trust"], sb)

        if mode == "owner":
            step("3. Your own Secure Boot keys")
            secureboot.create_keys(acts)
            sync.sync()  # adds the Secure Boot entry for the Valve kernel now that keys exist
        else:
            step("3. Secure Boot keys: keeping the factory keys")
            log("the firmware's db has Microsoft's UEFI CA, which signs Fedora's shim: no keys to create "
                "or enroll (set SB_KEYS=owner in /home/.eacsteam/eacsteam.conf to use your own later)")

        if meta["trust"] == "mok":
            step("4. Trust the kernel vendor's key (MOK)")
            cert = open(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"), "rb").read()
            known = mok.is_enrolled(cert)
            if known:
                log("already trusted")
            elif mok.pending():
                print(MOK_HOWTO)
                return
            elif known is None:
                # Booted via Valve's loader: shim didn't run, so MokListRT doesn't
                # exist. Decide on a boot through shim instead of re-queueing blindly.
                print(MOK_VERIFY_HOWTO)
                return
            else:
                mok.request_enroll(os.path.join(artifacts.kernel_dir(kid), "certs", "mok.der"), acts)
                boot_next_ours(acts)
                print(MOK_HOWTO)
                return

        step("5. Enroll Secure Boot keys")
        if mode == "factory":
            log("skipped: factory keys")
        elif sb["owner_db_enrolled"] and not sb["setup_mode"]:
            log("your key is already in db")
        elif not sb["setup_mode"]:
            print(SETUP_MODE_HOWTO)
            return
        else:
            secureboot.enroll(acts, with_cachyos_ca=(meta["trust"] == "db"), assume_yes=args.yes)

        step("6. Secure Boot on")
        if not efi.secure_boot_state()["secure_boot"]:
            print(SB_ON_HOWTO_FACTORY if mode == "factory" else SB_ON_HOWTO)
            return
        if mounts.booted_entry() != "eac":
            print("Everything is in place. Reboot into SteamOS EAC now with:\n"
                  "    sudo eacsteam boot eac --reboot\n"
                  "then run `eacsteam check` to confirm.")
            return
        res = check.run_checks()
        print(check.format_results(res))
        st["setup_step"] = "done"
        save_state(st)
        step("7. Epic Games Launcher and Easy Anti-Cheat")
        epic.install(acts)
        eac.install_standalone(acts)
        print(EPIC_NEXT)


def setup_preview(cfg):
    """What steps 3-7 will ask for, given this machine's current state (read-only)."""
    sb = secureboot.status()
    kid = default_kernel()
    trust = artifacts.pins()["kernels"][kid]["trust"]
    mode = secureboot.key_mode(cfg, trust, sb)
    lines = ["", "After the install, `setup --apply` continues with (each step asks first):"]
    if mode == "factory":
        lines.append("  3. Secure Boot keys: the factory keys stay (their Microsoft UEFI CA trusts Fedora's shim);\n"
                     "     nothing is created or enrolled (SB_KEYS=owner switches to your own keys, also later)")
    else:
        lines.append("  3. create your own Secure Boot keys in /home/.eacsteam/sbctl (nothing enrolled yet)")
    if trust == "mok":
        lines.append(f"  4. queue the kernel vendor's key ({kid.split('-')[0]}) for MokManager: you pick a one-time\n"
                     "     password, reboot, and confirm it on a blue screen once")
    if mode == "factory":
        lines.append("  5. skipped (factory keys)")
    elif sb["setup_mode"]:
        lines.append("  5. firmware is in Setup Mode: enroll your key + Microsoft's into db, then KEK, then PK last")
    else:
        lines.append("  5. firmware has its factory keys (not in Setup Mode): you'll be guided to clear them in\n"
                     "     the BIOS first; 'Restore factory keys' undoes that at any time")
    lines.append("  6. turn Secure Boot on in the BIOS" + (" (it's off now)" if not sb["secure_boot"] else "")
                 + ", boot 'SteamOS EAC', run the checks")
    lines.append("  7. install the Epic Games Launcher and Easy Anti-Cheat")
    return "\n".join(lines)


def boot_next_ours(acts):
    """MokManager only runs when booting through shim: make the next boot use eacsteam's entry."""
    ours = install.our_entries()
    if ours:
        acts.cmd(["efibootmgr", "--bootnext", f"{ours[0]['num']:04X}"],
                 f"boot eacsteam's entry once, so MokManager can show (Boot{ours[0]['num']:04X})")


MOK_HOWTO = """
Next: plug in a USB(-C) keyboard (the blue screen has no on-screen keyboard), then reboot.
A blue "Shim UEFI key management" screen appears once.
  * Press a key within 10 seconds, choose "Enroll MOK", "Continue", "Yes".
  * Type the password you just set, then choose "Reboot".
Back in SteamOS, run `sudo eacsteam setup --apply` again.
(If you miss the screen nothing breaks: run `sudo eacsteam sb mok-enroll --apply` and reboot again.)
"""

MOK_VERIFY_HOWTO = """
This boot started through Valve's loader, not shim, so the enrolled Machine Owner Keys can't
be read from here (if you just confirmed the key on the blue screen, that's expected).
Boot the eacsteam entry once (Secure Boot is still off, so this is safe) and run setup there:
    sudo eacsteam boot eac --reboot
    sudo eacsteam setup --apply        (after the reboot)
If the key turns out not to be trusted there, setup simply asks for a new request.
"""

EPIC_NEXT = """
Easy Anti-Cheat's service is installed (Epic's standalone install: every game, no launcher
needed; it only runs while a protected game does). Next:
  1. Add the launcher and Fortnite to Steam: Decky plugin > "Add launcher and Fortnite to Steam"
     (apps started from a terminal don't show up in Game Mode).
  2. Sign in once from Desktop Mode (the launcher signs in through a web browser, which Game
     Mode doesn't have): Steam > Power > Switch to Desktop, start "Epic Games Launcher", sign in.
  3. Install Fortnite, then play it from the EAC entry (`eacsteam check` should say 12/12).
"""

SETUP_MODE_HOWTO = """
Next: clear the factory Secure Boot keys so yours can be enrolled.
  1. Power off. Hold Volume Down and press Power to open the BIOS (Ally X).
  2. Advanced mode (F7 / the on-screen button) > Security > Secure Boot.
  3. Secure Boot Mode: Custom. Key Management > "Clear Secure Boot keys" (or "Delete all keys").
  4. Keep Secure Boot itself disabled for now. Save and exit (F10).
  5. SteamOS starts as usual. Run `sudo eacsteam setup --apply` again.
Clearing keys is safe: with no keys the firmware boots everything, and "Restore factory keys"
in the same menu brings the ASUS defaults back at any time.
"""

SB_ON_HOWTO = """
Next: turn Secure Boot on.
  1. Power off, hold Volume Down + Power for the BIOS.
  2. Security > Secure Boot > Secure Boot: Enabled. Save and exit.
  3. At the boot menu (or by default if you set it), choose "SteamOS EAC".
With Secure Boot on, the stock "SteamOS" entry won't start (Valve's loader isn't signed);
use the "Secure Boot" item in eacsteam's menu for the Valve kernel, or turn Secure Boot
off again to go back to stock.
"""

SB_ON_HOWTO_FACTORY = """
Next: turn Secure Boot on (the factory keys stay as they are).
  1. Run `sudo eacsteam boot eac` (no --reboot) so the next start goes to SteamOS EAC,
     then `sudo poweroff`.
  2. Hold Volume Down + Power for the BIOS. Security > Secure Boot > Secure Boot: Enabled.
     Save and exit.
  3. It should start "SteamOS EAC". If it shows a Secure Boot error or stock SteamOS
     doesn't start instead, pick "SteamOS EAC" in the firmware's boot menu (BIOS > Boot Menu).
With Secure Boot on, the stock "SteamOS" entry won't start (Valve's loader isn't signed by
anything in the factory keys). To go back to stock SteamOS, turn Secure Boot off again in the
same menu. If switching gets tedious: SB_KEYS=owner in /home/.eacsteam/eacsteam.conf and
`sudo eacsteam setup --apply` moves you to your own keys, which can sign Valve's kernel.
"""


# --- argument parsing -----------------------------------------------------------------------------


def build_parser():
    p = argparse.ArgumentParser(prog="eacsteam", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("-q", "--quiet", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help, apply=False):
        sp = sub.add_parser(name, help=help)
        sp.set_defaults(fn=fn)
        if apply:
            sp.add_argument("--apply", action="store_true", help="actually do it (default is a dry run)")
            sp.add_argument("-y", "--yes", action="store_true", help="answer yes to ordinary confirmations "
                            "(never to Secure Boot key or ESP writes needing 'yes')")
        return sp

    sp = add("setup", cmd_setup, "guided setup (start here)", apply=True)
    sp.add_argument("--force", action="store_true")
    add("status", cmd_status, "what's installed and how this boot started")
    add("check", cmd_check, "check Epic's EAC requirements for this boot")
    sp = add("fetch", cmd_fetch, "download and verify boot files and the kernel")
    sp.add_argument("--kernel")
    sp = add("kernels", cmd_kernels, "list, add, remove or select EAC kernels")
    sp.add_argument("action", choices=["list", "available", "add", "remove", "select"])
    sp.add_argument("id", nargs="?")
    sp.add_argument("--online", action="store_true", help="also look for newer kernels")
    sp.add_argument("--allow-unpinned", action="store_true")
    add("install", cmd_install, "install files, units and boot entry", apply=True)
    sp = add("repair", cmd_repair, "put back anything missing", apply=True)
    sp.add_argument("--etc-only", action="store_true", help="only units and the keep list (never the ESP)")
    sp = add("uninstall", cmd_uninstall, "remove everything eacsteam installed", apply=True)
    sp.add_argument("--purge", action="store_true", help="also delete downloaded kernels and code")
    sp = add("sync", cmd_sync, "regenerate the boot menu for the current SteamOS image")
    sp.add_argument("--unit", action="store_true", help=argparse.SUPPRESS)
    sp.add_argument("--settle", type=int, default=0, help=argparse.SUPPRESS)
    add("eac-boot-early", cmd_eac_boot_early, "(internal: run by systemd early on the EAC entry)")
    add("eac-boot-setup", cmd_eac_boot_setup, "(internal: run by systemd on the EAC entry)")
    add("boot-done", cmd_boot_done, "(internal: run by systemd after each boot)")
    sp = add("boot", cmd_boot, "choose what the next boot starts")
    sp.add_argument("target", choices=["eac", "sb", "stock"])
    sp.add_argument("--reboot", action="store_true")
    sp.add_argument("--force", action="store_true")
    sp = add("default", cmd_default, "default entry of eacsteam's menu")
    sp.add_argument("entry")
    sp = add("sb", cmd_sb, "Secure Boot keys and MOK", apply=True)
    sp.add_argument("action", choices=["status", "create-keys", "enroll", "mok-enroll", "mok-cancel"])
    sp.add_argument("--with-cachyos-ca", action="store_true")
    sp = add("eac", cmd_eac, "install and manage Easy Anti-Cheat", apply=True)
    sp.add_argument("action", nargs="?", default="status", choices=["status", "install", "uninstall", "cancel", "start", "wait"])
    sp.add_argument("--via-launcher", action="store_true",
                    help="old way: let the launcher's bootstrapper install it during a short polkit window")
    sp.add_argument("--minutes", type=int, default=eac.WINDOW_MIN, help="approval window length")
    sp.add_argument("--no-launch", action="store_true", help="don't start Fortnite (the plugin starts it via Steam)")
    sp.add_argument("--timeout", type=int, default=eac.WINDOW_MIN * 60, help=argparse.SUPPRESS)
    sp = add("self-update", cmd_self_update, "update eacsteam and its Decky plugin", apply=True)
    sp.add_argument("--check", action="store_true", help="only report whether an update exists")
    sp.add_argument("--channel", choices=["stable", "master"], default="stable")
    sp.add_argument("--rollback", action="store_true", help="go back to the previous version")
    sp.add_argument("--force", action="store_true")
    sp = add("epic", cmd_epic, "Epic Games Launcher for Fortnite", apply=True)
    sp.add_argument("action", nargs="?", default="status", choices=["status", "install", "update", "uninstall"])
    sp.add_argument("--keep-appimage", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.quiet or args.json:
        set_quiet(True)
    for name in ("id",):
        if getattr(args, "action", None) in ("add", "remove", "select") and not getattr(args, name, None):
            print(f"eacsteam: kernels {args.action} needs a kernel id", file=sys.stderr)
            return 2
    try:
        return args.fn(args) or 0
    except Error as e:
        if args.json:
            print(json.dumps({"error": str(e)}))
        print(f"eacsteam: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ncancelled", file=sys.stderr)
        return 130
