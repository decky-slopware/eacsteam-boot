"""Root-only: real overlay mounts for the EAC boot (skipped without root or overlayfs).

A read-only bind mount stands in for SteamOS's read-only rootfs directories.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
_TMP = tempfile.mkdtemp(prefix="eacsteam-mnt-")
os.environ.setdefault("EACSTEAM_STATE", os.path.join(_TMP, "state"))

from eacsteam import artifacts, mounts  # noqa: E402
from eacsteam.common import STATE  # noqa: E402


def can_mount():
    if os.geteuid() != 0:
        return False
    d = tempfile.mkdtemp(dir=_TMP)
    for x in ("l", "u", "w", "m"):
        os.mkdir(os.path.join(d, x))
    r = subprocess.run(["mount", "-t", "overlay", "t", "-o",
                        f"lowerdir={d}/l,upperdir={d}/u,workdir={d}/w", f"{d}/m"], capture_output=True)
    if r.returncode == 0:
        subprocess.run(["umount", f"{d}/m"])
    return r.returncode == 0


@unittest.skipUnless(can_mount(), "needs root and overlayfs")
class Overlays(unittest.TestCase):
    def setUp(self):
        self.mounted = []

    def tearDown(self):
        for m in reversed(self.mounted):
            subprocess.run(["umount", "-l", m], capture_output=True)

    def ro_dir(self, files):
        d = tempfile.mkdtemp(dir=_TMP)
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
            with open(os.path.join(d, rel), "w") as f:
                f.write(data)
        subprocess.run(["mount", "--bind", d, d], check=True)
        subprocess.run(["mount", "-o", "remount,bind,ro", d], check=True)
        self.mounted.append(d)
        return d

    def test_writable_overlay_only_adds(self):
        target = self.ro_dir({"steamos.service": "valve"})
        with self.assertRaises(OSError):
            open(os.path.join(target, "x"), "w")
        upper, _, quarantine = mounts.overlay_dirs(target)
        os.makedirs(upper, exist_ok=True)
        with open(os.path.join(upper, "steamos.service"), "w") as f:   # would shadow SteamOS's file
            f.write("stale copy")
        with open(os.path.join(upper, "easyanticheat.service"), "w") as f:  # EAC's own unit: kept
            f.write("eac")
        self.assertTrue(mounts.mount_writable(target))
        self.mounted.append(target)
        with open(os.path.join(target, "steamos.service")) as f:
            self.assertEqual(f.read(), "valve", "SteamOS's file must stay visible")
        with open(os.path.join(target, "easyanticheat.service")) as f:
            self.assertEqual(f.read(), "eac")
        with open(os.path.join(target, "new-file"), "w") as f:            # now writable
            f.write("ok")
        self.assertTrue(os.path.exists(os.path.join(upper, "new-file")), "writes land in STATE")
        moved = [os.path.join(r, f) for r, _, fs in os.walk(quarantine) for f in fs]
        self.assertEqual(len(moved), 1)
        self.assertTrue(moved[0].endswith("steamos.service"))
        self.assertTrue(mounts.mount_writable(target), "second call is a no-op")

    def test_modules_overlay(self):
        target = self.ro_dir({"6.11.11-valve/modules.dep": ""})
        kver = "9.9.9-eac"
        kid = "testkernel"
        kd = artifacts.kernel_dir(kid)
        md = os.path.join(kd, "root", "usr", "lib", "modules", kver)
        os.makedirs(md, exist_ok=True)
        open(os.path.join(md, "modules.dep"), "w").close()
        with open(os.path.join(kd, "kernel.json"), "w") as f:
            json.dump({"id": kid, "kver": kver, "trust": "mok"}, f)
        self.assertTrue(mounts.mount_modules(kver, target))
        self.mounted.append(target)
        self.assertTrue(os.path.isdir(os.path.join(target, kver)), "vendor modules visible")
        self.assertTrue(os.path.isdir(os.path.join(target, "6.11.11-valve")), "Valve's modules still visible")
        with self.assertRaises(OSError):
            open(os.path.join(target, kver, "x"), "w")


if __name__ == "__main__":
    unittest.main()
