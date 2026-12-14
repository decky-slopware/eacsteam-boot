"""Offline unit tests: no root, no network, no firmware. Run: python3 -m unittest discover -s tests"""

import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
_TMP = tempfile.mkdtemp(prefix="eacsteam-test-")
os.environ["EACSTEAM_STATE"] = os.path.join(_TMP, "state")
os.environ["EACSTEAM_EFIVARS"] = os.path.join(_TMP, "efivars")

from eacsteam import bootcfg, efi, initrd, install, steamos  # noqa: E402
from eacsteam.common import Error  # noqa: E402

VALVE_CFG = """
set timeout=0
set default=0
set steamos_args="loglevel=3 quiet splash"
menuentry "SteamOS" {
  linux /boot/vmlinuz-linux-neptune-611 console=tty1 rd.luks=0 rd.lvm=0 rd.md=0 rd.dm=0 rd.systemd.gpt_auto=no iommu=pt amd_iommu=off $steamos_args steamos.efi=PARTLABEL=efi-A
  initrd /boot/amd-ucode.img /boot/initramfs-linux-neptune-611.img
}
menuentry "Something else" {
  linux /x
  initrd /y
}
"""


class GrubCfg(unittest.TestCase):
    def test_parse(self):
        r = steamos.parse_grub_cfg(VALVE_CFG)
        self.assertEqual(r["kernel"], "/boot/vmlinuz-linux-neptune-611")
        self.assertEqual(r["initrds"], ["/boot/amd-ucode.img", "/boot/initramfs-linux-neptune-611.img"])
        self.assertIn("quiet", r["args"])
        self.assertIn("steamos.efi=PARTLABEL=efi-A", r["args"])
        self.assertIsNone(r["root_search"])

    def test_root_prefix_and_search(self):
        cfg = 'menuentry "SteamOS" {\n search --no-floppy --fs-uuid --set=root ABCD\n' \
              ' linux ($root)/vmlinuz a=b\n initrd ($root)/initrd.img\n}\n'
        r = steamos.parse_grub_cfg(cfg)
        self.assertEqual(r["kernel"], "/vmlinuz")
        cands = {"efi": ("/dev/x1", "1111"), "rootfs": ("/dev/x2", "abcd")}
        self.assertEqual(steamos._resolve_root(r["root_search"], cands, lambda n, p: False), "rootfs")
        self.assertEqual(steamos._resolve_root(None, cands, lambda n, p: False), "efi")

    def test_fails_closed(self):
        with self.assertRaises(Error):
            steamos.parse_grub_cfg('menuentry "SteamOS" {\n linux /vmlinuz $unknown\n initrd /i\n}\n')
        with self.assertRaises(Error):
            steamos.parse_grub_cfg('menuentry "SteamOS" {\n linux (hd0,gpt3)/vmlinuz\n initrd /i\n}\n')
        with self.assertRaises(Error):
            steamos.parse_grub_cfg('menuentry "SteamOS" {\n linux /vmlinuz\n}\n')
        with self.assertRaises(Error):
            steamos._resolve_root(["--fs-uuid", "--set=root", "nope"], {"efi": ("/d", "1")}, lambda n, p: False)


class CmdLine(unittest.TestCase):
    def test_eac_args(self):
        valve = steamos.parse_grub_cfg(VALVE_CFG)["args"] + ["lockdown=none", "lsm=yama", "BOOT_IMAGE=/x"]
        a = bootcfg.eac_args(valve, "landlock,yama,integrity", ["overlay", "nvme"], "foo=1")
        for bad in ("iommu=pt", "amd_iommu=off", "lockdown=none", "lsm=yama", "BOOT_IMAGE=/x"):
            self.assertNotIn(bad, a)
        self.assertIn("lockdown=integrity", a)
        self.assertIn("sysctl.kernel.kexec_load_disabled=1", a)
        self.assertIn("iommu.passthrough=0", a)
        self.assertIn("intel_iommu=on", a)
        self.assertIn("rd.modules-load=overlay,nvme", a)
        lsm = next(x for x in a if x.startswith("lsm="))[4:].split(",")
        self.assertEqual(lsm[0], "lockdown")
        self.assertIn("bpf", lsm)
        self.assertEqual(a[-2:], ["eacsteam.boot=eac", "foo=1"])
        self.assertIn("quiet", a)

    def test_sb_args_keep_valve(self):
        a = bootcfg.sb_args(["quiet", "iommu=pt", "BOOT_IMAGE=/x"])
        self.assertEqual(a, ["quiet", "iommu=pt", "eacsteam.boot=sb"])


