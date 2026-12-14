# Developer notes (project memory)

Durable facts gathered while building eacsteam. Update this file when you learn something.

## Current status / handoff (2026-12-13) — read this first

Where things stand on the maintainer's ROG Ally X (stock SteamOS 3.x, image A, read-only on):
- Installed with factory Secure Boot keys (SB_KEYS=auto -> factory) + Universal Blue MOK
  (enrolled via eacsteam's own MokNew/MokAuth, no mokutil on SteamOS). Secure Boot ON.
- EAC entry (Boot0001, appended last) boots Bazzite 7.2.9-ogc3.1.fc44 from the ESP:
  `eacsteam check` = 12/12 (shim approved by Microsoft Corporation UEFI CA 2011 in PCR 7).
- Game Mode works on the EAC entry: graphical.target ~8 s into userspace, gamepad (InputPlumber
  deck-uhid), steamos-manager, zram, TDP (SimpleDeckyTDP capped at 30 W via asus-armoury).
- EAC service installed via Epic's standalone setup (sysext image in /var/lib/extensions,
  socket active, user 1000 authorized). Epic Games Launcher installed; Fortnite downloading.
- Decky plugin installed from a zip built with scripts/package-decky.sh (an old 0.1.0 build).

Waiting on the device (next things to learn):
1. Fortnite: WORKS (2026-12-14). No `root=` needed. Logs: ~/.cache/com.epicgames.easyanticheat/service.log,
   `journalctl -u easyanticheat_eos`.
2. Cold boot with SB on: BootOrder tries stock SteamOS first (fails SB verification). Does the
   ASUS firmware fall through to Boot0001 or stop? If it stops, needs a maintainer decision about
   the "never first in BootOrder" rule while SB is on (factory mode). Same question decides
   whether the post-MokManager reboot of the one-pass setup lands in EAC by itself.
3. Does BootNext survive `systemctl reboot --firmware-setup` on this firmware?
4. EGL sign-in remembered in Game Mode now (KWallet D-Bus activation file + egl.sh)? Not yet
   re-tested after that change. Wallet password is believed to be empty (SteamOS default).
5. After the next SteamOS update: /var/lib/extensions/easyanticheat_eos.raw still there? EAC
   socket still up? eacsteam menu re-synced for the new slot?

Planned next work:
- Valve-kernel Secure Boot entry (factory -> owner keys): code ready (`sb use-own-keys`, then
  setup), see "Owner-key prep" in the progress log; first device run pending.
- Drop the remaining --via-launcher/polkit-window path once the standalone route is proven.
- The one-pass setup (85b06c2+) hasn't been run end to end on a device yet (the device was set
  up step by step with the older wizard).

How device testing works in this project: the maintainer runs commands over SSH on the Ally and
pastes the output; Claude works in a cloud container with the repo, runs unit tests (and the
QEMU VM test when relevant), commits and pushes to master, the maintainer `git pull`s on the
device (~/eacsteam-boot) and re-runs `sudo bin/eacsteam install --apply` / `sync` as needed.

## EAC Linux v2 requirements (as Epic/Bazzite check them)
- Kernel + modules signed by a well-known key; every enrolled MOK must be well-known;
  custom owner keys go in **db**, not MOK.
- TPM 2.0, Secure Boot on, measured boot (PCR 8/9 events).
- IOMMU on, passthrough off — handhelds are exempt (Bazzite exempts Valve and chassis
  types 30–32). We still add `iommu.passthrough=0` and drop `iommu=pt`.
- `lockdown=integrity` explicitly on the cmdline, kexec disabled via
  `sysctl.kernel.kexec_load_disabled=1`, BPF LSM in `lsm=`.
- Fortnite Linux beta: launched 2026-12-02. Epic tested Bazzite, CachyOS, Fedora,
  Omarchy, Ubuntu. Steam Deck/SteamOS listed as not supported (hence this project).

## Boot chain
firmware → Fedora shim 16.1-7 (MS-signed) → Fedora grub 2.12-81.fc45.
- grub: no embedded config; reads grub.cfg from its own dir (EFI/eacsteam/);
  prefix /EFI/fedora; 116 builtin modules (search_fs_uuid, ext2, btrfs, configfile,
  loadenv, efifwsetup, tpm, linux, test, blscfg, regexp). Can't load modules from disk under SB.
- **/home is unreadable for grub**: SteamOS formats it ext4 `casefold` (+ metadata_csum_seed,
  orphan_file); grub 2.12 / Fedora fedora-44 have no INCOMPAT_CASEFOLD → refuses the fs. Found on
  the Ally X 2026-12-13 (stub fell back to "menu not found").
- So everything grub reads is in <ESP>/EFI/eacsteam/: static grub.cfg (search --fs-uuid <ESP>,
  configfile menu.cfg), menu.cfg (sync, auto), grubenv, kernels/<id>/{vmlinuz,initrd-addon.cpio}
  (confirmed copies only), sb/ (SB_ENTRY=yes only; default now "no"). ESP_MIN_FREE 32 MiB.
  Maintainer chose "menu only" automatic ESP writes. Valve initramfs read from rootfs btrfs.
- One-shot boot: EFI/eacsteam/grubenv (`next_entry`) + efibootmgr BootNext.
- "SB entry" = a *copy* of Valve's kernel signed with the owner db key via sbctl, booted
  by our shim+grub. Valve's grub/kernel are never signed or modified.

