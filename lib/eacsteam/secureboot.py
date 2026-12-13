"""Secure Boot keys: create the owner's keys and enroll them without ever
leaving the firmware's key store in a broken state.

What "broken" would mean, and how each step avoids it:

  * The firmware enforces Secure Boot only once a PK is enrolled. Until then
    (Setup Mode) everything boots, so eacsteam writes db first, then KEK, and
    the PK last, reading every variable back in between. If any step fails or
    looks wrong, it stops before the PK: the machine is left in Setup Mode,
    which boots exactly like Secure Boot off.
  * db must keep Microsoft's UEFI CA: Fedora's shim (both eacsteam entries) is
    signed with it, and so are GPU option ROMs. eacsteam checks it's in db
    (and Microsoft's KEK in KEK) before it will write the PK.
  * Option ROMs measured in the TPM event log that aren't covered would stop
    the screen or disk working; sbctl refuses in that case and eacsteam passes
    its refusal on instead of forcing it.
  * Before writing anything, every Secure Boot variable is saved under
    STATE/backup/, and eacsteam checks the firmware has factory defaults
    (PKDefault/KEKDefault/dbDefault), so "Restore factory keys" in the BIOS
    is always a way back.

eacsteam's own keys live in STATE/sbctl (on /home, kept across SteamOS
updates and eacsteam updates). They're created once and never regenerated.
"""

import json
import os
import shutil
import time

from . import artifacts, efi
from .common import STATE, Error, atomic_write, confirm, log, run, step, warn

SB_VARS = [("PK", efi.EFI_GLOBAL), ("KEK", efi.EFI_GLOBAL), ("db", efi.EFI_IMAGE_SECURITY_DB),
           ("dbx", efi.EFI_IMAGE_SECURITY_DB)]
DEFAULT_VARS = ["PKDefault", "KEKDefault", "dbDefault", "dbxDefault"]


def sbctl_dir():
    return os.path.join(STATE, "sbctl")


def write_sbctl_config():
    d = sbctl_dir()
    os.makedirs(os.path.join(d, "keys"), mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    atomic_write(os.path.join(d, "sbctl.conf"),
                 f"keydir: {d}/keys\nguid: {d}/GUID\nfiles_db: {d}/files.json\n"
                 f"bundles_db: {d}/bundles.json\nlandlock: false\n", mode=0o600)


def keys_exist():
    k = os.path.join(sbctl_dir(), "keys")
    return all(os.path.exists(os.path.join(k, n, f"{n}.key")) for n in ("PK", "KEK", "db"))


def status():
    s = efi.secure_boot_state()
    out = dict(s)
    out["keys_created"] = keys_exist()
    out["db"] = efi.cert_cns(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB))
    out["KEK"] = efi.cert_cns(efi.efivar_data("KEK"))
    out["PK"] = efi.cert_cns(efi.efivar_data("PK"))
    out["factory_defaults"] = [v for v in DEFAULT_VARS if efi.efivar(v) is not None]
    owner = owner_db_cert()
    db_certs = efi.certs_in(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB))
    out["owner_db_enrolled"] = bool(owner and owner in db_certs)
    out["cachyos_ca_enrolled"] = any("CachyOS EAC CA" == efi.common_name(c) for c in db_certs)
    return out


# Signers of Fedora's shim (signed by Microsoft's third-party UEFI CA).
SHIM_SIGNER_CAS = ("Microsoft Corporation UEFI CA 2011", "Microsoft UEFI CA 2023")


def factory_trusts_shim(sb=None):
    sb = sb if sb is not None else status()
    return any(ca in sb["db"] for ca in SHIM_SIGNER_CAS)


def key_mode(cfg, kernel_trust, sb=None):
    """'factory' or 'owner' (see SB_KEYS in common.DEFAULT_CONFIG)."""
    want = cfg.get("SB_KEYS", "auto")
    sb = sb if sb is not None else status()
    if want == "owner":
        return "owner"
    if kernel_trust != "mok":
        if want == "factory":
            raise Error("SB_KEYS=factory only works for a MOK-signed kernel (Bazzite); this kernel's "
                        "CA has to go into db, which needs your own keys (SB_KEYS=owner)")
        return "owner"
    if sb["owner_db_enrolled"]:
        return "owner"
    if want == "factory" or (not sb["setup_mode"] and factory_trusts_shim(sb)):
        if not factory_trusts_shim(sb):
            raise Error("SB_KEYS=factory, but the firmware's db has no Microsoft UEFI CA, so it won't "
                        "start Fedora's shim with Secure Boot on (use SB_KEYS=owner)")
        return "factory"
    return "owner"


def owner_db_cert():
    from .sync import owner_db_cert as f
    return f()


def create_keys(actions):
    if keys_exist():
        log(f"Secure Boot keys already exist in {sbctl_dir()}/keys (never regenerated)")
        return
    artifacts.fetch_tools()
    actions.do(f"write a private sbctl configuration in {sbctl_dir()}", write_sbctl_config)
    argv, env = artifacts.sbctl_cmd()
    actions.cmd([*argv, "create-keys"], f"create your own PK, KEK and db keys in {sbctl_dir()}/keys")


