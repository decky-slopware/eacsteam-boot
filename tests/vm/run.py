#!/usr/bin/env python3
"""Boot eacsteam's real boot chain in QEMU + OVMF (Secure Boot) + swtpm.

Uses eacsteam's own code for everything it can: fetching and verifying shim,
grub and kernels, creating owner keys with sbctl, signing the "Valve kernel"
copy, building initrd add-ons, copying kernels to the ESP and generating the
stub and menu (all into a staging ESP via EACSTEAM_ESP). The disk mirrors the
Ally X: /home is ext4 with casefold (unreadable for grub), so everything grub
needs must come from the ESP. Only SteamOS itself is faked: a btrfs "rootfs-A"
holds a tiny busybox "Valve initramfs" whose /init
prints what EAC checks (lockdown, LSMs, kexec, Secure Boot, the add-on's
modules) and powers off.

Scenarios (each gets its own firmware variables and disk):
  eac-bazzite   MS keys + Universal Blue MOK      -> Bazzite kernel must boot, lockdown=integrity
  eac-cachyos   MS keys + CachyOS EAC CA in db    -> CachyOS kernel must boot
  sb-owner      MS keys + owner db cert only      -> owner-signed "Valve kernel" copy must boot
  neg-no-mok    MS keys only                      -> Bazzite kernel must be REFUSED (SB really enforced)
  sb-off        no keys (Setup Mode, SB off)      -> Bazzite kernel boots (nothing breaks with SB off)

Needs: qemu-system-x86_64, OVMF 4M secboot images, swtpm, mkfs.vfat, mtools,
mkfs.ext4 (casefold), mkfs.btrfs, sgdisk, busybox (static), bsdtar, depmod, virt-fw-vars
(pip install virt-firmware). Root not required. TCG works but is slow:
    python3 tests/vm/run.py [--only NAME ...] [--seed DIR] [--jobs N]
--seed DIR: files to pre-load into the download cache (matched by sha256).
"""

import argparse
import concurrent.futures as cf
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
OUT = os.environ.get("EACSTEAM_VM_OUT", os.path.join(HERE, "out"))
os.environ["EACSTEAM_STATE"] = os.path.join(OUT, "state")
sys.path.insert(0, os.path.join(REPO, "lib"))

from eacsteam import artifacts, bootcfg, initrd, install, secureboot, sync  # noqa: E402
from eacsteam.common import ESP_BOOT_REL, STATE, Actions, load_config  # noqa: E402

OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd"
OVMF_VARS_MS = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"
OVMF_VARS_EMPTY = "/usr/share/OVMF/OVMF_VARS_4M.fd"
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
OWNER_GUID = "a7f3e3a2-6b1e-4c3d-9a63-0b4c4b4d0e11"
UUID_ESP, UUID_HOME = "1234ABCD", "8f2a6d1e-6b55-4f0c-9b1c-2a5e3c7d9e01"
UUID_ROOTFS = "3c1f7a52-9d4e-4b8a-a6f1-5e2d7c9b0a13"
ESP_FS_UUID = f"{UUID_ESP[:4]}-{UUID_ESP[4:]}"   # how grub and blkid spell a FAT serial
VALVE_ARGS = ["console=ttyS0,115200", "panic=-1", "loglevel=4", "iommu=pt", "amd_iommu=off", "rd.systemd.gpt_auto=no"]
BAZZITE = "bazzite-7.2.9-ogc3.1.fc44"
CACHY = "cachyos-eac-7.3.7-3"

SCENARIOS = {
    "eac-bazzite": {"vars": "ms", "mok": True, "entry": "eac", "default": BAZZITE, "expect": "boot",
                    "lockdown": "integrity", "tpm": True, "via_grubenv": True},
    "eac-cachyos": {"vars": "ms", "db_cachyos": True, "entry": "eac", "default": CACHY, "expect": "boot",
                    "lockdown": "integrity"},
    "sb-owner": {"vars": "ms", "db_owner": True, "entry": "sb", "default": BAZZITE, "expect": "boot"},
    "neg-no-mok": {"vars": "ms", "entry": "eac", "default": BAZZITE, "expect": "refuse"},
    "sb-off": {"vars": "empty", "entry": "eac", "default": BAZZITE, "expect": "boot", "sb_off": True},
}