## Pins (config/artifacts.json) — all verified against eacnix
- shim rpm sha256 0a119f3488e5da27ca55c1864ee8e131afa5ecf27689385ba09b805eb00dd608
- grub rpm sha256 30d2b7b28c338db39cba72f88112defcd32bcff9f5f1ce454fc1420368599e9d
- Bazzite akmods layer e0282fd2bba3dd1f386c791c40c1d57b0dcc2b49586653a1a62659cb5859f7db
  (ghcr, `Authorization: Bearer QQ==`), kver 7.2.9-ogc3.1.fc44.x86_64.
  Newer tags exist (ogc-44 → 7.2.9-ogc7.1, ogc-45 → 7.3.8-ogc1.1, ogc-lts-44 → 6.18.64).
- CachyOS EAC 7.3.7-3 sha 1f016955…4cc3, key pkg aa7af8ef…c48d.
- sbctl 0.18-2 (Arch) 4b42e298…961f; needs libpcsclite.so.1 from pcsclite 2.5.5-1 (97a61e81…4c4c).

## Kernels
**Bazzite 7.2.9-ogc3.1 (default)**: hid-asus-ally + asus-armoury present; nvme/btrfs/ext4/vfat
builtin; overlay/zram modules; uncompressed .ko; 684M modules. LOCK_DOWN_KERNEL_FORCE_NONE
(so cmdline lockdown is required), LSM "yama,integrity,selinux,bpf,landlock,ipe",
INTEGRITY_MACHINE_KEYRING=y. Signed by "ublue kernel"; MOK cert
etc/pki/akmods/certs/akmods-ublue.der (ublue-os-akmods-addons). Extra kmods: xone, xpadneo,
v4l2loopback, vhba, openrazer, wl.

**CachyOS EAC 7.3.7-3 (alternative)**: signed by "CachyOS EAC Signing 2026 A" / CA "CachyOS EAC CA"
(goes in db, `sbctl enroll-keys --append --partial db --custom`). Forced lockdown integrity,
MODULE_SIG_FORCE, zstd modules, nvme/vfat/overlay as modules, **no hid-asus-ally**, 170M.
On Epic's tested list but not on the October key list.

## SteamOS layout
Verified on the Ally X (SteamOS 3.10.1, docs/recon.md): esp 256M vfat (/esp automount),
efi-A/B 64M vfat (booted one rw at /efi, automount), rootfs-A/B btrfs ro, var-A/B ext4, home ext4.
- /usr is a systemd-sysext overlay → eac-boot unit After=/PartOf= systemd-sysext.service.
  Known gap: `systemd-sysext refresh` run by hand (not via the service) would hide our
  submounts until `eacsteam eac-boot-setup` reruns (idempotent).
- Mount flags lie (btrfs ro subvol looks rw) → mounts.mount_writable always overlays.
- /etc is an overlay mounted in the initramfs (upper /var/lib/overlays/etc/upper).
- steamcl → efi-X EFI/steamos/grubx64.efi → efi-X EFI/steamos/grub.cfg →
  `search --part-uuid --set=root <rootfs-X>`; `steamenv_boot linux /boot/vmlinuz-linux-neptune-73`
  → kernel/initramfs on rootfs-X:/boot. steamenv_boot moves $steamenv_quiet words to the end and
  appends `steamos.efi=PARTUUID=<efi-X>`; steamos._steamenv_args + slot_boot_info reproduce it
  (fixture tests/fixtures/steamos-3.10-grub.cfg, test RealSteamOSGrub).