class Menu(unittest.TestCase):
    def test_menu_and_quoting(self):
        e = [{"id": "eac", "title": "SteamOS EAC - it's (image A)", "kernel_fs_uuid": "H",
              "kernel": "/.eacsteam/store/kernels/k/vmlinuz", "args": ["a=b c"],
              "initrds": [("E", "/boot/initramfs.img"), ("H", "/.eacsteam/addon.cpio")]}]
        m = bootcfg.menu(e, "eac", 3, "/.eacsteam", "H")
        self.assertIn("menuentry 'SteamOS EAC - it'\\''s (image A)' --id eac {", m)
        self.assertIn("search --no-floppy --fs-uuid --set=es_k H", m)
        self.assertIn("search --no-floppy --fs-uuid --set=es_i1 E", m)
        # double quotes: grub doesn't expand variables inside single quotes
        self.assertIn('initrd "($es_i1)/boot/initramfs.img" "($es_k)/.eacsteam/addon.cpio"', m)
        self.assertIn('linux "($es_k)/.eacsteam/store/kernels/k/vmlinuz"', m)
        self.assertEqual(bootcfg.dev_path("v", '/a"$b'), '"($v)/a\\"\\$b"')
        self.assertIn("'a=b c'", m)
        self.assertNotIn("insmod", m)  # grub can't load modules from disk under Secure Boot
        self.assertIn("--id firmware", m)

    def test_stub(self):
        s = bootcfg.esp_stub("BD0D-8B3F", "/EFI/eacsteam")
        self.assertIn("search --no-floppy --fs-uuid --set=eacesp BD0D-8B3F", s)
        self.assertIn('configfile "($eacesp)/EFI/eacsteam/menu.cfg"', s)
        self.assertIn("exit", s)
        self.assertNotIn("insmod", s)

    def test_grubenv(self):
        b = bootcfg.grubenv({"next_entry": "sb"})
        self.assertEqual(len(b), 1024)
        self.assertEqual(bootcfg.parse_grubenv(b), {"next_entry": "sb"})


class Efi(unittest.TestCase):
    def test_signature_list_roundtrip(self):
        cert = b"\x30\x82" + os.urandom(300)
        sl = efi.make_signature_list(cert)
        self.assertEqual(efi.certs_in(sl + efi.make_signature_list(cert[::-1])), [cert, cert[::-1]])
        owners = {str(o) for _, o, _ in efi.signature_lists(sl)}
        self.assertEqual(owners, {str(efi.SHIM_GUID).lower()} if isinstance(efi.SHIM_GUID, str) else owners)

    def test_boot_entries_from_fake_efivars(self):
        d = os.path.join(_TMP, "efivars")
        os.makedirs(d, exist_ok=True)
        efi.EFIVARS = d  # another test module may have imported efi first
        g = efi.EFI_GLOBAL

        def var(name, data):
            with open(os.path.join(d, f"{name}-{g}"), "wb") as f:
                f.write(struct.pack("<I", 7) + data)

        def opt(label, path):
            p = path.encode("utf-16le") + b"\0\0"
            fp = struct.pack("<BBH", 4, 4, 4 + len(p)) + p
            dp = fp + b"\x7f\xff\x04\x00"
            return struct.pack("<IH", 1, len(dp)) + label.encode("utf-16le") + b"\0\0" + dp

        var("Boot0000", opt("SteamOS", "\\EFI\\steamos\\steamcl.efi"))
        var("Boot0003", opt("SteamOS EAC", "\\EFI\\eacsteam\\shimx64.efi"))
        var("BootOrder", struct.pack("<2H", 0, 3))
        self.assertEqual(efi.boot_order(), [0, 3])
        found = efi.find_entries(loader_path="\\efi\\EACSTEAM\\shimx64.efi")
        self.assertEqual([e["num"] for e in found], [3])
        self.assertEqual(found[0]["label"], "SteamOS EAC")


