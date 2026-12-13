# Recon: what eacsteam assumes about SteamOS, and how to confirm it

`scripts/recon.sh` is read-only. Run it on the Ally X and keep the output:

```bash
sudo ./scripts/recon.sh > recon.txt 2>&1
```

Each row says what eacsteam assumes, where the assumption came from, and which recon
section confirms it. **Status** is "known" (checked on real files), "likely" (from docs or
Valve's public images, not checked on this device) or "unknown".

| Assumption | Status | Source | Confirm in recon section | If wrong |
|---|---|---|---|---|
| Partitions esp, efi-A/B, rootfs-A/B, var-A/B, home with those partlabels | **known** | recon 3.10.1 | disks and mounts | `steamos.partition()` falls back to by-partsets; adjust |
| Valve's grub.cfg lives on efi-X at `EFI/steamos/grub.cfg` | **known** — but it *does* `search --part-uuid` for rootfs-X and boots with `steamenv_boot linux …` (kernel + initramfs on rootfs-X:/boot) | recon 3.10.1 | ESP and efi-A/B contents | handled since this recon; fixture `tests/fixtures/steamos-3.10-grub.cfg` |
| Valve's grub has no shim_lock and loads modules from disk | likely | SteamOS grub build | Valve grub strings | irrelevant: we never boot through it under SB |
| `/etc` is an overlay, and only paths on a keep list survive updates (3.6+) | likely | SteamOS 3.6 changelog, atomupd | SteamOS images (keep lists) | units would vanish after an update; `boot-done` repairs from /home anyway |
| Keep list accepts globs | **known**: `*` and `**` (Valve's defaults use `/etc/systemd/system/*.wants/**`) | recon 3.10.1 | keep lists | — |
| /home is ext4 and grub-readable (not LUKS/dm) | likely | default install | disks and mounts | `sync.home_location()` refuses; kernels would have to live on the ESP |
| ESP has room | **known**: 256 MiB, 2.9 MiB used; mounted at /esp by systemd automount | recon 3.10.1 | df | — |
| Initramfs is mkinitcpio with the systemd hook (`rd.modules-load=` works) | **known** hook list: `base systemd autodetect microcode modconf kms keyboard sd-vconsole block filesystems fsck` (mkinitcpio 42.2, uncompressed); `rd.modules-load=` is systemd-modules-load's, so it works | recon 3.10.1 | initramfs | — |
| /usr is a systemd-sysext overlay (read-only; inputplumber extension on the test device) | **known** | recon | writable paths | the EAC-boot service runs after `systemd-sysext.service` and is `PartOf` it |
| /usr/local/bin is a bind to /home/.steamos/offload…; /usr/lib/systemd/system is read-only | likely | SteamOS layout | writable paths | the writable overlays cover both either way |
| Chassis type is a handheld (30–32) → IOMMU check exempt | **known**: 30 | recon | system | — |
| TPM 2.0 present (fTPM), event log readable | **known** | recon | Secure Boot / MOK / TPM | — |
| Firmware exposes PKDefault/KEKDefault/dbDefault/dbxDefault (factory restore works) | **known** | recon | efivars list | — |
| Firmware has option ROMs signed by Microsoft (sbctl warns) | unknown | — | `sbctl status` after fetch | we always keep Microsoft's CAs in db; never override sbctl's refusal |
| python3 present; bsdtar, depmod, efibootmgr present | **known** (python 3.14, zstd, xz, pkexec, zenity, fusermount too) | recon | tools present | — |
| mokutil/sbctl/sbsign absent | **known** | recon | tools present | eacsteam writes MokNew/MokAuth itself; sbctl comes from the pinned download |

## Recon results

First run: ROG Ally X, SteamOS 3.10.1, Valve kernel 7.3.1-valve3-1-neptune-73, BIOS RC72LA.313.

- **Secure Boot** off, SetupMode 0 (factory keys present, plus the *Default variables).
  Windows Boot Manager is in BootOrder → Microsoft's CAs must stay in db (they do).
- **lockdown** none on the stock kernel; LSMs `capability,landlock,lockdown,yama,bpf`.
- **Partitions** (nvme0n1): p1 esp 256M vfat (`/esp`, automount), p2/p3 efi-A/B 64M vfat
  (booted one at `/efi`, automount, **rw**), p4/p5 rootfs-A/B btrfs, p6/p7 var-A/B, p8 home ext4.
- **Valve's grub.cfg** (per efi-X) runs `insmod steamenv`, sets `steamenv_quiet`/`steamenv_noisy`,
  then in `menuentry 'SteamOS'`:
  `search --no-floppy --part-uuid --set=root <rootfs-X PARTUUID>` and
  `steamenv_boot linux /boot/vmlinuz-linux-neptune-73 …` + `initrd /boot/amd-ucode.img /boot/initramfs-linux-neptune-73.img`.
  The kernel and initramfs are on **rootfs-X** (btrfs), not on efi-X.
- **steamenv_boot** rewrites the command line: the `steamenv_quiet` words move to the end and
  `steamos.efi=PARTUUID=<efi-X PARTUUID>` is appended. eacsteam reproduces both (exact
  module source unknown; behaviour matched against `/proc/cmdline`, see the unit test).
- **/usr** is a systemd-sysext overlay; `/` btrfs is read-only via the subvolume, so mount flags
  can't be trusted to detect writability → eacsteam always overlays its writable dirs.
- **Keep lists**: globs supported; the device already has third-party ones (tailscale, nix, …).
  Valve's defaults keep `*.service`, `*.socket`, `*.mount`, `*.wants/**`, `*.requires/**` under
  /etc/systemd/system, not `*.timer`/`*.path`.
- **IOMMU** groups absent (`amd_iommu=off` on the stock entry); exempt anyway (chassis 30).
- Decky Loader v4.0.0-pre2 installed.

Bugs this found (all fixed): grub.cfg parser didn't know `steamenv_boot` or `--part-uuid`
(failed closed, no change made); `steamos.efi=` missing; autofs `/esp` and `/efi` not triggered
before use; EAC-boot service not ordered after sysext; recon.sh tried a second ro mount of the
rw-mounted efi-A.
