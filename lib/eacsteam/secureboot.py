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
  * Every Secure Boot variable is saved under STATE/backup/ on each
    `setup --apply` (only when something changed) and before enrolling, and
    eacsteam checks the firmware has factory defaults (PKDefault/KEKDefault/
    dbDefault), so "Restore factory keys" in the BIOS is always a way back.
  * The vendor's own certs (ASUS: "ASUSTeK Notebook SW Key Certificate" in db,
    the ASUS KEK) are kept: eacsteam copies them from the factory defaults or
    the last backup taken before the keys were cleared into sbctl's custom
    cert folders. Not sbctl's --firmware-builtin: on ASUS (and Gigabyte) boards
    it can add duplicates and end in a "Secure Boot Violation" (CachyOS wiki).
    Microsoft's certs are skipped there, sbctl's --microsoft adds them.
  * "Clear Secure Boot keys" may empty dbx (the revocation list) and sbctl
    never writes dbx, so eacsteam puts the larger of dbxDefault and the
    pre-clear backup's dbx back while still in Setup Mode, before the PK.

eacsteam's own keys live in STATE/sbctl (on /home, kept across SteamOS
updates and eacsteam updates). They're created once and never regenerated.
"""

import datetime
import hashlib
import json
import os
import shutil
import struct
import subprocess
import time
import uuid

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
    out["owner_pk_enrolled"] = pk_is_ours()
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


def pk_is_ours():
    k = os.path.join(sbctl_dir(), "keys", "PK", "PK.pem")
    try:
        import base64
        import re
        pem = open(k).read()
        der = base64.b64decode("".join(re.search(r"-----BEGIN CERTIFICATE-----(.*?)-----END", pem, re.S).group(1).split()))
    except (OSError, AttributeError, ValueError):
        return False
    return der in efi.certs_in(efi.efivar_data("PK"))


def owner_keys_enrolled():
    """Owner PK in place and our cert in db. True even before ASUS firmware leaves Setup Mode."""
    return pk_is_ours() and bool(owner_db_cert() and owner_db_cert() in efi.certs_in(
        efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB)))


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


def backup_root():
    return os.path.join(STATE, "backup")


def _backup_names():
    return SB_VARS + [(v, efi.EFI_GLOBAL) for v in DEFAULT_VARS] + \
        [("MokListRT", efi.SHIM_GUID), ("SecureBoot", efi.EFI_GLOBAL), ("SetupMode", efi.EFI_GLOBAL)]


def _vars_digest():
    h = hashlib.sha256()
    for name, guid in _backup_names():
        h.update(f"{name}-{guid}\0".encode())
        try:
            with open(f"{efi.EFIVARS}/{name}-{guid}", "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"-")
    return h.hexdigest()


def backups():
    """Newest first: [(dir, summary dict)]."""
    root = backup_root()
    out = []
    for d in sorted(os.listdir(root), reverse=True) if os.path.isdir(root) else []:
        if not d.startswith("secureboot-"):
            continue
        try:
            with open(os.path.join(root, d, "summary.json")) as f:
                out.append((os.path.join(root, d), json.load(f)))
        except (OSError, ValueError):
            continue
    return out


def backup_vars(force=False):
    """Copy every Secure Boot variable to STATE/backup/secureboot-<time>/. Skipped when
    nothing changed since the newest backup (unless force)."""
    digest = _vars_digest()
    if not force:
        prev = backups()
        if prev and prev[0][1].get("digest") == digest:
            return prev[0][0]
    d = os.path.join(backup_root(), time.strftime("secureboot-%Y%m%d-%H%M%S"))
    os.makedirs(d, mode=0o700, exist_ok=True)
    for name, guid in _backup_names():
        src = f"{efi.EFIVARS}/{name}-{guid}"
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(d, f"{name}-{guid}"))
    summary = dict(status(), digest=digest, time=int(time.time()))
    atomic_write(os.path.join(d, "summary.json"), json.dumps(summary, indent=2) + "\n")
    log(f"saved the current Secure Boot variables to {d}")
    return d


def _backup_var(d, name, guid):
    try:
        with open(os.path.join(d, f"{name}-{guid}"), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    return raw[4:] if len(raw) >= 4 else None


def pre_clear_backup():
    """Newest backup taken while the vendor's keys were still enrolled."""
    for d, summ in backups():
        if not summ.get("setup_mode") and summ.get("PK"):
            return d
    return None