class Initrd(unittest.TestCase):
    def test_resolve_and_cpio(self):
        root = tempfile.mkdtemp(dir=_TMP)
        kver = "9.9.9-test"
        md = os.path.join(root, "usr", "lib", "modules", kver)
        os.makedirs(os.path.join(md, "kernel", "fs"))
        for n in ("overlay", "a-dep", "b"):
            with open(os.path.join(md, "kernel", "fs", f"{n}.ko"), "wb") as f:
                f.write(b"\x7fELF" + n.encode())
        with open(os.path.join(md, "modules.dep"), "w") as f:
            f.write("kernel/fs/overlay.ko: kernel/fs/a-dep.ko\nkernel/fs/a-dep.ko:\nkernel/fs/b.ko:\n")
        with open(os.path.join(md, "modules.builtin"), "w") as f:
            f.write("kernel/fs/ext4/ext4.ko\n")
        paths, built, missing = initrd.resolve(root, kver, ["overlay", "ext4", "nope"])
        self.assertEqual(sorted(paths), ["kernel/fs/a-dep.ko", "kernel/fs/overlay.ko"])
        self.assertEqual(built, ["ext4"])
        self.assertEqual(missing, ["nope"])

        tree = tempfile.mkdtemp(dir=_TMP)
        os.makedirs(os.path.join(tree, "usr/lib"))
        with open(os.path.join(tree, "usr/lib/x"), "w") as f:
            f.write("hi")
        with open(os.path.join(tree, "init"), "w") as f:
            f.write("#!/bin/sh")
        os.chmod(os.path.join(tree, "init"), 0o755)
        os.symlink("usr/lib", os.path.join(tree, "lib"))
        a1 = initrd.newc_archive(tree)
        a2 = initrd.newc_archive(tree)
        self.assertEqual(a1, a2, "cpio must be deterministic")
        if subprocess.run(["which", "bsdtar"], capture_output=True).returncode == 0:
            p = subprocess.run(["bsdtar", "-tf", "-"], input=a1, capture_output=True)
            self.assertIn("usr/lib/x", p.stdout.decode())
            p = subprocess.run(["bsdtar", "-tvf", "-"], input=a1, capture_output=True).stdout.decode()
            self.assertRegex(p, r"-rwxr-xr-x .* init")
            self.assertRegex(p, r"lrwxrwxrwx .* lib -> usr/lib")


class Etc(unittest.TestCase):
    def test_keep_list_covers_every_etc_file(self):
        want = install.desired_etc("/esp")
        keep = want[install.KEEP_LIST][1].splitlines()
        for path in want:
            self.assertIn(path, keep)
        unit = want[os.path.join(install.ETC_UNITS, "eacsteam-sync.path")][1]
        self.assertIn("PathChanged=/esp/", unit)
        self.assertNotIn("@", unit.replace("@STATE@", ""))
        for path, (kind, val) in want.items():
            if kind == "file":
                self.assertNotRegex(val, r"@(STATE|BIN|ESP)@", path)

    def test_unit_files_parse(self):
        for f in sorted(os.listdir(os.path.join(os.path.dirname(HERE), "units"))):
            text = install.render_unit(f, "/esp")
            self.assertIn("[Unit]", text, f)


if __name__ == "__main__":
    unittest.main()


class Eac(unittest.TestCase):
    def test_status_reads_sysext_install(self):
        from unittest import mock
        from eacsteam import eac
        img = os.path.join(_TMP, "extensions", "easyanticheat_eos.raw")
        auth = os.path.join(_TMP, "authorizedusers")
        os.makedirs(os.path.dirname(img), exist_ok=True)
        os.makedirs(auth, exist_ok=True)
        fake_run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "active\n", "")  # noqa: E731
        with mock.patch.object(eac, "SYSEXT_IMAGE", img), mock.patch.object(eac, "SERVICE_BIN", img + ".bin"), \
                mock.patch.object(eac, "AUTH_DIR", auth), mock.patch.object(eac, "run", fake_run), \
                mock.patch.object(eac.epic, "status", lambda: {"installed": False}), \
                mock.patch.object(eac.epic, "desktop_user", lambda: mock.Mock(pw_uid=4242)):
            self.assertFalse(eac.status()["standalone"])
            open(img, "w").close()
            st = eac.status()
            self.assertTrue(st["standalone"])
            self.assertFalse(st["user_authorized"])
            self.assertFalse(st["ready"])
            open(os.path.join(auth, "4242"), "w").close()
            self.assertTrue(eac.status()["ready"])