- `steamos-bootconf selected-image|this-image`; /dev/disk/by-partsets, by-partlabel.
- Keep list (3.6+): /etc/atomic-update.conf.d/*.conf, one path per line; defaults
  /usr/lib/rauc/atomic-update-keep.conf. Globs `*`/`**` supported (verified).

## Design decisions
- Initrd = Valve's initramfs for the slot (read by grub straight from the slot fs) + an
  appended small newc cpio with vendor modules for early boot (`rd.modules-load=`).
- On EAC boot only (`eacsteam-eac-boot.service`, before sysinit): overlay
  /usr/lib/modules with the vendor tree, writable overlays on /usr/lib/systemd/system and
  /usr/local/bin (upper in STATE; upper may only ADD files — shadowing/whiteouts go to
  quarantine), then modules-load restart, udev trigger, daemon-reload. Chosen over sysext.
- Enrolment: backup vars → factory-default check → db (MS + own [+ CachyOS CA]) → verify →
  KEK → verify → strong confirm → PK → verify SetupMode=0. Never overrides sbctl's OpROM refusal.
- MOK: mokutil if present, else write MokNew/MokAuth ourselves (Arch's mokutil needs libcrypto.so.4).
- Code lives in STATE/app/releases/<ver>, `current` symlink, STATE/bin/eacsteam → units call that.
  Updating code never touches keys/kernels/state.

## Epic Games Launcher (EGLv2, Tauri AppImage)
- URL: https://launcher-public-service-prod06.ol.epicgames.com/launcher/api/installer/download/EpicGamesLauncher-x86_64.AppImage
  (redirects to CDN; seen 0.134.0+gbf12404, 172755448 bytes).
- Scheme handler x-scheme-handler/com.epicgames.launcher; data dir com.epicgames.eglv2.
- Installs EAC via pkexec (zenity fallback); bundled GE-Proton11-14 pin; self-updates
  in place (needs TMPDIR on the same fs); reads SB EFI vars itself.
- EAC service is `easyanticheat_eos` (socket-activated). OUTDATED assumption: that it writes
  /usr/local/bin and /usr/lib/systemd/system directly. On SteamOS Epic's setup builds a sysext
  image instead (see "EAC standalone service" in the progress log); writable overlays are off.
- Sign-in tokens live in the Secret Service (keyring crate) → KWallet must run in Game Mode.

## Unverified / open
- Does `sbctl enroll-keys --partial db --microsoft` include the MS certs? (check with `--export esl`)
- steamenv_verbosity values other than ""/quiet: assumed to select $steamenv_noisy (module source unknown).
- Valve's grub can't verify kernels under SB (assumed; never relied on).

## Test environment (cloud container)
QEMU + OVMF (OVMF_CODE_4M.secboot.fd; OVMF_VARS_4M.ms.fd = MS keys + SB on; OVMF_VARS_4M.fd = setup
mode), swtpm, busybox-static, btrfs-progs, sgdisk, depmod, squashfs-tools. No /dev/kvm (TCG only).

## Progress log
- c7e4d13: common, efi, steamos, artifacts, initrd + pins.
- cf7822d: bootcfg, sync, mounts, secureboot, mok, check, install, units, CLAUDE.md, these notes.
- next: cli.py (setup wizard, status/check/kernels/boot/sb/eac-service/repair/uninstall), bin/eacsteam.
  Smoke-tested: --help, status, kernels available (no root/ESP needed for those).
- recon.sh + docs/recon.md written (not yet run on the device; ask the maintainer to run it).
- Recon from the device (SteamOS 3.10.1) → fixes: steamenv_boot/--part-uuid parsing, steamos.efi=,
  automount triggering (/esp, /efi), sysext ordering, always-overlay. 23 unit tests OK.
- First device run: `check` as expected on stock boot (3/12). `setup` dry run crashed (ESP size of
  undownloaded files) → fixed; dry run now previews downloads, menu (sync.describe_plan, read-only,
  slot_boot_info(stash=False)), exact efibootmgr cmd, steps 3-7. Test SetupDryRun.
- casefold /home → boot files moved to the ESP (see Boot chain). VM harness now builds a
  casefold /home, btrfs rootfs-A for Valve's initramfs, and fills a staging ESP with eacsteam's
  own install_esp_kernels/plan_entries. Old STATE/boot is removed by install/repair.
- **First EAC boot on the Ally X (2026-12-13): works.** Bazzite 7.2.9 from the ESP, lockdown
  [integrity], amdgpu + hid_asus_ally/asus_armoury load, SSH up, Steam came up after ~5 min.
  Causes found: (1) Fedora kernels have CONFIG_DRM_SIMPLEDRM=y → simpledrm takes card0 (splash
  holds it), amdgpu = card1, user steamos-manager reads card0 sysfs → ENOENT, hangs, 90 s start
  timeout ×N before gamescope-session.target proceeds. Fix: EAC_COMPAT in bootcfg adds
  `initcall_blacklist=simpledrm_platform_driver_init` (symbol verified in Bazzite System.map).
  (2) kdumpst-init fails (kexec disabled) → `systemd.mask=kdumpst-init.service`.
  (3) eac-boot service took 46 s: `udevadm settle` before sysinit.target always timed out → removed.
- Second EAC boot: card0 = amdgpu (simpledrm fix works), loader 0.9 s, but userspace 96 s:
  eac-boot was After=local-fs.target; on SteamOS local-fs waits for the zram swap, and
  /dev/zram0 only became ready after eac-boot's udev replay (zram-generator's modprobe fails
  before the modules are visible) → 90 s device timeout. InputPlumber (user's sysext) merged
  only at 92 s; gamepad dead in Game Mode, touch OK; user steamos-manager still timed out.
  Fix: new eacsteam-eac-early.service (After home.mount + udev, Before swap.target and
  systemd-sysext) mounts the modules overlay + replays udev; eacsteam-eac-boot.service
  (after sysext) remounts modules over the merged /usr, writable dirs, EAC units.
  A sysext directory extension for the modules was tried but couldn't be verified in the
  container (no sysext merges possible there) → not shipped.
- Gamepad (still in that 2nd boot, before the early-unit fix): Bazzite's `hid_asus_ally` binds the
  controller → evdev "ASUS ROG Ally X Gamepad" (event9, js0); xpad not loaded. InputPlumber
  (user sysext) spams `Failed to write event to .../target/gamepad0: TrySendError(Closed)` →
  its virtual target died while it still grabs the source → no input. Stock SteamOS kernel
  has no hid_asus_ally (xpad-style device instead; to confirm on stock: `lsusb -t`).
  **Unverified** fix candidates: `module_blacklist=hid_asus_ally` on EAC entries, or just a
  late InputPlumber start (timing) that the early unit already fixes. Runtime test asked.
- Third EAC boot (early unit): graphical.target after 9.0 s userspace (was 96 s), zram0 swap
  OK. InputPlumber starts at 7 s but `Error creating target device: NotFound` → virtual pads
  never created → 38k `TrySendError(Closed)`. Cause: Fedora builds uinput/uhid as modules
  (Neptune: built in); kmod-static-nodes ran before the modules mount, so /dev/uinput,
  /dev/uhid (and fuse etc.) static nodes don't exist. Fix: eac_boot_early → _static_nodes()
  (kmod static-nodes → /run/tmpfiles.d, systemd-tmpfiles --prefix=/dev --create --boot,
  modprobe uinput uhid). hid_asus_ally is fine (InputPlumber uses hidraw + evdev).
  Also seen: rog_ally driver "Could not set apply_all" (asus_armoury sysfs differs; harmless?).
- Same root cause for the slow Game Mode: user steamos-manager opens /dev/uinput (strace:
  `openat("/dev/uinput", O_WRONLY) = ENOENT`), logs "Encountered error running: No such file",
  shuts down its services but never exits → Type=notify start times out (90 s) → restart loop.
  Fixed by the same _static_nodes()/modprobe uinput. (Also ENOENT but harmless:
  hwmon*/device/pp_power_profile_mode "GPU power profile", /sys/class/ieee80211/dev/index.)