# What sbctl 0.18's --microsoft enrolls (certs/microsoft/{db,KEK} in its source).
SBCTL_MICROSOFT_CNS = {
    "Microsoft Corporation UEFI CA 2011", "Microsoft Windows Production PCA 2011", "Windows UEFI CA 2023",
    "Microsoft UEFI CA 2023", "Microsoft Option ROM UEFI CA 2023",
    "Microsoft Corporation KEK CA 2011", "Microsoft Corporation KEK 2K CA 2023",
}
CUSTOM_PREFIX = "vendor-"


def vendor_certs():
    """{"db": [der], "KEK": [der]}: the firmware vendor's own certs to keep."""
    sources = {"db": [efi.efivar_data("dbDefault")], "KEK": [efi.efivar_data("KEKDefault")]}
    pre = pre_clear_backup()
    if pre:
        sources["db"].append(_backup_var(pre, "db", efi.EFI_IMAGE_SECURITY_DB))
        sources["KEK"].append(_backup_var(pre, "KEK", efi.EFI_GLOBAL))
    owner = owner_db_cert()
    out = {}
    for var, datas in sources.items():
        seen, keep = set(), []
        for data in datas:
            for der in efi.certs_in(data):
                if der in seen or der == owner or efi.common_name(der) in SBCTL_MICROSOFT_CNS:
                    continue
                seen.add(der)
                keep.append(der)
        out[var] = keep
    return out


def custom_dir(var):
    return os.path.join(sbctl_dir(), "keys", "custom", var)


def stage_vendor_certs(actions, certs):
    """Put the vendor certs into sbctl's custom folders (and drop stale ones we put there)."""
    for var, ders in certs.items():
        want = {f"{CUSTOM_PREFIX}{hashlib.sha256(d).hexdigest()[:16]}.der": d for d in ders}
        d = custom_dir(var)
        have = {f for f in os.listdir(d) if f.startswith(CUSTOM_PREFIX)} if os.path.isdir(d) else set()
        for name in sorted(have - set(want)):
            actions.do(f"remove an old vendor cert from {var} staging ({name})", os.unlink, os.path.join(d, name))
        for name, der in want.items():
            if name in have:
                continue
            actions.do(f"keep the vendor's {var} cert '{efi.common_name(der)}' ({os.path.join(d, name)})",
                       _write_bytes, os.path.join(d, name), der)