class RealSteamOSGrub(unittest.TestCase):
    """Valve's grub.cfg as shipped on SteamOS 3.10 (ROG Ally X), partition
    UUIDs replaced. Uses Valve's `steamenv_boot linux` and `search --part-uuid`."""

    ROOTFS = "11111111-2222-4333-8444-555555555555"
    # /proc/cmdline that Valve's grub produced on the device (minus BOOT_IMAGE, steamos.efi)
    CMDLINE = ("console=tty1 rd.luks=0 rd.lvm=0 rd.md=0 rd.dm=0 rd.systemd.gpt_auto=no log_buf_len=4M "
               "amd_iommu=off amdgpu.lockup_timeout=5000,10000,10000,5000 ttm.pages_min=2097152 "
               "amdgpu.sched_hw_submission=4 amdgpu.dcdebugmask=0x60000 audit=0 fsck.mode=auto "
               "fsck.repair=preen loglevel=3 splash quiet plymouth.ignore-serial-consoles fbcon=vc:4-6")

    def setUp(self):
        with open(os.path.join(HERE, "fixtures", "steamos-3.10-grub.cfg")) as f:
            self.info = steamos.parse_grub_cfg(f.read())

    def test_entry(self):
        i = self.info
        self.assertEqual(i["title"], "SteamOS")
        self.assertTrue(i["steamenv"])
        self.assertEqual(i["kernel"], "/boot/vmlinuz-linux-neptune-73")
        self.assertEqual(i["initrds"], ["/boot/amd-ucode.img", "/boot/initramfs-linux-neptune-73.img"])

    def test_args_match_real_cmdline(self):
        self.assertEqual(" ".join(self.info["args"]), self.CMDLINE)

    def test_part_uuid_root(self):
        from unittest import mock
        cands = {"efi": ("/dev/efi", "AAAA-BBBB"), "rootfs": ("/dev/root", "fs-uuid")}
        pu = {"/dev/efi": "99999999-0000-4000-8000-000000000000", "/dev/root": self.ROOTFS}
        with mock.patch.object(steamos, "partuuid", lambda d: pu[d]):
            self.assertEqual(steamos._resolve_root(self.info["root_search"], cands, None), "rootfs")
            with self.assertRaises(steamos.Error):
                steamos._resolve_root(["--part-uuid", "--set=root", "deadbeef"], cands, None)

    def test_eac_args_keep_steamos_efi(self):
        args = self.info["args"] + ["steamos.efi=PARTUUID=99999999-0000-4000-8000-000000000000"]
        out = bootcfg.eac_args(args, "lockdown,capability,landlock,yama,bpf", ["asus_wmi"])
        self.assertIn("steamos.efi=PARTUUID=99999999-0000-4000-8000-000000000000", out)
        self.assertIn("lockdown=integrity", out)
        self.assertNotIn("amd_iommu=off", out)
        self.assertIn("initcall_blacklist=simpledrm_platform_driver_init", out)  # amdgpu must be card0
        self.assertIn("systemd.mask=kdumpst-init.service", out)
        dup = bootcfg.eac_args(args, "lockdown,bpf", [], "initcall_blacklist=simpledrm_platform_driver_init x=1")
        self.assertEqual(dup.count("initcall_blacklist=simpledrm_platform_driver_init"), 1)
        self.assertEqual(dup[-1], "x=1")
        self.assertIn("eacsteam.boot=sb", bootcfg.sb_args(args))
        self.assertIn("steamos.efi=PARTUUID=99999999-0000-4000-8000-000000000000", bootcfg.sb_args(args))

    def test_noisy_verbosity(self):
        args = steamos._steamenv_args(["a", "quiet", "b"], {
            "steamenv_quiet": "quiet splash", "steamenv_noisy": "loglevel=5", "steamenv_verbosity": "noisy"})
        self.assertEqual(args, ["a", "b", "loglevel=5"])

    def test_submenu_entries_not_picked_over_top_level(self):
        cfg = ("submenu 'Advanced' {\n menuentry 'SteamOS, old' {\n  linux /old\n  initrd /oldi\n }\n}\n"
               "menuentry 'SteamOS' {\n linux /new a\n initrd /newi\n}\n")
        self.assertEqual(steamos.parse_grub_cfg(cfg)["kernel"], "/new")


class SetupDryRun(unittest.TestCase):
    """`eacsteam setup` without --apply on a fresh machine: nothing downloaded,
    nothing installed. Must print the plan, write nothing, and not crash."""

    def test_fresh_dry_run(self):
        from unittest import mock
        from eacsteam import cli, sync, common
        from eacsteam.common import STATE
        with open(os.path.join(HERE, "fixtures", "steamos-3.10-grub.cfg")) as f:
            info = steamos.parse_grub_cfg(f.read())
        info["args"].append("steamos.efi=PARTUUID=99999999-0000-4000-8000-000000000000")
        info.update({"slot": "B", "files_on": "rootfs", "files_uuid": "u", "kernel_sha256": None})
        esp = tempfile.mkdtemp()
        before = set()
        for d, _, fs in os.walk(STATE):
            before |= {os.path.join(d, f) for f in fs}
        acts = common.Actions(False)
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"EACSTEAM_ESP": esp}), \
                mock.patch.object(install, "esp_stub_text", lambda e: bootcfg.esp_stub("ESP-UUID", "/EFI/eacsteam")), \
                mock.patch.object(steamos, "selected_slot", lambda: "B"), \
                mock.patch.object(steamos, "slot_boot_info", lambda slot, **kw: dict(info)), \
                mock.patch.object(install, "our_entries", lambda: []), \
                mock.patch.object(install.artifacts, "installed_kernels", lambda: []), \
                mock.patch.object(install.artifacts, "chain_dir", lambda: os.path.join(esp + "-nochain")), \
                mock.patch.object(install.artifacts, "tools_dir", lambda: os.path.join(esp + "-notools")), \
                mock.patch.object(install, "esp_disk_part", lambda e: ("/dev/nvme0n1", "1")), \
                mock.patch.object(install, "install_etc", lambda a, e: None), \
                mock.patch("sys.stdout", buf), mock.patch("sys.stderr", buf):
            cli.do_install(acts, False)
        text = buf.getvalue()
        self.assertIn("[dry run] download shim-x64", text)
        self.assertIn("[dry run] download kernel", text)
        self.assertIn("EAC entry adds:    ", text)
        self.assertIn("lockdown=integrity", text)
        self.assertIn("EAC entry drops:   amd_iommu=off", text)
        self.assertIn("[dry run] write shimx64.efi", text)
        self.assertIn("/EFI/eacsteam/menu.cfg", text)
        self.assertIn("kernels/ (asks first)", text)
        self.assertIn("$ efibootmgr --create-only --disk /dev/nvme0n1 --part 1", text)
        self.assertEqual(os.listdir(esp), [], "dry run wrote to the ESP")
        after = set()
        for d, _, fs in os.walk(STATE):
            after |= {os.path.join(d, f) for f in fs}
        self.assertEqual(after - before, set(), "dry run wrote to STATE")