REFUSED = re.compile(r"(?i)verification failed|security violation|bad shim signature|"
                     r"you need to load the kernel first|invalid signature|access denied")

INIT = r"""#!/bin/busybox sh
/bin/busybox --install -s /bin
mkdir -p /proc /sys /dev /run
[ -e /lib ] || ln -s usr/lib /lib   # as in mkinitcpio images
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
mount -t securityfs sec /sys/kernel/security 2>/dev/null
mount -t efivarfs efivars /sys/firmware/efi/efivars 2>/dev/null
k=$(uname -r)
echo "EACTEST-BEGIN"
echo "EACTEST kver=$k"
echo "EACTEST cmdline=$(cat /proc/cmdline)"
echo "EACTEST lockdown=$(cat /sys/kernel/security/lockdown 2>&1)"
echo "EACTEST lsm=$(cat /sys/kernel/security/lsm 2>&1)"
echo "EACTEST kexec=$(cat /proc/sys/kernel/kexec_load_disabled 2>&1)"
f=$(ls /sys/firmware/efi/efivars/SecureBoot-* 2>/dev/null | head -1)
echo "EACTEST secureboot=$( [ -n "$f" ] && dd if="$f" bs=1 skip=4 count=1 2>/dev/null | od -An -tx1 | tr -d ' ' )"
[ -f /usr/lib/modules/$k/modules.dep ] && echo "EACTEST addon=yes" || echo "EACTEST addon=no"
if grep -qw overlay /proc/filesystems || modprobe overlay; then
  grep -qw overlay /proc/filesystems && echo "EACTEST overlay=yes" || echo "EACTEST overlay=no"
else
  echo "EACTEST overlay=no"
fi
[ -e /sys/kernel/security/tpm0/binary_bios_measurements ] && echo "EACTEST tpmlog=yes" || echo "EACTEST tpmlog=no"
echo "EACTEST-END"
poweroff -f
"""


def sh(*cmd, **kw):
    kw.setdefault("check", True)
    return subprocess.run([str(c) for c in cmd], **kw)


def virt_fw_vars():
    for c in (shutil.which("virt-fw-vars"), os.path.join(os.path.dirname(sys.executable), "virt-fw-vars")):
        if c and os.path.exists(c):
            return c
    raise SystemExit("virt-fw-vars missing: pip install virt-firmware")


def seed_cache(seed):
    cache = os.path.join(STATE, "cache", "downloads")
    os.makedirs(cache, exist_ok=True)
    for root, _, files in os.walk(seed):
        for f in files:
            if not f.endswith((".rpm", ".tar.gz", ".tar.zst", ".tar.xz", ".tar")):
                continue
            p = os.path.join(root, f)
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            dst = os.path.join(cache, h)
            if not os.path.exists(dst):
                os.link(p, dst) if os.stat(p).st_dev == os.stat(cache).st_dev else shutil.copyfile(p, dst)


def prepare():
    """Everything shared by all scenarios, through eacsteam's own code."""
    os.makedirs(STATE, exist_ok=True)
    artifacts.fetch_chain()
    artifacts.fetch_tools()
    for kid in (BAZZITE, CACHY):
        artifacts.fetch_kernel(kid)
    secureboot.create_keys(Actions(True))
    # The fake "Valve kernel": a copy of the CachyOS kernel. In sb-owner only the
    # owner's db cert is trusted, so it boots only if eacsteam's signature works.
    valve = os.path.join(OUT, "valve-vmlinuz")
    shutil.copyfile(os.path.join(artifacts.kernel_dir(CACHY), "vmlinuz"), valve)
    # The fake Valve initramfs (gzip, as mkinitcpio may produce).
    tree = os.path.join(OUT, "valve-initramfs")
    shutil.rmtree(tree, ignore_errors=True)
    os.makedirs(os.path.join(tree, "bin"))
    shutil.copyfile(shutil.which("busybox"), os.path.join(tree, "bin", "busybox"))
    os.chmod(os.path.join(tree, "bin", "busybox"), 0o755)
    with open(os.path.join(tree, "init"), "w") as f:
        f.write(INIT)
    os.chmod(os.path.join(tree, "init"), 0o755)
    with open(os.path.join(OUT, "initramfs-valve.img"), "wb") as f:
        f.write(gzip.compress(initrd.newc_archive(tree)))
    return valve


