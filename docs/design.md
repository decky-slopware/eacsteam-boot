# Design

## Goal and constraints

Boot stock SteamOS 3.x (A/B, read-only rootfs) on a kernel that Easy Anti-Cheat's Linux v2
checks accept, with Secure Boot on, without changing how stock SteamOS boots, without
`steamos-readonly disable`, and in a way that survives SteamOS updates and eacsteam's own updates.

## Boot path

```
UEFI ─ BootOrder: [SteamOS (steamcl), …, SteamOS EAC]   ← ours is appended, never first
          │
          └─ \EFI\eacsteam\shimx64.efi   Fedora shim 16.1-7, signed by Microsoft UEFI CA 2011/2023
               └─ grubx64.efi            Fedora grub 2.12-81.fc45, verified by shim (Fedora vendor cert)
                    └─ grub.cfg (ESP)    static stub: search --fs-uuid <ESP>; configfile menu.cfg
                         └─ EFI/eacsteam/menu.cfg      generated menu (eacsteam sync)
                              ├─ eac: vendor kernel from EFI/eacsteam/kernels/<id>/ (verified by shim: MOK or db)
                              │        initrd = SteamOS's initramfs from the selected slot's btrfs rootfs
                              │               + eacsteam add-on cpio (vendor modules for early boot)
                              ├─ sb (opt-in, SB_ENTRY=yes): copy of Valve's kernel signed with the owner's db key
                              │        initrd = SteamOS's initramfs, Valve's arguments
                              └─ back to firmware / firmware setup
```

* **Everything grub reads is in `EFI/eacsteam/` on the ESP.** SteamOS formats /home as ext4 with
  `casefold`, an incompatible feature no grub supports (checked: upstream 2.12 and Fedora's
  fedora-44 branch), so grub can't even open /home. Found on the device; the VM test now uses a
  casefold /home too. Alternatives ruled out: turning casefold off (SteamOS relies on it), Valve's
  efi/var/rootfs partitions (rebuilt by updates), a new partition (would mean shrinking /home).