class EspKernels(unittest.TestCase):
    """sync never copies kernels to the ESP: a stale active kernel stops it
    (old menu kept), stale others are left out of the menu."""

    def plan(self, stale):
        from unittest import mock
        from eacsteam import sync
        ks = [{"id": "a", "title": "A", "kver": "1"}, {"id": "b", "title": "B", "kver": "2"}]
        info = {"slot": "A", "args": ["quiet"], "initrds": ["/boot/i.img"], "files_uuid": "R"}
        cfg = {"LSM": "lockdown,bpf", "EARLY_MODULES": "", "DEFAULT_ENTRY": "eac", "SB_ENTRY": "no"}
        with mock.patch.object(sync.artifacts, "installed_kernels", lambda: ks), \
                mock.patch.object(sync, "ensure_addon", lambda k, c: {"modules": []}), \
                mock.patch.object(sync, "esp_kernel_stale", lambda kid: ["x"] if kid in stale else []):
            return sync.plan_entries(cfg, {"active_kernel": "a"}, info, "ESP-UUID", "/EFI/eacsteam")

    def test_fresh(self):
        e = self.plan(set())
        self.assertEqual([x["id"] for x in e], ["eac", "eac-b"])
        self.assertEqual(e[0]["kernel"], "/EFI/eacsteam/kernels/a/vmlinuz")
        self.assertEqual(e[0]["kernel_fs_uuid"], "ESP-UUID")
        self.assertIn(("ESP-UUID", "/EFI/eacsteam/kernels/a/initrd-addon.cpio"), e[0]["initrds"])
        self.assertIn(("R", "/boot/i.img"), e[0]["initrds"])

    def test_stale_other_dropped(self):
        self.assertEqual([x["id"] for x in self.plan({"b"})], ["eac"])

    def test_stale_active_refuses(self):
        from eacsteam.common import Error
        with self.assertRaises(Error):
            self.plan({"a"})

    def test_room(self):
        from unittest import mock
        from eacsteam import common
        Usage = type("U", (), {})
        u = Usage(); u.free = 40 << 20
        with mock.patch.object(common.shutil, "disk_usage", lambda p: u):
            common.esp_room_for(7 << 20, "/x")
            with self.assertRaises(common.Error):
                common.esp_room_for(9 << 20, "/x")
            common.esp_room_for(9 << 20, "/x", replacing=2 << 20)


class KeyMode(unittest.TestCase):
    """SB_KEYS: factory keys when they trust shim and the kernel is MOK-signed."""
    def sb(self, db, owner=False, setup=False):
        return {"db": db, "owner_db_enrolled": owner, "setup_mode": setup}

    def test_modes(self):
        from eacsteam import secureboot as s
        ms = ["ASUSTeK Notebook SW Key Certificate", "Microsoft Corporation UEFI CA 2011"]
        self.assertEqual(s.key_mode({"SB_KEYS": "auto"}, "mok", self.sb(ms)), "factory")
        self.assertEqual(s.key_mode({"SB_KEYS": "auto"}, "db", self.sb(ms)), "owner")
        self.assertEqual(s.key_mode({"SB_KEYS": "auto"}, "mok", self.sb(ms, owner=True)), "owner")
        self.assertEqual(s.key_mode({"SB_KEYS": "auto"}, "mok", self.sb([], setup=True)), "owner")
        self.assertEqual(s.key_mode({"SB_KEYS": "auto"}, "mok", self.sb(["ASUSTeK x"])), "owner")
        self.assertEqual(s.key_mode({"SB_KEYS": "owner"}, "mok", self.sb(ms)), "owner")
        with self.assertRaises(s.Error):
            s.key_mode({"SB_KEYS": "factory"}, "db", self.sb(ms))
        with self.assertRaises(s.Error):
            s.key_mode({"SB_KEYS": "factory"}, "mok", self.sb(["ASUSTeK x"]))