def _write_bytes(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    atomic_write(path, data, mode=0o600)


def has_custom_certs():
    return any(os.path.isdir(custom_dir(v)) and os.listdir(custom_dir(v)) for v in ("db", "KEK"))


# --- dbx -----------------------------------------------------------------------------------------

EFI_CERT_TYPE_PKCS7_GUID = uuid.UUID("4aafd29d-68df-49ee-8aa9-347d375665a7")
DBX_ATTRS = 0x27  # NV | BS | RT | TIME_BASED_AUTHENTICATED_WRITE_ACCESS


def dbx_source():
    """(label, data) of the fullest revocation list we know of, or (None, None)."""
    cands = [("factory default (dbxDefault)", efi.efivar_data("dbxDefault"))]
    pre = pre_clear_backup()
    if pre:
        cands.append((f"backup {os.path.basename(pre)}", _backup_var(pre, "dbx", efi.EFI_IMAGE_SECURITY_DB)))
    cands = [(lbl, d) for lbl, d in cands if d and efi.signature_lists(d)]
    if not cands:
        return None, None
    return max(cands, key=lambda c: len(efi.signature_lists(c[1])))


def setup_mode_auth_payload(esl, now=None):
    """EFI_VARIABLE_AUTHENTICATION_2 with an empty PKCS7 signature, then the list: what
    firmware takes for db/dbx writes in Setup Mode (efitools' `efi-updatevar -e` does this)."""
    t = now or datetime.datetime.now(datetime.timezone.utc)
    efi_time = struct.pack("<HBBBBBBIhBB", t.year, t.month, t.day, t.hour, t.minute, t.second, 0, 0, 0, 0, 0)
    win_cert = struct.pack("<IHH", 24, 0x0200, 0x0EF1) + EFI_CERT_TYPE_PKCS7_GUID.bytes_le
    return efi_time + win_cert + esl


def _write_dbx(data):
    path = f"{efi.EFIVARS}/dbx-{efi.EFI_IMAGE_SECURITY_DB}"
    if os.path.exists(path):
        subprocess.run(["chattr", "-i", path], capture_output=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        os.write(fd, struct.pack("<I", DBX_ATTRS) + setup_mode_auth_payload(data))
    finally:
        os.close(fd)


def restore_dbx(actions):
    """Never fatal: a missing dbx makes revoked boot loaders bootable again, it doesn't
    stop anything from booting."""
    cur = efi.efivar_data("dbx", efi.EFI_IMAGE_SECURITY_DB)
    have = len(efi.signature_lists(cur or b""))
    label, src = dbx_source()
    if src is None:
        warn("no factory or backed-up revocation list (dbx) found; leaving dbx as it is")
        return
    want = len(efi.signature_lists(src))
    if have >= want:
        log(f"dbx already has {have} entries (the {label} has {want}); keeping it")
        return
    if efi.secure_boot_state()["setup_mode"] is not True:
        warn("dbx is emptier than the factory one, but the firmware is no longer in Setup Mode; "
             "'Restore factory keys' in the BIOS brings it back")
        return

    def write():
        try:
            _write_dbx(src)
        except OSError as e:
            warn(f"the firmware refused the revocation list ({e}); dbx stays at {have} entries. "
                 "Everything still boots; 'Restore factory keys' in the BIOS brings it back.")
            return
        now = len(efi.signature_lists(efi.efivar_data("dbx", efi.EFI_IMAGE_SECURITY_DB) or b""))
        (log if now >= want else warn)(f"dbx now has {now} entries (wanted {want} from the {label})")

    actions.do(f"restore the revocation list (dbx): {want} entries from the {label} (it has {have} now)", write)


def _check_db(extra_cns, extra_ders=()):
    cns = efi.cert_cns(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB))
    enrolled = efi.certs_in(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB))
    owner = owner_db_cert()
    problems = []
    if not any(any(ms in c for ms in efi.MICROSOFT_DB_ANY) for c in cns):
        problems.append("Microsoft's UEFI CA (which signs Fedora's shim) is missing from db")
    if owner is None or owner not in efi.certs_in(efi.efivar_data("db", efi.EFI_IMAGE_SECURITY_DB)):
        problems.append("your own db certificate isn't in db")
    for want in extra_cns:
        if want not in cns:
            problems.append(f"{want} isn't in db")
    for der in extra_ders:
        if der not in enrolled:
            problems.append(f"the vendor's cert '{efi.common_name(der)}' isn't in db")
    return cns, problems


def _check_kek(extra_ders=()):
    cns = efi.cert_cns(efi.efivar_data("KEK"))
    enrolled = efi.certs_in(efi.efivar_data("KEK"))
    problems = [f"the vendor's KEK '{efi.common_name(d)}' isn't in KEK" for d in extra_ders if d not in enrolled]
    if not any(any(ms in c for ms in efi.MICROSOFT_KEK_ANY) for c in cns):
        problems.append("Microsoft's KEK is missing (Windows/dbx updates need it)")
    if not any("Key Exchange Key" in c or "KEK" in c for c in cns):
        problems.append("your own KEK isn't in KEK")
    return cns, problems