- Fourth EAC boot (d544806): Game Mode fast, gamepad works (InputPlumber deck-uhid target),
  user steamos-manager OK. `check` on the EAC entry, SB still off: 10/12 — only fails are
  SecureBoot=0 and the PCR 7 db-authority warn (expected while SB is off). Bazzite modules
  signed 'Universal Blue', lockdown/kexec/BPF LSM/IOMMU pass. Next: `setup` (keys/MOK/SB).
- Ally X factory keys (sb status): db = ASUSTeK Notebook SW Key, Microsoft Corporation UEFI CA
  2011, Windows Production PCA 2011, Windows UEFI CA 2023, Microsoft UEFI CA 2023, Microsoft
  Option ROM UEFI CA 2023; KEK = ASUSTeK + MS KEK CA 2011 + MS KEK 2K CA 2023; PK = ASUSTeK;
  PKDefault/KEKDefault/dbDefault/dbxDefault present. mokutil isn't installed on SteamOS.
  → maintainer chose "factory now, own keys later": new SB_KEYS (auto|factory|owner),
  secureboot.key_mode(); setup skips steps 3/5 in factory mode. Test KeyMode.
- (dropped later: dist/ is no longer committed; package-decky.sh always builds, pnpm or npx pnpm.)
- SimpleDeckyTDP 1.0.8 on the EAC entry seemed to fall back to a plain AMD/EPP backend (stock: Asus).
  Both asus-nb-wmi ppt_* and asus-armoury ppt_pl1_spl/pl2_sppt/pl3_fppt exist on Bazzite
  (pl1 13 W, range 7-30), and the plugin supports both (prefers armoury). Cause not found;
  maintainer: "works, leave it". Possible lead: two platform-profile handlers on Bazzite.