class MokVisibility(unittest.TestCase):
    """Without shim in the boot chain there's no MokListRT: enrollment is unknown, not False."""
    def test_unknown_without_shim(self):
        from unittest import mock
        from eacsteam import mok
        with mock.patch.object(mok, "enrolled_certs", return_value=[]), \
                mock.patch.object(mok, "list_visible", return_value=False):
            self.assertIsNone(mok.is_enrolled(b"cert"))
        with mock.patch.object(mok, "enrolled_certs", return_value=[]), \
                mock.patch.object(mok, "list_visible", return_value=True):
            self.assertIs(mok.is_enrolled(b"cert"), False)
        with mock.patch.object(mok, "enrolled_certs", return_value=[b"cert"]):
            self.assertIs(mok.is_enrolled(b"cert"), True)


def _fake_cert(cn):
    name = cn.encode()
    return b"\x30\x82FAKE" + b"\x06\x03\x55\x04\x03\x0c" + bytes([len(name)]) + name + b"\x00" * 8


def _write_var(name, guid, data, attrs=0x27):
    os.makedirs(efi.EFIVARS, exist_ok=True)
    with open(f"{efi.EFIVARS}/{name}-{guid}", "wb") as f:
        f.write(struct.pack("<I", attrs) + data)


def _esl(*certs):
    return b"".join(efi.make_signature_list(c, owner="77fa9abd-0359-4d32-bd60-28f4e78f784b") for c in certs)


class SecureBootKeep(unittest.TestCase):
    """Owner-key enrollment keeps the vendor's certs and the revocation list."""

    def setUp(self):
        import shutil
        from unittest import mock
        from eacsteam import secureboot
        self.sb = secureboot
        shutil.rmtree(efi.EFIVARS, ignore_errors=True)
        shutil.rmtree(secureboot.backup_root(), ignore_errors=True)
        shutil.rmtree(secureboot.sbctl_dir(), ignore_errors=True)
        self.asus_db = _fake_cert("ASUSTeK Notebook SW Key Certificate")
        self.asus_kek = _fake_cert("ASUSTeK Notebook KEK Certificate")
        self.ms = _fake_cert("Microsoft Corporation UEFI CA 2011")
        self.ms_kek = _fake_cert("Microsoft Corporation KEK CA 2011")
        g, db = efi.EFI_GLOBAL, efi.EFI_IMAGE_SECURITY_DB
        _write_var("dbDefault", g, _esl(self.asus_db, self.ms))
        _write_var("KEKDefault", g, _esl(self.asus_kek, self.ms_kek))
        _write_var("PKDefault", g, _esl(_fake_cert("ASUSTeK Notebook PK Certificate")))
        _write_var("dbxDefault", g, _esl(_fake_cert("revoked1"), _fake_cert("revoked2")))
        _write_var("db", db, _esl(self.asus_db, self.ms, self.asus_db))
        _write_var("KEK", g, _esl(self.asus_kek, self.ms_kek))
        _write_var("PK", g, _esl(_fake_cert("ASUSTeK Notebook PK Certificate")))
        _write_var("dbx", db, _esl(_fake_cert("revoked1"), _fake_cert("revoked2"), _fake_cert("revoked3")))
        _write_var("SetupMode", g, b"\x00")
        _write_var("SecureBoot", g, b"\x01")
        self.patch = mock.patch.object(secureboot, "owner_db_cert", return_value=None)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_backup_dedupes(self):
        a = self.sb.backup_vars()
        self.assertEqual(self.sb.backup_vars(), a)
        self.assertEqual(len(self.sb.backups()), 1)
        self.assertEqual(self.sb.pre_clear_backup(), a)

    def test_vendor_certs_skip_microsoft_and_duplicates(self):
        self.sb.backup_vars()
        v = self.sb.vendor_certs()
        self.assertEqual(v["db"], [self.asus_db])
        self.assertEqual(v["KEK"], [self.asus_kek])
        from eacsteam.common import Actions
        self.sb.stage_vendor_certs(Actions(True), v)
        self.assertEqual(len(os.listdir(self.sb.custom_dir("db"))), 1)
        self.assertTrue(self.sb.has_custom_certs())
        self.sb.stage_vendor_certs(Actions(True), {"db": [], "KEK": []})
        self.assertFalse(self.sb.has_custom_certs())

    def test_dbx_restore_after_clear(self):
        self.sb.backup_vars()
        for n, g in (("db", efi.EFI_IMAGE_SECURITY_DB), ("KEK", efi.EFI_GLOBAL), ("PK", efi.EFI_GLOBAL),
                     ("dbx", efi.EFI_IMAGE_SECURITY_DB)):
            os.unlink(f"{efi.EFIVARS}/{n}-{g}")
        _write_var("SetupMode", efi.EFI_GLOBAL, b"\x01")
        label, src = self.sb.dbx_source()
        self.assertIn("backup", label)
        self.assertEqual(len(efi.signature_lists(src)), 3)
        from eacsteam.common import Actions
        self.sb.restore_dbx(Actions(True))
        with open(f"{efi.EFIVARS}/dbx-{efi.EFI_IMAGE_SECURITY_DB}", "rb") as f:
            raw = f.read()
        self.assertEqual(struct.unpack_from("<I", raw)[0], 0x27)
        self.assertEqual(struct.unpack_from("<I", raw, 4 + 16)[0], 24)  # WIN_CERTIFICATE.dwLength
        self.assertEqual(raw[4 + 16 + 24:], src)

    def test_auth_payload_layout(self):
        import datetime
        p = self.sb.setup_mode_auth_payload(b"ESL", datetime.datetime(2026, 12, 13, 1, 2, 3))
        self.assertEqual(len(p), 16 + 24 + 3)
        self.assertEqual(struct.unpack_from("<H", p)[0], 2026)
        self.assertEqual(struct.unpack_from("<HH", p, 16 + 4), (0x0200, 0x0EF1))


