"""`eacsteam check`: the running boot against EAC Linux v2's published requirements.

Ported from samos667/eacnix's eacnix-check (TCG2 event log parser, MOK and
Authenticode checks) and kept in line with Bazzite's `ujust check-anticheat`
verdicts. A pass means "meets the published list", not "EAC accepts it".
Run as root: the TPM event log and shim's MOK lists are root-only.
"""

import os
import re
import struct

from . import artifacts, efi
from .common import STATE, read_text, sha256_file

EVENT_LOG = "/sys/kernel/security/tpm0/binary_bios_measurements"
EV_IPL = 0xD
EV_EFI_BOOT_SERVICES_APPLICATION = 0x80000003
EV_EFI_ACTION = 0x80000007
EV_EFI_VARIABLE_AUTHORITY = 0x800000E0
PASS, WARN, FAIL, UNKNOWN = "pass", "warn", "fail", "unknown"


def parse_event_log(data):
    off = 8 + 20
    (size,) = struct.unpack_from("<I", data, off)
    spec = data[off + 4:off + 4 + size]
    off += 4 + size
    if not spec.startswith(b"Spec ID Event03"):
        raise ValueError("not a crypto-agile (TCG2) event log")
    (count,) = struct.unpack_from("<I", spec, 24)
    sizes = dict(struct.unpack_from("<HH", spec, 28 + 4 * i) for i in range(count))
    events = []
    while off + 12 <= len(data):
        pcr, etype, nd = struct.unpack_from("<III", data, off)
        off += 12
        for _ in range(nd):
            (alg,) = struct.unpack_from("<H", data, off)
            off += 2 + sizes[alg]
        (size,) = struct.unpack_from("<I", data, off)
        events.append((pcr, etype, data[off + 4:off + 4 + size]))
        off += 4 + size
    return events


def variable_event(data):
    name_len, data_len = struct.unpack_from("<QQ", data, 16)
    name = data[32:32 + 2 * name_len].decode("utf-16le", errors="replace")
    return name, data[32 + 2 * name_len:32 + 2 * name_len + data_len]


def image_event(data):
    (dp_len,) = struct.unpack_from("<Q", data, 24)
    return efi.file_paths(data[32:32 + dp_len])


class Report:
    def __init__(self):
        self.results = []

    def add(self, cid, req, status, detail):
        self.results.append({"id": cid, "requirement": req, "status": status, "detail": detail})


def _cmdline():
    return (read_text("/proc/cmdline", "") or "").split()


def check_boot_path(r):
    req = "Separate compliant boot entry (eacsteam EAC)"
    cur = efi.boot_current()
    cmd = _cmdline()
    if cur is None:
        return r.add("boot-path", req, UNKNOWN, "no BootCurrent (not booted through UEFI?)")
    e = efi.boot_option(cur) or {}
    shim = "\\EFI\\eacsteam\\shimx64.efi"
    loader = efi.utf16z(efi.efivar_data("LoaderInfo", efi.LOADER_GUID) or b"")
    problems = []
    if (e.get("path") or "").lower() != shim.lower():
        problems.append(f"firmware started Boot{cur:04X} ({e.get('label')!r}, {e.get('path') or '?'}), not {shim}")
    if loader and not loader.startswith("GRUB"):
        problems.append(f"loader is {loader!r}, not the vendor grub")
    if "eacsteam.boot=eac" not in cmd:
        problems.append("this isn't the EAC entry (no eacsteam.boot=eac on the command line)")
    if not any(a.startswith("BOOT_IMAGE=") and _ours(a) for a in cmd):
        problems.append("kernel wasn't loaded from eacsteam's kernels on the ESP")
    r.add("boot-path", req, FAIL if problems else PASS,
          "; ".join(problems) or f"Boot{cur:04X} {e.get('label')!r} -> {e.get('path')}; loader {loader or '?'}")


def _ours(path):
    """A kernel path from eacsteam's menu: <ESP>/EFI/eacsteam/kernels/ (or /home's store, before 0.2)."""
    p = path.lower()
    return "/efi/eacsteam/kernels/" in p or "/store/kernels/" in p