def fake_info(valve):
    return {
        "slot": "A", "kernel": "/boot/vmlinuz-linux-neptune", "args": VALVE_ARGS,
        "initrds": ["/boot/initramfs-valve.img"], "files_on": "rootfs", "files_dev": "/dev/fake",
        "files_uuid": UUID_ROOTFS,
        "kernel_sha256": hashlib.sha256(open(valve, "rb").read()).hexdigest(),
        "kernel_bytes_path": valve,
    }


def build_disk(name, sc, valve):
    d = os.path.join(OUT, name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    cfg = load_config()
    cfg["DEFAULT_ENTRY"] = "fwsetup" if sc.get("via_grubenv") else sc["entry"]
    cfg["SB_ENTRY"] = "yes" if sc["entry"] == "sb" else "no"
    st = {"active_kernel": sc["default"]}

    # Staging ESP, filled by eacsteam's own code exactly as on the device.
    stage = os.path.join(d, "esp")
    os.makedirs(os.path.join(stage, "EFI", "eacsteam"))
    os.environ["EACSTEAM_ESP"] = stage
    chain = artifacts.chain_dir()
    for f in install.ESP_FILES:
        shutil.copyfile(os.path.join(chain, f), os.path.join(stage, "EFI", "eacsteam", f))
    with open(os.path.join(stage, "EFI", "eacsteam", "grub.cfg"), "w") as f:
        f.write(bootcfg.esp_stub(ESP_FS_UUID, ESP_BOOT_REL))
    install.install_esp_kernels(Actions(True), [k["id"] for k in artifacts.installed_kernels()], True)
    entries = sync.plan_entries(cfg, st, fake_info(valve), ESP_FS_UUID, ESP_BOOT_REL)
    ids = [e["id"] for e in entries]
    assert sc["entry"] in ids, (sc["entry"], ids)
    default = sc["entry"] if not sc.get("via_grubenv") else "eac-" + (CACHY if sc["default"] == BAZZITE else BAZZITE)
    with open(os.path.join(stage, "EFI", "eacsteam", "menu.cfg"), "w") as f:
        f.write(bootcfg.menu(entries, default, 2, ESP_BOOT_REL, ESP_FS_UUID))
    with open(os.path.join(stage, "EFI", "eacsteam", "grubenv"), "wb") as f:
        f.write(bootcfg.grubenv({"next_entry": sc["entry"] if sc.get("via_grubenv") else ""}))
    for e in entries:   # every file the menu names must be in the staging ESP or on rootfs
        for uuid, path in [(e["kernel_fs_uuid"], e["kernel"])] + list(e["initrds"]):
            assert uuid in (ESP_FS_UUID, UUID_ROOTFS), (uuid, path)
            if uuid == ESP_FS_UUID:
                assert os.path.isfile(os.path.join(stage, path.lstrip("/"))), path

    size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(stage) for f in fs)
    esp = os.path.join(d, "esp.img")
    sh("truncate", "-s", f"{max(256, size // (1 << 20) + 64)}M", esp)
    sh("mkfs.vfat", "-F", "32", "-n", "esp", "-i", UUID_ESP, esp, stdout=subprocess.DEVNULL)
    sh("mcopy", "-s", "-i", esp, os.path.join(stage, "EFI"), "::/")

    # rootfs-A (btrfs, like SteamOS): Valve's initramfs at /boot.
    rootfs = os.path.join(d, "rootfs")
    os.makedirs(os.path.join(rootfs, "boot"))
    shutil.copyfile(os.path.join(OUT, "initramfs-valve.img"), os.path.join(rootfs, "boot", "initramfs-valve.img"))
    rimg = os.path.join(d, "rootfs.img")
    sh("truncate", "-s", "160M", rimg)
    sh("mkfs.btrfs", "-q", "-f", "-L", "rootfs", "-U", UUID_ROOTFS, "--rootdir", rootfs, rimg, stdout=subprocess.DEVNULL)
    shutil.rmtree(rootfs)

    # /home as SteamOS formats it: ext4 with casefold, which grub refuses. Nothing on it is used.
    home = os.path.join(d, "home.img")
    sh("truncate", "-s", "64M", home)
    sh("mkfs.ext4", "-q", "-F", "-L", "home", "-U", UUID_HOME, "-O", "casefold,metadata_csum_seed", home)
    shutil.rmtree(stage)

    disk = os.path.join(d, "disk.img")
    parts = [("esp", esp, "ef00"), ("rootfs-A", rimg, "8300"), ("home", home, "8300")]
    total = 2048 + sum(os.path.getsize(p) // 512 for _, p, _ in parts) + 2048
    sh("truncate", "-s", str(total * 512), disk)
    start = 2048
    args = []
    offsets = []
    for i, (label, img, typ) in enumerate(parts, 1):
        n = os.path.getsize(img) // 512
        args += ["-n", f"{i}:{start}:{start + n - 1}", "-t", f"{i}:{typ}", "-c", f"{i}:{label}"]
        offsets.append((img, start))
        start += n
    sh("sgdisk", *args, disk, stdout=subprocess.DEVNULL)  # note: -q makes some sgdisk builds write nothing
    table = sh("sgdisk", "-p", disk, capture_output=True, text=True).stdout
    assert all(lbl in table for lbl, _, _ in parts), table
    for img, off in offsets:
        sh("dd", f"if={img}", f"of={disk}", "bs=512", f"seek={off}", "conv=notrunc", "status=none")
        os.unlink(img)

    # Firmware variables.
    vars_out = os.path.join(d, "vars.fd")
    base = OVMF_VARS_EMPTY if sc["vars"] == "empty" else OVMF_VARS_MS
    vf = [virt_fw_vars(), "-i", base, "-o", vars_out, "--append-boot-filepath", "\\EFI\\eacsteam\\shimx64.efi"]
    if sc.get("mok"):
        vf += ["--add-mok", SHIM_GUID, os.path.join(artifacts.kernel_dir(BAZZITE), "certs", "mok.der")]
    if sc.get("db_cachyos"):
        vf += ["--add-db", OWNER_GUID, os.path.join(artifacts.kernel_dir(CACHY), "certs", "db-ca.der")]
    if sc.get("db_owner"):
        pem = os.path.join(STATE, "sbctl", "keys", "db", "db.pem")
        vf += ["--add-db", OWNER_GUID, pem]
    sh(*vf, stdout=subprocess.DEVNULL)
    return d


def boot(name, sc, d, timeout):
    serial = os.path.join(d, "serial.log")
    cmd = ["qemu-system-x86_64", "-machine", "q35,smm=on", "-accel", "kvm" if os.access("/dev/kvm", os.W_OK) else "tcg", "-cpu", "max", "-m", "2048",
           "-smp", "2", "-global", "driver=cfi.pflash01,property=secure,value=on",
           "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={OVMF_CODE}",
           "-drive", f"if=pflash,format=raw,unit=1,file={d}/vars.fd",
           "-drive", f"file={d}/disk.img,format=raw,if=virtio",
           "-serial", f"file:{serial}", "-display", "none", "-no-reboot", "-nic", "none"]
    tpm = None
    if sc.get("tpm") and shutil.which("swtpm"):
        tdir = os.path.join(d, "tpm")
        os.makedirs(tdir, exist_ok=True)
        sock = os.path.join(tdir, "sock")
        tpm = subprocess.Popen(["swtpm", "socket", "--tpm2", "--tpmstate", f"dir={tdir}",
                                "--ctrl", f"type=unixio,path={sock}"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        for _ in range(50):
            if os.path.exists(sock):
                break
            time.sleep(0.1)
        cmd += ["-chardev", f"socket,id=chrtpm,path={sock}", "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
                "-device", "tpm-tis,tpmdev=tpm0"]
    t0 = time.time()
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(os.path.join(d, "qemu.err"), "w"))
        while p.poll() is None and time.time() - t0 < timeout:
            time.sleep(2)
            log = open(serial, errors="replace").read() if os.path.exists(serial) else ""
            if re.search(r"No bootable option|Press any key to enter the Boot Manager", log):
                break
            if sc["expect"] == "refuse" and re.search(REFUSED, log):
                break
        timed_out = p.poll() is None
        if timed_out:
            p.kill()
        p.wait()
    finally:
        if tpm:
            tpm.kill()
    log = open(serial, errors="replace").read() if os.path.exists(serial) else ""
    return evaluate(name, sc, log, time.time() - t0, timed_out)


def evaluate(name, sc, log, secs, timed_out):
    res = dict(re.findall(r"^EACTEST (\w+)=(.*?)\r?$", log, re.M))
    ok, why = True, []

    def need(cond, msg):
        nonlocal ok
        if not cond:
            ok = False
            why.append(msg)

    if sc["expect"] == "refuse":
        need("EACTEST-BEGIN" not in log, "kernel booted although its signer isn't trusted")
        need(re.search(REFUSED, log), "no sign that shim/grub refused the kernel (did grub even run?)")
    else:
        need("EACTEST-END" in log, "the fake SteamOS initramfs never finished" + (" (timeout)" if timed_out else ""))
        if res:
            kv = artifacts.kernel_meta(sc["default"])["kver"] if sc["entry"] == "eac" else None
            if kv:
                need(res.get("kver") == kv, f"booted {res.get('kver')}, expected {kv}")
                need(res.get("addon") == "yes", "initrd add-on modules not found")
                need(res.get("overlay") == "yes", "overlay module didn't load from the add-on")
                need("eacsteam.boot=eac" in res.get("cmdline", ""), "EAC cmdline marker missing")
                need("iommu=pt" not in res.get("cmdline", "").split(), "iommu=pt wasn't dropped")
                need(res.get("kexec") == "1", "kexec not disabled")
                need("bpf" in res.get("lsm", ""), "BPF LSM not active")
            if sc["entry"] == "sb":
                need("eacsteam.boot=sb" in res.get("cmdline", ""), "SB cmdline marker missing")
            if sc.get("lockdown"):
                need(f"[{sc['lockdown']}]" in res.get("lockdown", ""), f"lockdown is {res.get('lockdown')}")
            need(res.get("secureboot") == ("00" if sc.get("sb_off") else "01"),
                 f"SecureBoot var is {res.get('secureboot')!r}")
            if sc.get("tpm"):
                need(res.get("tpmlog") == "yes", "no TPM event log")
    return {"name": name, "ok": ok, "why": why, "seconds": int(secs), "results": res}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--seed")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=900)
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    if a.seed:
        seed_cache(a.seed)
    valve = prepare()
    names = a.only or list(SCENARIOS)
    disks = {n: build_disk(n, SCENARIOS[n], valve) for n in names}
    results = []
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        futs = {ex.submit(boot, n, SCENARIOS[n], disks[n], a.timeout): n for n in names}
        for f in cf.as_completed(futs):
            r = f.result()
            results.append(r)
            print(f"{'PASS' if r['ok'] else 'FAIL'} {r['name']:<12} {r['seconds']:>4}s  {'; '.join(r['why'])}",
                  flush=True)
    with open(os.path.join(OUT, "results.json"), "w") as f:
        json.dump(sorted(results, key=lambda r: r["name"]), f, indent=2)
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