* **What writes the ESP, and when** (maintainer's choice, "menu only"):
  - with confirmation: shim/grub/stub at install; kernels (`kernels/<id>/`, ~20 MiB each) at install,
    `kernels add/select`, `repair`; removing them;
  - automatically: only `menu.cfg` (a few KB, atomic rename) after SteamOS updates, and `grubenv`
    after the user's own `eacsteam boot …`. The Secure Boot entry for Valve's kernel is off by
    default because it would add a ~15 MiB signed copy per SteamOS update.
  - sync never copies a kernel: a stale active kernel stops sync (old menu stays), stale others
    are left out of the menu. Every write keeps ≥ 32 MiB free on the ESP.
* **grub reads vfat and btrfs.** SteamOS's initramfs is read straight from the slot's rootfs,
  worked out from Valve's grub.cfg (`search --part-uuid`), as Valve's grub does.
* **One-shot choices**: `next_entry` lives in `EFI/eacsteam/grubenv`, and BootNext points at our
  firmware entry. `eacsteam-boot-done.service` clears the choice once the system is up.

## Following SteamOS updates

`eacsteam sync`:
1. Reads `steamos-bootconf selected-image` and mounts that slot's efi/rootfs read-only.
2. Parses Valve's grub.cfg in a fail-closed way: unknown variables, devices or layouts raise
   errors instead of guesses.
3. Rebuilds `EFI/eacsteam/menu.cfg` atomically.
4. With `SB_ENTRY=yes`: signs a new copy of Valve's kernel when its hash changed.

It is triggered by:
- `eacsteam-sync.path`: Valve writes `/esp/SteamOS/conf` when the image changes
- `eacsteam-sync.timer`: every 3 hours and after boot
- the plugin

It defers while an update is running (atomupd/rauc/casync/desync detected). If anything fails, the
old menu stays, and it still points at the older image, which SteamOS keeps intact until its
next update.

`/etc` survival: SteamOS 3.6+ keeps only `/etc` paths listed in
`/etc/atomic-update.conf.d/*.conf`. eacsteam lists every file it owns there, explicitly. As a
safety net, `boot-done` and the plugin re-create any that are missing.

## Kernels compared

| | Bazzite `7.2.9-ogc3.1.fc44` | CachyOS EAC `7.3.7-3` | Valve neptune |
|---|---|---|---|
| Signed by a key EAC accepts | ublue kernel (Universal Blue MOK) | CachyOS EAC CA (db) | no (unsigned for SB) |
| Lockdown | needs `lockdown=integrity` (FORCE_NONE) | forced integrity | — |
| Module signing | enforced under lockdown; machine keyring trusts MOK | MODULE_SIG_FORCE | — |
| Ally X: hid-asus-ally, asus-armoury | yes | **no** | yes |
| Modules | uncompressed, 684 MB | zstd, 170 MB | — |
| On Epic's tested-distro list | Bazzite | CachyOS | SteamOS excluded |

Default: **Bazzite**. It has the Ally X drivers and handheld tuning, so the EAC entry works as a
daily driver. CachyOS is offered as an alternative, and is "least locked down" only in that it
needs no MOK. Valve's kernel can't satisfy EAC (it isn't signed by an accepted key), but it gets
a Secure Boot entry signed with the owner's key, so SB doesn't have to be toggled.

## Secure Boot key model

Two modes (`SB_KEYS`, default `auto`):
- **factory**: keep the vendor's keys. Works when db has Microsoft's UEFI CA (2011 or 2023; it
  signs Fedora's shim) and the kernel is MOK-trusted (Bazzite). Only the MOK is added. Stock
  SteamOS then needs Secure Boot off; no Valve-kernel SB entry (no owner key to sign it).
  `auto` picks it when possible (and the owner key isn't enrolled yet).
- **owner**: the enrolment below. Needed for the CachyOS kernel (its CA goes into db) and for
  the Valve-kernel Secure Boot entry. factory → owner later is just `SB_KEYS=owner` + setup.

Owner-key order of operations:
1. **Back up the variables**, and check that factory defaults exist (PKDefault/dbDefault).
2. **db** gets Microsoft's UEFI and Windows CAs, the owner's key and, optionally, the CachyOS EAC CA. Verify.
3. **KEK** gets Microsoft's KEK CA and the owner's KEK. Verify.
4. **Strong confirmation**: you type `yes`.
5. **PK** gets the owner's PK. Verify that Setup Mode is off.

Any failure before PK leaves the firmware in Setup Mode, where everything boots. Microsoft's CAs
always stay, because GPU option ROMs and Windows need them. sbctl's option-ROM refusal is never
overridden.

Keys and certificates EAC sees:
- **Owner key**: lives in db, never as a MOK, because EAC requires every MOK to be well known.
- **Universal Blue key**: the one MOK, for the Bazzite kernel. It's on Epic's well-known list.

## eacsteam's own updates

- **Code**: lives in `STATE/app/releases/<version>`. `current` is a symlink switched atomically after
  the new code passes `--version`, and the previous release is kept for rollback.
- **Untouched by updates**: state (keys, kernels, menu, config, manifest).
- **Plugin**: its "undo" uses the copy bundled with the plugin, so a broken update can always be
  rolled back.

## Unknowns (to resolve on the device; see `docs/recon.md`)

- Resolved by the first device recon: the initramfs uses the systemd hook (`rd.modules-load=`
  works), keep lists accept globs, the firmware has factory default key variables.
- Whether the Ally X firmware has option ROMs that need Microsoft's UEFI CA (we keep it either way).
- The exact behaviour of Valve's `steamenv_boot` grub module (source unpublished); reproduced from
  grub.cfg + /proc/cmdline: quiet words last, `steamos.efi=PARTUUID=<efi-X>` appended.
- How EAC reacts to the extra owner key in db. Epic documents custom db keys as acceptable;
  untested.
- The exact files EAC's installer writes (they ship with the game). eacsteam recognises EAC by
  what appears in the overlay's upper dir (unit names containing "anticheat" or starting "eac").
- Whether the launcher's bootstrapper uses plain `pkexec` (our polkit rule covers
  `org.freedesktop.policykit.exec` for the active local desktop user during the window).

## Easy Anti-Cheat install (built in)

The launcher's anti-cheat bootstrapper installs EAC at the first game start, elevated with
pkexec. In Game Mode pkexec has no password agent, and `deck` often has no password, so
`eacsteam anticheat install`:
1. requires the EAC entry;
2. writes `/etc/polkit-1/rules.d/49-eacsteam-eac-install.rules`, which allows that user's pkexec
   only while `Date.now() < expiry`, so it is dead at the deadline even if never deleted. A
   systemd timer also deletes it;
3. starts Fortnite (the plugin does this through its Steam shortcut, so it shows in Game Mode);
4. runs a transient watcher (`eac wait`) that closes the window as soon as EAC's unit appears,
   then enables and starts it. `manage_added_units` keeps it enabled after SteamOS updates.

The window is user-initiated, short and logged (`polkit.log`). It deliberately isn't a
permanent path-based rule: the game folder is user-writable, so a permanent rule would be a
standing root escalation.

## Verified so far

- **Unit tests**: grub.cfg parsing, cmdline rules, menu/stub generation, grubenv, EFI signature
  lists and boot entries, initrd resolution and cpio, the keep list covering every `/etc` file.
- **Overlay mount tests (root)**: add-only upper with quarantine, and the modules overlay.
- **QEMU + OVMF Secure Boot + swtpm**, with real Fedora shim/grub and real vendor kernels:
  - Bazzite boots via the MOK and CachyOS via the db CA.
  - The owner-signed Valve-kernel copy boots with only the owner cert in db.
  - Without the MOK, Bazzite is refused.
  - With SB off, everything boots.
  - In the guest: lockdown integrity, BPF LSM, kexec disabled, `iommu=pt` dropped, TPM event log
    present, add-on modules loaded.