def backup_vars():
    d = os.path.join(STATE, "backup", time.strftime("secureboot-%Y%m%d-%H%M%S"))
    os.makedirs(d, mode=0o700)
    for name, guid in SB_VARS + [(v, efi.EFI_GLOBAL) for v in DEFAULT_VARS] + \
            [("MokListRT", efi.SHIM_GUID), ("SecureBoot", efi.EFI_GLOBAL), ("SetupMode", efi.EFI_GLOBAL)]:
        src = f"{efi.EFIVARS}/{name}-{guid}"
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(d, f"{name}-{guid}"))
    atomic_write(os.path.join(d, "summary.json"), json.dumps(status(), indent=2) + "\n")
    log(f"saved the current Secure Boot variables to {d}")
    return d


def _check_db(extra_cns):
    cns = efi.cert_cns(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB))
    owner = owner_db_cert()
    problems = []
    if not any(any(ms in c for ms in efi.MICROSOFT_DB_ANY) for c in cns):
        problems.append("Microsoft's UEFI CA (which signs Fedora's shim) is missing from db")
    if owner is None or owner not in efi.certs_in(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB)):
        problems.append("your own db certificate isn't in db")
    for want in extra_cns:
        if want not in cns:
            problems.append(f"{want} isn't in db")
    return cns, problems


def _check_kek():
    cns = efi.cert_cns(efi.efivar_data("KEK"))
    problems = []
    if not any(any(ms in c for ms in efi.MICROSOFT_KEK_ANY) for c in cns):
        problems.append("Microsoft's KEK is missing (Windows/dbx updates need it)")
    if not any("Key Exchange Key" in c or "KEK" in c for c in cns):
        problems.append("your own KEK isn't in KEK")
    return cns, problems


def enroll(actions, with_cachyos_ca=False, assume_yes=False):
    """Enroll own keys + Microsoft's (+ CachyOS EAC CA) in three verified steps."""
    s = efi.secure_boot_state()
    step("Checking the firmware is ready for key enrollment")
    if s["setup_mode"] is not True:
        raise Error(
            "the firmware isn't in Setup Mode. In the BIOS (Ally X: hold Volume Down while powering on), "
            "go to Security > Secure Boot > Key Management, choose 'Clear Secure Boot keys' (or 'Delete all "
            "keys'), save, boot SteamOS from its normal entry with Secure Boot off, and run this again.")
    if not keys_exist():
        raise Error("no keys yet: run `eacsteam sb create-keys` first")
    defaults = [v for v in DEFAULT_VARS if efi.efivar(v) is not None]
    if "dbDefault" not in defaults or "PKDefault" not in defaults:
        warn("the firmware doesn't expose factory default keys (PKDefault/dbDefault). 'Restore factory "
             "keys' in the BIOS may still work, but eacsteam can't confirm it.")
        if not confirm("Continue without confirmed factory defaults?", assume_yes, strong=True):
            raise Error("cancelled")
    if actions.apply:
        backup_vars()

    argv, env = artifacts.sbctl_cmd()
    extra_cns = []
    custom = []
    if with_cachyos_ca:
        src = _cachyos_ca()
        dst = os.path.join(sbctl_dir(), "keys", "custom", "db", "cachyos-eac-ca.der")
        actions.do(f"stage the CachyOS EAC CA for db ({dst})", _copy, src, dst)
        custom = ["--custom"]
        extra_cns.append("CachyOS EAC CA")

    def enroll_part(part):
        p = run([*argv, "enroll-keys", "--microsoft", *custom, "--partial", part], check=False, env=env)
        out = (p.stdout or "") + (p.stderr or "")
        if p.returncode != 0:
            raise Error(f"sbctl refused to enroll {part} (nothing after this was changed; the firmware is "
                        f"still in Setup Mode, so everything boots):\n{out.strip()}")
        log(out.strip())

    step("Step 1/3: db (allowed signers: Microsoft's CAs, your key" + (", CachyOS EAC CA" if custom else "") + ")")
    actions.do("enroll db", enroll_part, "db")
    if actions.apply:
        cns, problems = _check_db(extra_cns)
        if problems:
            raise Error("db check failed, stopping before KEK and PK (still Setup Mode, so everything "
                        f"boots): {'; '.join(problems)}. db now holds: {cns}")
        log(f"db verified: {', '.join(cns)}")

    step("Step 2/3: KEK")
    actions.do("enroll KEK", enroll_part, "KEK")
    if actions.apply:
        cns, problems = _check_kek()
        if problems:
            raise Error(f"KEK check failed, stopping before PK (still Setup Mode): {'; '.join(problems)}")
        log(f"KEK verified: {', '.join(cns)}")

    step("Step 3/3: PK (this ends Setup Mode)")
    if actions.apply and not confirm(
            "db and KEK are verified. Enrolling the PK ends Setup Mode: from then on the firmware only starts "
            "boot loaders signed by Microsoft or by your key. Turn Secure Boot on in the BIOS afterwards.",
            assume_yes, strong=True):
        raise Error("stopped before the PK; the firmware stays in Setup Mode (everything boots)")
    actions.do("enroll PK", enroll_part, "PK")
    if actions.apply:
        after = efi.secure_boot_state()
        if after["setup_mode"]:
            raise Error("the firmware still reports Setup Mode after enrolling the PK; nothing is enforced. "
                        "Check the BIOS, then run `eacsteam sb status`.")
        log("keys enrolled. Next: enable Secure Boot in the BIOS, then run `eacsteam setup` again.")


def _copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)


def _cachyos_ca():
    for k in artifacts.installed_kernels():
        if k["vendor"] == "cachyos":
            return os.path.join(artifacts.kernel_dir(k["id"]), k["trust_cert"])
    raise Error("add a CachyOS kernel first (`eacsteam kernels add cachyos-eac-...`): its CA comes with it")