def enroll(actions, with_cachyos_ca=False, assume_yes=False, keep_vendor=True):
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
        backup_vars(force=True)

    argv, env = artifacts.sbctl_cmd()
    extra_cns = []
    vendor = vendor_certs() if keep_vendor else {"db": [], "KEK": []}
    if keep_vendor:
        if not pre_clear_backup() and not (vendor["db"] or vendor["KEK"]):
            warn("found no vendor certs to keep (no factory defaults and no backup from before the "
                 "keys were cleared)")
        stage_vendor_certs(actions, vendor)
    if with_cachyos_ca:
        src = _cachyos_ca()
        dst = os.path.join(custom_dir("db"), "cachyos-eac-ca.der")
        actions.do(f"stage the CachyOS EAC CA for db ({dst})", _copy, src, dst)
        extra_cns.append("CachyOS EAC CA")
    custom = ["--custom"] if (with_cachyos_ca or vendor["db"] or vendor["KEK"] or has_custom_certs()) else []

    def enroll_part(part):
        # efivarfs marks every variable it creates immutable (db after step 1, say); sbctl
        # refuses any step while any key file has that flag, and the write itself needs it off
        guid = efi.EFI_IMAGE_SECURITY_DB if part == "db" else efi.EFI_GLOBAL
        target = f"{efi.EFIVARS}/{part}-{guid}"
        if os.path.exists(target):
            subprocess.run(["chattr", "-i", target], capture_output=True)
        p = run([*argv, "enroll-keys", "--microsoft", *custom, "--ignore-immutable", "--partial", part],
                check=False, env=env)
        out = (p.stdout or "") + (p.stderr or "")
        if p.returncode != 0:
            raise Error(f"sbctl refused to enroll {part} (nothing after this was changed; the firmware is "
                        f"still in Setup Mode, so everything boots):\n{out.strip()}")
        log(out.strip())

    step("Step 1/3: db (allowed signers: Microsoft's CAs, your key"
         + (", CachyOS EAC CA" if with_cachyos_ca else "")
         + (f", the vendor's {', '.join(efi.common_name(d) for d in vendor['db'])}" if vendor["db"] else "") + ")")
    actions.do("enroll db", enroll_part, "db")
    if actions.apply:
        cns, problems = _check_db(extra_cns, vendor["db"])
        if problems:
            raise Error("db check failed, stopping before KEK and PK (still Setup Mode, so everything "
                        f"boots): {'; '.join(problems)}. db now holds: {cns}")
        log(f"db verified: {', '.join(cns)}")

    step("Step 2/3: KEK")
    actions.do("enroll KEK", enroll_part, "KEK")
    if actions.apply:
        cns, problems = _check_kek(vendor["KEK"])
        if problems:
            raise Error(f"KEK check failed, stopping before PK (still Setup Mode): {'; '.join(problems)}")
        log(f"KEK verified: {', '.join(cns)}")

    step("Revocation list (dbx)")
    restore_dbx(actions)

    step("Step 3/3: PK (this ends Setup Mode)")
    if actions.apply and not confirm(
            "db and KEK are verified. Enrolling the PK ends Setup Mode: from then on the firmware only starts "
            "boot loaders signed by Microsoft or by your key. Turn Secure Boot on in the BIOS afterwards.",
            assume_yes, strong=True):
        raise Error("stopped before the PK; the firmware stays in Setup Mode (everything boots)")
    actions.do("enroll PK", enroll_part, "PK")
    if actions.apply:
        if not pk_is_ours():
            raise Error("the PK didn't end up in the firmware; it's still in Setup Mode, so everything boots. "
                        "Run setup again.")
        if efi.secure_boot_state()["setup_mode"]:
            # ASUS (AMI) firmware flips SetupMode only at the next reset
            log("keys enrolled; this firmware leaves Setup Mode at the next restart")
        else:
            log("keys enrolled")


def _copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)


def _cachyos_ca():
    for k in artifacts.installed_kernels():
        if k["vendor"] == "cachyos":
            return os.path.join(artifacts.kernel_dir(k["id"]), k["trust_cert"])
    raise Error("add a CachyOS kernel first (`eacsteam kernels add cachyos-eac-...`): its CA comes with it")