class SteamDeckGuard(unittest.TestCase):
    def test_detect(self):
        from unittest import mock
        from eacsteam import common
        dmi = {"/sys/class/dmi/id/sys_vendor": "Valve\n", "/sys/class/dmi/id/product_name": "Galileo\n"}
        with mock.patch.object(common, "read_text", side_effect=lambda p, d=None: dmi.get(p, d)):
            self.assertEqual(common.steam_deck(), "Steam Deck OLED")
        dmi["/sys/class/dmi/id/sys_vendor"] = "ASUSTeK COMPUTER INC.\n"
        with mock.patch.object(common, "read_text", side_effect=lambda p, d=None: dmi.get(p, d)):
            self.assertIsNone(common.steam_deck())


class FirmwareDefault(unittest.TestCase):
    """Boot order on the Ally X: 0000 SteamOS, 0005 UEFI fallback, 0001 eacsteam, 0002 Windows."""

    def order_after(self, target, order):
        from unittest import mock
        calls = []
        entries = [{"num": 0, "path": "\\EFI\\steamos\\steamcl.efi"}, {"num": 1, "path": "\\EFI\\eacsteam\\shimx64.efi"},
                   {"num": 2, "path": ""}, {"num": 5, "path": "\\EFI\\BOOT\\BOOTX64.EFI"}]

        class Acts:
            apply = True

            def cmd(self, c, d=None):
                calls.append(c)
        with mock.patch.object(install.efi, "boot_order", return_value=order), \
                mock.patch.object(install.efi, "boot_entries", return_value=entries), \
                mock.patch.object(install, "our_entries", return_value=[entries[1]]):
            install.set_firmware_default(Acts(), target)
            current = install.firmware_default()
        return (calls[0][-1] if calls else None), current

    def test_make_eac_default_and_back(self):
        self.assertEqual(self.order_after("eacsteam", [0, 5, 1, 2])[0], "0001,0000,0005,0002")
        self.assertEqual(self.order_after("stock", [1, 0, 5, 2])[0], "0000,0005,0002,0001")
        new, cur = self.order_after("stock", [0, 5, 2, 1])
        self.assertIsNone(new, "already right: nothing written")
        self.assertEqual(cur, "stock")


class SbEntryWanted(unittest.TestCase):
    def test_waits_for_keys_and_enrollment(self):
        from unittest import mock
        from eacsteam import sync
        cfg = {"SB_ENTRY": "yes"}
        with mock.patch.object(sync, "sb_keys_ready", return_value=False):
            self.assertFalse(sync.sb_entry_wanted(cfg), "no keys yet: no entry, no error")
        with mock.patch.object(sync, "sb_keys_ready", return_value=True), \
                mock.patch.object(sync, "owner_db_enrolled", return_value=False):
            self.assertFalse(sync.sb_entry_wanted(cfg))
        with mock.patch.object(sync, "sb_keys_ready", return_value=True), \
                mock.patch.object(sync, "owner_db_enrolled", return_value=True):
            self.assertTrue(sync.sb_entry_wanted(cfg))
            self.assertFalse(sync.sb_entry_wanted({"SB_ENTRY": "no"}))