def check_secure_boot(r):
    req = "UEFI Secure Boot"
    s = efi.secure_boot_state()
    if s["secure_boot"] is None:
        return r.add("secure-boot", req, UNKNOWN, "no SecureBoot variable")
    if not s["secure_boot"] or s["setup_mode"]:
        return r.add("secure-boot", req, FAIL, f"SecureBoot={int(bool(s['secure_boot']))}, SetupMode={int(bool(s['setup_mode']))}")
    state = None
    try:
        state = open(f"{efi.MOK_VARIABLES}/MokSBStateRT", "rb").read()
    except OSError:
        state = efi.efivar_data("MokSBStateRT", efi.SHIM_GUID)
    if state and state[:1] == b"\x01":
        return r.add("secure-boot", req, FAIL, "shim's validation is disabled (mokutil --enable-validation fixes it)")
    r.add("secure-boot", req, PASS, "enabled, user mode, shim validating")


def check_tpm(r):
    major = read_text("/sys/class/tpm/tpm0/tpm_version_major")
    if major is None:
        return r.add("tpm", "TPM 2.0", FAIL, "no TPM at /sys/class/tpm/tpm0 (enable fTPM in the BIOS)")
    r.add("tpm", "TPM 2.0", PASS if major.strip() == "2" else FAIL, f"TPM version {major.strip()}")


def check_event_log(r):
    try:
        data = open(EVENT_LOG, "rb").read()
    except PermissionError:
        for cid, req in (("measured-chain", "Measured boot: boot chain"),
                         ("measured-authority", "Measured boot: firmware verified shim"),
                         ("dma-protection", "IOMMU: pre-boot DMA protection")):
            r.add(cid, req, UNKNOWN, "the TPM event log is root-only; run with sudo")
        return
    except FileNotFoundError:
        for cid, req in (("measured-chain", "Measured boot: boot chain"),
                         ("measured-authority", "Measured boot: firmware verified shim"),
                         ("dma-protection", "IOMMU: pre-boot DMA protection")):
            r.add(cid, req, FAIL, "no TPM event log")
        return
    events = parse_event_log(data)
    apps = [image_event(d) for p, t, d in events if p == 4 and t == EV_EFI_BOOT_SERVICES_APPLICATION]
    chain = ["\\efi\\eacsteam\\shimx64.efi", "\\efi\\eacsteam\\grubx64.efi"]
    ipl = [d.rstrip(b"\0").decode(errors="replace") for p, t, d in events if t == EV_IPL and p in (8, 9)]
    kernel_read = any(_ours(s) and "vmlinuz" in s and not s.startswith(("grub_cmd", "kernel_cmdline")) for s in ipl)
    cmdline = any(s.startswith("kernel_cmdline:") for s in ipl)
    shown = " -> ".join(a or "<kernel>" for a in apps)
    problems = []
    if [a.lower() for a in apps[:2]] != chain or any(apps[2:]) or len(apps) > 3:
        problems.append(f"PCR 4 holds {shown}; expected shim -> grub (-> kernel) only")
    if not kernel_read:
        problems.append("grub didn't measure the kernel image (PCR 9)")
    if not cmdline:
        problems.append("grub didn't measure the kernel command line (PCR 8)")
    r.add("measured-chain", "Measured boot: boot chain", FAIL if problems else PASS,
          "; ".join(problems) or f"PCR 4: {shown}; kernel (PCR 9) and command line (PCR 8) measured")

    auth = [variable_event(d) for p, t, d in events if p == 7 and t == EV_EFI_VARIABLE_AUTHORITY]
    db = [efi.common_name(v[16:]) for n, v in auth if n == "db"]
    if db:
        r.add("measured-authority", "Measured boot: firmware verified shim", PASS, f"approved by db: {', '.join(db)}")
    else:
        r.add("measured-authority", "Measured boot: firmware verified shim", WARN,
              "no db authority event in PCR 7 (firmware didn't verify shim, or doesn't log it)")
    actions = [d.rstrip(b"\0").decode(errors="replace") for p, t, d in events if p == 7 and t == EV_EFI_ACTION]
    if any("DMA Protection Disabled" in a for a in actions):
        r.add("dma-protection", "IOMMU: pre-boot DMA protection", WARN, "firmware logged 'DMA Protection Disabled'")
    else:
        r.add("dma-protection", "IOMMU: pre-boot DMA protection", PASS, "not reported as disabled")