- TDP on the EAC entry: Bazzite has both asus-nb-wmi ppt_* (legacy) and asus-armoury
  firmware-attributes (ppt_pl1_spl 7-30, ppt_pl2_sppt 15-43, ppt_pl3_fppt 15-53, read on
  battery). SimpleDeckyTDP 1.0.8 prefers asus-armoury and caps the slider at ppt_pl1_spl's
  max (30 W; armoury's limits are likely AC/DC dependent — unverified). Works; >30 W not
  needed on battery. Left as is.
- MOK enrolled via MokManager on the Ally (eacsteam's own MokNew/MokAuth, no mokutil). After
  the reboot SteamOS came up through Valve's loader: MokNew/MokAuth gone, but no MokListRT
  (shim only creates it when it's in the chain) → setup thought "not enrolled" and asked to
  queue again. Fix: mok.is_enrolled() → None when MokListRT isn't visible; setup then says to
  boot the eacsteam entry and re-run (MOK_VERIFY_HOWTO) instead of re-queueing.
- **2026-12-13: 12/12 on the Ally X** with factory keys + ublue MOK, Secure Boot on: shim
  approved by db (Microsoft Corporation UEFI CA 2011, PCR 7 event), shim validating, PCR 4
  chain shim -> grub -> kernel, Bazzite 7.2.9 signed 'Universal Blue', MOKs fedoraca + ublue.
  IOMMU: 1/28 groups passthrough (0000:64:00.0), accepted as handheld (chassis 30).
  Next: step 7 (Epic launcher + EAC install) on the device.
- Step 7 first run: launcher started via `systemd-run --user` was invisible in Game Mode
  (gamescope only shows Steam-started apps). Setup step 7 now only installs the launcher and
  says: add to Steam (plugin), install Fortnite, then `eac install` (15-min window is far
  shorter than a Fortnite download). eac.install skips the hidden launch when gamescope runs.
- EGL sign-in not remembered in Game Mode (fine in Desktop Mode). EGL binary strings: tokens
  in the Secret Service via the `keyring` crate ("Secret Service may be unavailable",
  com.epicgames.eglv2/tokens/v1/). Device has ~/.local/share/kwalletd/kdewallet.kwl. Game
  Mode starts no KWallet → egl.sh now starts ksecretd/kwalletd6/kwalletd5 when nothing owns
  org.freedesktop.secrets. Unverified: whether the wallet opens without a prompt there.
- TODO (maintainer wants it later): Valve-kernel Secure Boot entry = factory -> owner keys
  (SB_KEYS=owner, SB_ENTRY=yes, setup). Before doing it on the device: (1) keep the factory
  db/KEK certs too (ASUSTeK Notebook SW Key / KEK may matter for ASUS EFI tools/capsules):
  NOT sbctl `--firmware-builtin`: CachyOS wiki says on ASUS (and Gigabyte) boards it can
  create duplicate entries and a "Secure Boot Violation"; append the ASUS certs ourselves or skip;
  (2) "Clear Secure Boot keys" may wipe dbx: re-enroll dbxDefault afterwards (sbctl doesn't);
  (3) ESP room for the ~15 MB signed Valve kernel copy (32 MiB floor). No own MOK ever
  (Epic: MOKs must be well-known) — owner key goes into db only.
- CachyOS EAC wiki (read 2026-12-13, page updated 2026-11-26) takeaways:
  * Their EAC options: lockdown=integrity lsm=landlock,lockdown,yama,integrity,bpf
    iommu.passthrough=0 intel_iommu=on module.sig_enforce=1 sysctl.kernel.kexec_load_disabled=1.
    → added module.sig_enforce=1 to ours. intel_iommu=on is Intel-only (AMD IOMMU is on by
    default). They also say the options "must contain root=": SteamOS has no root=
    (steamos.efi=…); whether EAC itself cares is UNKNOWN — watch for "system not supported".
  * Boot managers signed with the owner's own key (their GRUB/rEFInd) don't pass EAC; their
    eac-status warns "Boot was also verified by Database Key". Our EAC chain is verified only by
    Microsoft UEFI CA (shim) + shim's vendor/MOK certs — keep the owner key out of the EAC chain
    (owner key only for the Valve-kernel SB entry).
  * Steam Deck explicitly unsupported (key enrolment can brick it). Ally X has Restore factory keys.
- EAC standalone service (Epic doc, via maintainer): download
  https://modules-cdn.eac-prod.on.epicgames.com/service/linux_x64/easyanticheat_eos_setup,
  `sudo ./easyanticheat_eos_setup install standalone`; revert `easyanticheat_eos uninstall standalone`.
  Needed when EGL is a Flatpak; works without EGL. From its help/strings (sha256 f7ca164b…
  on 2026-12-13, 3.8 MB ELF, not pinnable): immutable OS detection (/usr ro, or ID=steamos) →
  builds sysext /var/lib/extensions/easyanticheat_eos.raw (mke2fs, extension-release ID=_any)
  with /usr/local/bin/easyanticheat_eos + easyanticheat_eos.{socket,service} +
  sockets.target.d drop-in; runs `systemd-sysext refresh`, daemon-reload, enables the socket.
  Users authorized in /var/lib/easyanticheat_eos/authorizedusers/<uid> (`--uid=`). Commands:
  install/uninstall/repair/authorizeuser/verify-installation/verify-and-install, --immutable=.
  → `eac install` now does this (default); old polkit route = `--via-launcher`. After the
  refresh on the EAC entry, eacsteam re-runs mounts.eac_boot_setup (refresh re-mounts /usr).
  Consequence: the writable /usr/lib/systemd/system + /usr/local/bin overlays (WRITABLE_DIRS)
  are probably unnecessary → drop them once EAC is confirmed working. UNKNOWN: whether
  /var/lib/extensions survives SteamOS A/B updates (the user's inputplumber sysext lives there
  too — check after the next update; else add a boot-time `repair`).
- Streamlined setup (maintainer's ask): one `setup --apply` = install + EGL + EAC standalone +
  MOK request (state mok_queued) + BootNext=eac + offer `systemctl reboot --firmware-setup`
  (SB still off) → user enables SB → EAC entry → MokManager → reboot. boot-done on the EAC
  entry runs the checks itself (state last_check, setup_step=done when all pass). Desktop
  Mode: sign in to EGL, install Fortnite + Steam shortcut. User D-Bus activation file
  ~/.local/share/dbus-1/services/org.freedesktop.secrets.service (ksecretd/kwalletd6) so the
  sign-in works in Game Mode even from EGL's own Steam shortcut (bypasses egl.sh).
  UNKNOWN (device): (a) does ASUS firmware honour BootNext after a firmware-setup reboot;
  (b) after MokManager's reboot (BootNext used up) with SB on, BootOrder tries stock first,
  which fails verification: does the firmware fall through to Boot0001 or stop? Same question
  for every cold boot with SB on in factory mode — affects daily use; may need a maintainer
  decision on the "never first in BootOrder" rule while SB is on.
- EAC standalone install on the device (EAC entry): setup built + merged the image ("Using
  extensions 'easyanticheat_eos.raw', 'inputplumber'"), then "Failed to start
  easyanticheat_eos.socket: Unit not found" (exit 15): eacsteam's writable overlay on
  /usr/lib/systemd/system (mounted on the old /usr) stayed on top and hid the new units.
  umount of the two writable overlays + daemon-reload → socket "active (listening)", static
  (no [Install]; pulled in by sockets.target.d drop-in). Fix: WRITABLE_DIRS default empty;
  eac install unmounts them first, then mounts.after_sysext_refresh + `systemctl start` socket.
- Valve vs Bazzite kernel (device, 2026-12-13): Valve's is 7.3.1-valve3-1-neptune-73 (newer
  than Bazzite 7.2.9-ogc3.1). Module diff (Valve-only, minus Bazzite's .ko + modules.builtin,
  Ally-relevant subtrees): no Ally hardware driver missing. Notable leftovers: bmi323_spi (Ally's
  IMU is on I2C, works), ec_sys (EC debug access; some fan tools use it), acpi_configfs,
  erst-dbg, zotac-zone-platform, kbatt/kfan (unknown, not identified). Differences inside shared
  drivers (gamescope/HDR/power patches) not compared.
- **First Fortnite start on the EAC entry (device): EAC refused with "This game requires
  iommu.passthrough=0 and intel_iommu=on at boot."** On an AMD machine. So EAC string-matches
  the cmdline (same list as CachyOS's EAC options). Added intel_iommu=on to the EAC args and to
  check.py's IOMMU check. Lesson: EAC checks cmdline words literally; keep CachyOS's list in sync.
- Owner-key prep (implemented, NOT run on a device): automatic SB var backups (every
  `setup --apply`, deduped by digest; forced before clearing and before enrolling;
  `sb backup`). Vendor certs kept via sbctl's custom folders (keys/custom/{db,KEK}/vendor-*.der,
  from dbDefault/KEKDefault + newest pre-clear backup, minus the 7 CNs sbctl 0.18 --microsoft
  adds, deduped by bytes). dbx restored between KEK and PK (still Setup Mode) from the larger of
  dbxDefault / pre-clear backup, written with an empty-signature AUTH_2 header (efitools
  `efi-updatevar -e` style), attrs 0x27; non-fatal. UNKNOWN: whether ASUS/AMI accepts that write
  in Setup Mode. `sb use-own-keys` sets SB_KEYS=owner + SB_ENTRY=yes. SB_KEEP_VENDOR_CERTS=no opts out.
- Plugin showed EAC "not installed" + its install failed: the installed copy
  (STATE/app/current) and the plugin's bundled copy were both 0.1.0 from before the standalone
  code; same version string → never replaced. Fix: any --apply run refreshes the installed copy
  when its code digest differs (never downgrades); plugin uses the newer of bundled/installed;
  version 0.2.0.
- Dropped the legacy launcher/polkit EAC install and the writable /usr overlays (WRITABLE_DIRS,
  mount_writable, manage_added_units). Only the standalone service remains (the Flatpak EGL,
  Epic's supported one, can't install EAC at all). Old STATE/overlay/usr-* dirs are leftovers.
- Steam Deck guard: setup refuses on DMI vendor Valve (Jupiter/Galileo) unless --force + typed
  yes; plugin shows a stop card (maintainer: Deck firmware's SB support is partial, MOK step can
  break SteamOS boot).
- kernels add/remove/select now dry-run by default (--apply), so the plugin can preview them.
- status --json has `next` (cli.journey): step + action for the plugin's hero card.
- **Release v0.2.0** (2026-12-13): assets install.sh + eacsteam-0.2.0-decky.zip. Installer:
  curl .../releases/latest/download/install.sh | bash (refuses root and Steam Deck, needs a sudo
  password, installs the plugin into ~/homebrew/plugins if Decky exists, then setup dry run).
  New plugin UI (status.next card, background jobs + poll(), MOK password dialog, restart-and-play
  via localStorage flag, boot-file refresh prompt). Not yet run on the device.
- Device state at release: EAC entry cmdline still lacks intel_iommu=on / module.sig_enforce=1
  (menu not re-synced since); device checkout needs `git fetch && git reset --hard origin/master`
  (history was rewritten for authorship). /tmp smoke test of status/eac/epic as deck: OK.
- Default boot (maintainer: opt-in allowed): `default eac|sb|stock` (dry run, --apply) moves
  eacsteam's entry first in BootOrder (+ eacsteam menu default) or puts SteamOS's \EFI\steamos\
  entries first and ours last. status.firmware_default. Device BootOrder seen 2026-12-13:
  0000 SteamOS, 0005 UEFI OS (\EFI\BOOT\BOOTX64.EFI), 0001 eacsteam, 0002 Windows.
- **2026-12-14: Fortnite works** on the Ally X (EAC entry, SB on, factory keys + ublue MOK,
  standalone EAC service) after the menu got intel_iommu=on + module.sig_enforce=1.
- Own-keys loop (device, 2026-12-14): `sb use-own-keys` set SB_ENTRY=yes before keys existed;
  setup's install step syncs the menu first and sync raised "SB_ENTRY=yes but there are no
  Secure Boot keys yet" every time, so create_keys was never reached (CLI and plugin). Fix
  (0.2.2): the sb entry is just left out until the owner key is in db.
- Owner enrollment on the device: db OK, then "sbctl refused to enroll KEK: file is immutable".
  efivarfs sets FS_IMMUTABLE_FL on vars it creates; sbctl's CheckImmutable scans all key vars
  before every partial step. Fix: `--ignore-immutable` + chattr -i on the var being written.
- **Owner keys enrolled on the Ally X (2026-12-14)**: db = owner + 5 MS + ASUSTeK Notebook SW Key;
  KEK = owner + 2 MS + ASUS KEK; PK = owner; dbx 495 entries restored (AUTH_2 empty-sig write
  in Setup Mode WORKS on ASUS/AMI). Quirk: SetupMode stays 1 after the PK write until the next
  reset (AMI), so the post-PK "still Setup Mode" check was wrong → now checks the PK var holds
  our cert (secureboot.pk_is_ours) and says it applies at the next restart.
- Setup progress (0.2.4): cli.setup_progress() derives a checklist from the machine (install, apps,
  keys, mok, secure-boot, checks, fortnite; done/todo/waiting/failed/skip), in status --json
  `progress`; failures recorded per step (state setup_failed, cleared on success). setup --apply
  prints it, asks ONE y/N (plugin: its dialog), then preconfirms ordinary confirms; only the PK
  still needs a typed yes. Plugin shows the checklist and the last failure.
- Owner keys live on the Ally X: SB on, SetupMode 0 after one restart; EAC entry still boots.
  Menu now hidden (TIMEOUT default 0, timeout_style=hidden, no 'Loading' echo); entry choice only
  via `boot`/`default`. The static ESP stub keeps its 5 s fallback menu (only if menu.cfg is missing).
- 0.2.6/0.2.7 (maintainer: "consent fatigue", "fragile", "button soup"): plugin rebuilt (setup view =
  checklist + one button; set-up view = running entry, Play Fortnite, Restart into, Starts by
  default; rest under More, grouped); controls disabled while busy; no toasts; restart/default
  need no dialog. Entry names: SteamOS + EAC / SteamOS (Secure Boot) / SteamOS. CLI renamed:
  restart (was boot; now restarts unless --later), update (self-update, --undo), kernel (use),
  keys (own, create, mok), anticheat (remove), launcher (remove), desktop, uninstall
  --everything; targets eac/secure/steamos. Old names mapped in cli.rename_old/normalize.
- EGL v2 CLI (strings of usr/bin/EpicGamesLauncher, 2026-12-14 build): parser list
  "installer-session-id utm shell-attach-relaunch minimized background launch-link silent-link
  -epicenv= --epicenv -applabel= --applabel"; startup modes App.Startup.StartHiddenOnLogin /
  StartHiddenLinkActivation; setting minimizeToTray. Fortnite shortcut now passes `-minimized`
  (spelling UNVERIFIED on the device). KWallet: the session-wide D-Bus activation file is gone
  (removed on install if ours); egl.sh starts ksecretd/kwalletd* only when nothing owns
  org.freedesktop.secrets, runs the launcher (no exec), then kills the wallet it started.
  Tested with stand-ins; not yet on the device.
- 0.3.0: Fortnite shortcut = STATE/bin/eacsteam `play` (play.py preflight: on eac entry, launcher,
  EAC service + user, Fortnite dir, last checks; then exec egl.sh -minimized URI). Refusal → JSON
  in $XDG_RUNTIME_DIR/eacsteam-play.json; plugin listens to AppLifetime notifications for the
  shortcut and shows the reason + fix (restart and play / Desktop / open QAM Decky tab). Only the
  Fortnite shortcut is made (launcher stays in Desktop Mode's menu); the old launcher shortcut is
  removed, the existing Fortnite one updated in place (keeps its id and artwork). Artwork
  (config/artwork.json, SteamGridDB URLs, applied only to new shortcuts): portrait/hero/logo/icon
  set, sha256-verified against the maintainer's files; wide (920x430, sha 42780242…) still empty.
  Maintainer's current Fortnite art (SGDB game 36136): sha256 portrait 4db4f973…, wide 42780242…,
  hero dc2d7c26…, logo 77b0615b…, icon 0e4b6ee4…; logo BottomLeft 50%/31%.
- **Release v0.3.2** (2026-12-14): install.sh + eacsteam-0.3.2-decky.zip. Pending on the device: the
  Fortnite shortcut through `eacsteam play` (refusal dialog, restart and play, -minimized).
- OEM logo on the EAC entry: kernel log showed `fbcon: Taking over console` at 2.04 s (built-in
  efifb/vesafb on the firmware framebuffer, simpledrm already blacklisted) and amdgpu at 6.9 s,
  so ~5 s black instead of the logo. Bazzite: FB_EFI=y, FB_VESA=y, SYSFB_SIMPLEFB=y,
  DRM_AMDGPU=m; Valve's initramfs has no amdgpu (built into its kernel). Fix (0.3.3):
  `video=efifb:off video=vesafb:off` in EAC_COMPAT. UNVERIFIED on screen until the next EAC boot.
- First Fortnite start through `eacsteam play` (2026-12-14): play OK; EGL started hidden
  (`App.Startup.StartHiddenLinkActivation mode=Tray`, so the minimized/silent start works) and
  restored the session from KWallet, then self-updated 0.134 -> 0.135 and relaunched; the
  wrapper had stopped KWallet when the first process exited, so the relaunched one got
  `No default store has been set` -> no refresh token -> sign-in window, and Steam stayed on
  it. Fix (0.3.4): keep the wallet until no `usr/bin/EpicGamesLauncher` process is left.
  KWallet timing in Game Mode: ksecretd owns org.freedesktop.secrets after ~60 ms, default
  collection (kdewallet) after ~70 ms; ksecretd aborts without DISPLAY (fine under Steam).
- Launcher window in Game Mode: EGL logs `start-minimized, staying hidden` (works), but gamescope
  has no minimize and shows the app's newest window, so Steam stayed on the launcher. Game Mode
  env: XDG_CURRENT_DESKTOP=gamescope, DISPLAY=:0, GAMESCOPE_WAYLAND_DISPLAY=gamescope-0.
  Fix (0.3.5, maintainer's rule): eglwatch.py, started by egl.sh in Game Mode only, unmaps the
  launcher's X windows (xdotool, by pid) while Fortnite has a visible window OR the launcher's
  newest log event says hidden (ReadyStayedHidden/StartHiddenLinkActivation vs
  ReadyRevealed/HiddenStartRevealed/Foreground.Presented); maps them back when the launcher
  reveals itself and Fortnite has no window. Fortnite window = xdotool classname/name match
  (UNVERIFIED which one matches on the device).
- 0.3.5 watcher never saw the launcher: EGL rewrites its argv ("EpicGamesLauncher -minimized ..."),
  so `pgrep -f usr/bin/EpicGamesLauncher` matched nothing (same bug in the 0.3.4 KWallet
  keep-alive). Process name (comm) is unaffected: "EpicGamesLaunch" (AppRun.wrapped is a 31 KB
  starter that execs usr/bin/EpicGamesLauncher; the AppImage runtime process also has that comm).
  0.3.6 matches by comm in both. Lesson: don't pgrep -f for apps that rewrite argv.
- 0.3.6 on the Ally: Fortnite from the library starts with no launcher window in Game Mode (maintainer: works).
- (old) TODO: tests (unit + QEMU),
  Decky plugin, EGL/Fortnite setup + Steam shortcuts, EAC service mgmt, self-update, README.

## CLI map (lib/eacsteam/cli.py)
setup [--apply] (wizard; resumable: re-run after each reboot) · status · check · fetch · kernels
list|available [--online]|add|remove|select · install|repair|uninstall [--apply] [--purge] ·
sync · boot eac|sb|stock [--reboot] (grubenv next_entry + BootNext) · default <entry> ·
sb status|create-keys|enroll [--with-cachyos-ca]|mok-enroll|mok-cancel · eac-service [start].
Internal (systemd): eac-boot-setup, boot-done (clears one-shot choice, auto-repairs /etc drift).
Global: --json (for the Decky backend), -q. Write commands are dry runs unless --apply.

## Tests
- `python3 -m unittest discover -s tests` — offline, no root (fake STATE + efivars under a tmp dir).
- Bugs the unit tests caught: grub word-splits unquoted `$var` (now `steamos._words`); `($root)`
  was treated as an unknown variable. Generated grub configs must never `insmod` (no disk
  modules under SB) — asserted by a test.
- VM test (tests/vm/run.py) proved: OVMF SB + MS keys → Fedora shim → Fedora grub → ESP stub →
  `search --fs-uuid` + `configfile` of the menu on ext4 /home → menu shows. Works.
- Bug the VM test caught: grub does NOT expand variables inside single quotes, so device paths
  must be double-quoted (`bootcfg.dev_path`). Also: `sgdisk -q` silently writes no table here.
- **VM results (2026-12-13, TCG, OVMF 4M secboot, Fedora shim 16.1-7 / grub 2.12-81.fc45): 5/5 PASS**
  eac-bazzite (MOK) · eac-cachyos (db CA) · sb-owner (owner-signed Valve-kernel copy, only owner
  cert in db) · neg-no-mok (refused → SB enforced) · sb-off (all boot). Verified in-guest:
  lockdown=[integrity], bpf in LSM list, kexec_load_disabled=1, iommu=pt dropped, TPM event log,
  add-on modules load (overlay). Shim accepts kernels carrying two signatures (vendor + owner).
- Found via VM: busybox modprobe can't load .ko.zst under lockdown ("Key was rejected") because it
  passes compressed bytes to init_module. The add-on now stores modules decompressed (initrd.py).
  Real kmod decompresses itself, but this removes the dependency.
- Fake initramfs needs /lib -> usr/lib (mkinitcpio has it); busybox `od -j` ignores the skip.

## Decky plugin (decky/)
- main.py: root backend, allowlisted actions; write actions = plan() (dry run shown in a modal)
  then apply() with EACSTEAM_CONFIRMED=1 (+ EACSTEAM_MOK_PASSWORD from a password field).
  On load: `repair --etc-only --apply` (never touches the ESP). Uses STATE/bin/eacsteam if
  installed, else the copy bundled in the plugin dir (eacsteam/).
- src/index.tsx: status, setup/continue, restart into EAC/SB/stock (one-shot), default entry,
  kernel select/add, readiness check, EAC service status/start, repair/uninstall.
- Build: `cd decky && pnpm install && pnpm run build` (tsc --noEmit clean).
- TODO: package script (zip with dist/, main.py, plugin.json, package.json, eacsteam/ copy),
  Epic launcher section + Steam shortcuts (SteamClient.Apps.AddShortcut), self-update.

## Epic launcher (lib/eacsteam/epic.py) — tested in container
- `eacsteam epic install|update|uninstall [--apply]`, `epic status --json` (includes Steam shortcut specs).
- Real download of EGL AppImage from Epic's URL works; validated as ELF + AppImage type 2 magic.
- Files in the user's home, owned by them; wrapper sets TMPDIR in ~/.cache (same fs as AppImage for
  the self-updater) and APPIMAGE_EXTRACT_AND_RUN=1 without FUSE; .desktop registers
  x-scheme-handler/com.epicgames.launcher (xdg-mime via runuser — use absolute path, /usr/sbin).
- Fortnite URI: com.epicgames.launcher://apps/fn%3A4fe75bbc5a674f4f9b356b5c90567da5%3AFortnite?action=launch&silent=true
- First EAC install must happen on the EAC entry (writable overlays) in Desktop Mode (pkexec needs a
  polkit agent and a deck password).
- Plugin adds Steam shortcuts with SteamClient.Apps.AddShortcut (ids remembered in localStorage).

## Self-update (lib/eacsteam/selfupdate.py) — tested in container
- `self-update [--check] [--channel stable|master] [--rollback] [--apply]`. stable = latest GitHub
  release (none published yet → friendly error); master = tip of master.
- New code must pass `--version` before `current` switches; units re-rendered in-process (calling
  `eacsteam repair` as a subprocess deadlocked on our own lock — found in testing).
- Plugin's "Undo last update" runs the bundled tool, so an update to code lacking a command can
  still be rolled back (that exact skew happened in testing).
- Plugin zip: scripts/package-decky.sh → build/eacsteam-<ver>-decky.zip (attach to GitHub releases
  as *decky.zip so self-update finds it).
- EAC unit persistence: EAC's enable symlink lives in /etc (*.wants), not on the keep list, so an
  update could silently disable EAC. `mounts.manage_added_units` remembers enabled units in
  state.json (eac_units_enabled) and re-enables + starts them on the next EAC boot.
- tests/test_mounts.py (root + overlayfs; skips otherwise): writable overlay only ADDS (shadowing
  file quarantined, SteamOS file stays visible), modules overlay shows vendor + Valve trees, ro.

## Easy Anti-Cheat install (lib/eacsteam/eac.py) — maintainer asked for it built in, not a pointer
- CURRENT (2026-12-13): default is Epic's standalone setup (`eac install`); the polkit-window
  route below is `eac install --via-launcher` (legacy, kept until standalone is proven).
- EGL binary strings: `child_launch::anti_cheat_bootstrapper`, `EasyAntiCheatSettings.json`,
  `Launch.AntiCheatBootstrapper`, `Launch.ElevationDeclined`, "with pkexec" → EAC installs at first
  game launch via pkexec. Game Mode has no polkit agent; deck often has no password.
- `eac install`: EAC entry only → self-expiring polkit rule (Date.now() < expiry, plus systemd-run
  timer rm) → launch Fortnite (CLI: systemd-run --user -M deck@; plugin: SteamClient.Apps.RunGame on
  the shortcut, gameid = (appid<<32)|0x02000000) → `eac wait` watcher closes window when an EAC unit
  appears in the overlay upper, enables/starts it. Tested: rule JS runs in node (allows; expired →
  undefined), unit detection, watcher closes window + enables.
- Wizard step 7 now installs EGL + EAC itself. `eac-service` command replaced by `eac status|install|cancel|start`.