class PlayPreflight(unittest.TestCase):
    def run_with(self, booted="eac", launcher=True, eac_inst=True, auth=True, fortnite="/x", failing=()):
        from unittest import mock
        from eacsteam import play
        with mock.patch.object(play.mounts, "booted_entry", return_value=booted), \
                mock.patch.object(play.epic, "status", return_value={"installed": launcher}), \
                mock.patch.object(play.eac, "installed", return_value=eac_inst), \
                mock.patch.object(play.os, "access", return_value=True), \
                mock.patch.object(play.eac, "user_authorized", return_value=auth), \
                mock.patch.object(play.epic, "fortnite_dir", return_value=fortnite), \
                mock.patch.object(play, "_last_checks", return_value=list(failing)):
            p = play.preflight()
        return p and p["code"]

    def test_codes(self):
        self.assertIsNone(self.run_with())
        self.assertEqual(self.run_with(booted="sb"), "not-eac")
        self.assertEqual(self.run_with(launcher=False), "no-launcher")
        self.assertEqual(self.run_with(eac_inst=False), "no-anticheat")
        self.assertEqual(self.run_with(auth=False), "no-anticheat")
        self.assertEqual(self.run_with(fortnite=None), "no-fortnite")
        self.assertEqual(self.run_with(failing=["TPM 2.0"]), "checks-failed")


class UpdateOrder(unittest.TestCase):
    def test_only_newer(self):
        from eacsteam import selfupdate as u
        self.assertFalse(u.is_newer("0.2.1", "0.3.1"), "older release is no update")
        self.assertFalse(u.is_newer("0.3.1", "0.3.1"))
        self.assertTrue(u.is_newer("0.3.2", "0.3.1"))
        self.assertTrue(u.is_newer("0.10.0", "0.9.9"), "numeric, not string order")
        self.assertTrue(u.is_newer("v1.0.0", "0.3.1"))
        self.assertTrue(u.is_newer("master-abc1234567", "0.3.1"))


class EglWatch(unittest.TestCase):
    # lines from the launcher's logs on the Ally X (2026-12-14)
    HIDDEN_RUN = """
INFO eglv2_lib: src/lib.rs:4561: silent or launch link: keeping launcher in the tray until the link needs the window mode=Tray category=App.Startup.StartHiddenLinkActivation reason=link_activation
INFO eglv2_lib: src/lib.rs:4645: main-window:ready received; start-minimized, staying hidden category=App.Window.ReadyStayedHidden duration_ms=1101
DEBUG eglv2_lib: src/lib.rs:4628: main-window:ready received again; the window was already handled category=App.Window.ReadyIgnored
"""
    SIGN_IN_RUN = """
INFO eglv2_lib: src/lib.rs:4561: silent or launch link: keeping launcher in the tray until the link needs the window mode=Tray category=App.Startup.StartHiddenLinkActivation reason=link_activation
INFO eglv2_lib::deep_link::dispatch: src/deep_link/dispatch.rs:920: Deep link needs the window; ending the hidden start timing=AtBootReveal category=DeepLink.HiddenStartRevealed reason=sign_in
DEBUG eglv2_lib::webview::foreground: src/webview/foreground.rs:208: foreground: presented main was_iconified=false mapped=true server_time=false tray_token=false category=App.Foreground.Presented
INFO eglv2_lib: src/lib.rs:4674: main-window:ready received; revealing main window category=App.Window.ReadyRevealed duration_ms=2167
"""

    def test_state_from_log(self):
        from eacsteam import eglwatch as w
        self.assertIs(w.launcher_hidden(self.HIDDEN_RUN), True)
        self.assertIs(w.launcher_hidden(self.SIGN_IN_RUN), False)
        self.assertIsNone(w.launcher_hidden("Session Start Date: now"))

    def test_hide_rule(self):
        from eacsteam import eglwatch as w
        self.assertTrue(w.should_hide(False, True), "launcher thinks it's minimized")
        self.assertTrue(w.should_hide(True, False), "Fortnite is up, even if the launcher showed itself")
        self.assertFalse(w.should_hide(False, False), "launcher revealed itself (sign-in, error): keep it visible")
        self.assertFalse(w.should_hide(False, None), "nothing known yet: leave it alone")

    def test_wrapper_starts_watch_only_in_game_mode(self):
        from eacsteam import epic
        text = epic.wrapper_script({"tmp": "/t", "appimage": "/a"})
        self.assertIn('[ "$XDG_CURRENT_DESKTOP" = gamescope ]', text)
        self.assertIn("egl-watch", text)


class LauncherPids(unittest.TestCase):
    def test_finds_launcher_by_process_name(self):
        from eacsteam import eglwatch as w
        proc = os.path.join(_TMP, "fakeproc")
        uid = os.getuid()
        for pid, comm in (("101", "EpicGamesLaunch"), ("102", "bash"), ("103", "EpicGamesLaunch")):
            os.makedirs(os.path.join(proc, pid), exist_ok=True)
            with open(os.path.join(proc, pid, "comm"), "w") as f:
                f.write(comm + "\n")
        os.makedirs(os.path.join(proc, "self"), exist_ok=True)
        self.assertEqual(sorted(w.launcher_pids(proc, uid)), ["101", "103"])
        self.assertEqual(w.launcher_pids(proc, uid + 1), [], "other users' launchers don't count")