def check_kernel(r):
    req = "Signed kernel and modules (well-known keys)"
    release = os.uname().release
    k = artifacts.kernel_by_release(release)
    if not k:
        return r.add("signed-kernel", req, FAIL, f"running {release}, which isn't an eacsteam vendor kernel")
    path = os.path.join(artifacts.kernel_dir(k["id"]), "vmlinuz")
    problems, notes = [], []
    if sha256_file(path) != k["vmlinuz_sha256"]:
        problems.append(f"{path} changed since it was downloaded")
    with open(path, "rb") as f:
        blobs = efi.authenticode_blobs(f.read())
    signer = next((w for w in map(efi.well_known, blobs or []) if w), None)
    if not blobs:
        problems.append("the kernel image isn't signed")
    elif signer is None:
        problems.append("the kernel isn't signed by a well-known key")
    else:
        notes.append(f"signed under '{signer}'")
        if "CachyOS" in signer:
            notes.append("CachyOS: Epic lists it as tested; not on Epic's October key list")
    tainted = int((read_text("/proc/sys/kernel/tainted", "0") or "0").strip() or 0)
    unsigned = [m for m in sorted(os.listdir("/sys/module"))
                if os.path.isfile(f"/sys/module/{m}/taint") and "E" in (read_text(f"/sys/module/{m}/taint") or "")]
    if unsigned:
        problems.append(f"unsigned modules loaded (taint E): {', '.join(unsigned)}")
    elif tainted & (1 << 13):
        problems.append("an unsigned module was loaded during this boot (reboot to clear)")
    if tainted & (1 << 12):
        oot = [m for m in sorted(os.listdir("/sys/module"))
               if os.path.isfile(f"/sys/module/{m}/taint") and "O" in (read_text(f"/sys/module/{m}/taint") or "")]
        notes.append(f"vendor-signed out-of-tree modules: {', '.join(oot) or 'one was loaded earlier'}")
    r.add("signed-kernel", req, FAIL if problems else PASS,
          "; ".join(problems) if problems else f"{release} ({k['title']}), no unsigned modules; " + "; ".join(notes))


def check_lockdown(r):
    req = "Kernel lockdown (integrity, explicit)"
    mode = read_text("/sys/kernel/security/lockdown")
    if mode is None:
        return r.add("lockdown", req, FAIL, "lockdown LSM not available")
    active = re.search(r"\[(\w+)\]", mode).group(1)
    explicit = "lockdown=integrity" in _cmdline()
    ok = active in ("integrity", "confidentiality") and explicit
    r.add("lockdown", req, PASS if ok else FAIL,
          f"lockdown: {active}; lockdown=integrity on the command line: {'yes' if explicit else 'no'}")


def check_kexec(r):
    v = (read_text("/proc/sys/kernel/kexec_load_disabled", "") or "").strip()
    at_boot = "sysctl.kernel.kexec_load_disabled=1" in _cmdline()
    if not v:
        return r.add("kexec", "kexec disabled at boot", PASS, "the kernel has no kexec")
    ok = v == "1" and at_boot
    r.add("kexec", "kexec disabled at boot", PASS if ok else FAIL,
          f"kexec_load_disabled = {v}; set on the kernel command line: {'yes' if at_boot else 'no'}")


def check_bpf_lsm(r):
    lsms = (read_text("/sys/kernel/security/lsm", "") or "").strip().split(",")
    r.add("bpf-lsm", "BPF LSM loaded and active", PASS if "bpf" in lsms else FAIL, f"active LSMs: {','.join(lsms)}")


def handheld():
    vendor = (read_text("/sys/class/dmi/id/sys_vendor", "") or "").strip()
    chassis = (read_text("/sys/class/dmi/id/chassis_type", "") or "").strip()
    return vendor == "Valve" or chassis in ("30", "31", "32"), chassis


def check_iommu(r):
    req = "IOMMU on, passthrough off (non-handheld)"
    hh, chassis = handheld()
    forced = [a for a in _cmdline() if a in ("iommu=pt", "iommu=off", "iommu.passthrough=1", "amd_iommu=pt",
                                             "amd_iommu=off", "intel_iommu=off")]
    iommus = os.listdir("/sys/class/iommu") if os.path.isdir("/sys/class/iommu") else []
    identity, total = [], 0
    g = "/sys/kernel/iommu_groups"
    if os.path.isdir(g):
        for grp in sorted(os.listdir(g), key=int):
            total += 1
            if (read_text(f"{g}/{grp}/type", "") or "").strip() == "identity":
                identity.extend(f"group {grp}: {d}" for d in os.listdir(f"{g}/{grp}/devices"))
    note = f" (chassis type {chassis}{', counted as handheld' if hh else ''})"
    if forced:
        return r.add("iommu", req, FAIL, f"passthrough forced on the command line: {' '.join(forced)}")
    missing = [a for a in ("iommu.passthrough=0", "intel_iommu=on") if a not in _cmdline()]
    if missing:
        # EAC refuses to start the game without both, AMD included
        return r.add("iommu", req, FAIL, f"missing on the command line (EAC asks for them): {' '.join(missing)}")
    if not iommus:
        if hh:
            return r.add("iommu", req, PASS, "no IOMMU active, but handhelds are exempt" + note)
        return r.add("iommu", req, FAIL, "no IOMMU active: enable IOMMU / AMD-Vi in the BIOS" + note)
    if identity:
        return r.add("iommu", req, PASS if hh else WARN,
                     f"{len(identity)} of {total} groups in passthrough: {'; '.join(identity)}" + note)
    r.add("iommu", req, PASS, f"all {total} IOMMU groups translated" + note)


def check_mok(r):
    req = "Only well-known MOKs"
    from . import mok
    certs = mok.enrolled_certs()
    raw = efi.efivar_data("MokListRT", efi.SHIM_GUID)
    if not certs and raw is None and not os.path.exists(f"{efi.MOK_VARIABLES}/MokListRT"):
        return r.add("mok", req, UNKNOWN, "no MokListRT: shim isn't in this boot's chain")
    exact = []
    vc = os.path.join(artifacts.chain_dir(), "vendor_cert.der")
    if os.path.exists(vc):
        exact.append(open(vc, "rb").read())
    for k in artifacts.installed_kernels():
        if k["trust"] == "mok":
            exact.append(open(os.path.join(artifacts.kernel_dir(k["id"]), k["trust_cert"]), "rb").read())
    verified, by_name, unknown = [], [], []
    for c in certs:
        if c in exact:
            verified.append(efi.common_name(c))
        elif efi.well_known(c):
            by_name.append(efi.common_name(c))
        else:
            unknown.append(efi.common_name(c))
    if unknown:
        return r.add("mok", req, FAIL, f"not well-known: {', '.join(unknown)} (remove with mokutil --delete)")
    hashes = [1 for t, _, _ in efi.signature_lists(raw or b"") if t != efi.X509_GUID]
    detail = f"verified: {', '.join(verified) or 'none'}" + (f"; by name only: {', '.join(by_name)}" if by_name else "")
    if hashes:
        return r.add("mok", req, WARN, detail + f"; {len(hashes)} image hash(es) enrolled (EAC's view unknown)")
    r.add("mok", req, PASS, detail)


def run_checks():
    r = Report()
    check_boot_path(r)
    check_secure_boot(r)
    check_tpm(r)
    check_event_log(r)
    check_kernel(r)
    check_lockdown(r)
    check_kexec(r)
    check_bpf_lsm(r)
    check_iommu(r)
    check_mok(r)
    return r.results


SYMBOL = {PASS: "✓", WARN: "!", FAIL: "✗", UNKNOWN: "?"}


def format_results(results):
    width = max(len(x["requirement"]) for x in results)
    lines = [f"{SYMBOL[x['status']]} {x['status']:<8}{x['requirement']:<{width}}  {x['detail']}" for x in results]
    n = sum(1 for x in results if x["status"] == PASS)
    lines.append(f"\n{n}/{len(results)} passed. These are Epic's published requirements; EAC itself may check more.")
    return "\n".join(lines)
