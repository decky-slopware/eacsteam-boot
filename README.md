# eacsteam

A second boot entry for **stock SteamOS 3.x** (made for the ROG Ally X) that starts the
*same* SteamOS install on a signed kernel with Secure Boot. Easy Anti-Cheat's Linux v2
checks, used by Fortnite for example, then pass. Your normal SteamOS entry keeps working.

## Status

Early, but **Fortnite works**. On a ROG Ally X with stock SteamOS:

* **Works:** Fortnite starts and plays with Easy Anti-Cheat. The EAC entry boots Bazzite's kernel
  with Secure Boot on (factory keys plus Universal Blue's MOK), and `eacsteam check` passes all 12
  of Epic's published requirements. Game Mode comes up in about the time stock takes, with the
  gamepad (InputPlumber), Wi-Fi, zram and TDP control working. Easy Anti-Cheat's service installs
  through Epic's standalone setup.
* **Not tried on the device yet:** the one-pass setup and the Decky plugin end to end on a fresh
  install, sleep and wake, owner keys (the Valve-kernel Secure Boot entry), a SteamOS update
  while installed.
* **Not for the Steam Deck** (see below).

Unit tests cover the logic; the Secure Boot chain is also tested in QEMU + OVMF + swtpm with the
real Fedora shim/grub and the real Bazzite and CachyOS kernels. Read the safety notes before you
start.

## What it does

```
firmware ──► SteamOS (stock entry, untouched)
        └──► "SteamOS + EAC": Fedora shim (Microsoft-signed) ► Fedora grub (signed by Fedora)
                 ► menu in EFI/eacsteam/ ► signed kernel (Bazzite or CachyOS EAC) + SteamOS's own initramfs
                 ► the same SteamOS root filesystem, the A/B image SteamOS has selected
```

* **Same SteamOS.** The EAC entry boots the A/B image that SteamOS itself selected, with
  SteamOS's own initramfs and arguments. Only the kernel is swapped, and EAC's requirements are
  added (`lockdown=integrity`, `module.sig_enforce=1`, kexec off, BPF LSM,
  `iommu.passthrough=0 intel_iommu=on`). The kernel's modules are laid over `/usr/lib/modules`
  for that boot only.
* **Follows SteamOS updates.** After an update, a systemd path unit and timer regenerate the
  menu for the newly selected image: the only file eacsteam rewrites on its own is that small
  menu (`EFI/eacsteam/menu.cfg` on the ESP).
* **Read-only stays on.** No `steamos-readonly disable`. eacsteam's code, keys and downloads live
  in `/home/.eacsteam`; what grub must read (kernel, add-on, menu) is copied to `EFI/eacsteam/` on
  the ESP, because SteamOS's casefold `/home` can't be read by grub. Its few files in `/etc` are on SteamOS's keep list
  (`/etc/atomic-update.conf.d/eacsteam.conf`), so updates keep them, and each boot repairs them
  if they go missing anyway.
* **Never touches Valve's files.** steamcl, efi-A/B, the root filesystems and SteamOS's boot
  entry stay as they are. eacsteam adds one folder on the ESP (`EFI/eacsteam/`) and one firmware
  boot entry, placed *last* in the boot order. It moves to the front only if you make it the
  default (`sudo eacsteam default eac --apply`, or "Starts by default" in the plugin);
  `default stock` puts SteamOS first again.
* **Optional: your own Secure Boot keys.** With the factory keys, stock SteamOS needs Secure Boot
  off. With your own keys, eacsteam signs a copy of Valve's kernel after every SteamOS update and
  adds "SteamOS (Secure Boot)", so you switch from the plugin with Secure Boot
  always on (`sudo eacsteam keys own --apply`, or the plugin's Advanced section).

### Kernels

| | Bazzite (default) | CachyOS EAC |
|---|---|---|
| Ally X drivers (hid-asus-ally, asus-armoury) | yes | no |
| Trust | Universal Blue's MOK (one blue screen after a reboot) | CachyOS EAC CA in db |
| Lockdown | needs `lockdown=integrity` (eacsteam adds it) | forced |
| On Epic's tested list | Bazzite tested | CachyOS tested |

> **Not for the Steam Deck.** Its firmware only half supports Secure Boot, and the MOK key
> step can leave SteamOS unable to start. `setup` refuses to run on one. eacsteam is tested on a
> ROG Ally X.

## Install

On the device, in Konsole (Desktop Mode) or over SSH, as `deck`:

```bash
curl -fsSL https://github.com/decky-slopware/eacsteam-boot/releases/latest/download/install.sh | bash
```

It downloads the latest release, installs the Decky plugin if you have Decky, and offers to start
the setup. You can do the rest from the plugin (Quick Access → eacsteam): it shows the one next
step, every change as a dry run first, and live progress. Or from a terminal:

```bash
sudo ~/.local/share/eacsteam-installer/<version>/bin/eacsteam setup           # dry run
sudo ~/.local/share/eacsteam-installer/<version>/bin/eacsteam setup --apply
```

Your user needs a password for sudo (`passwd` if you never set one).

One setup run does everything that doesn't need a reboot: boot files and boot entry, the Epic
Games Launcher, Easy Anti-Cheat's service, and the kernel vendor's key request (you choose a
one-time password). Then **one reboot, into the BIOS**:

1. Turn **Secure Boot** on, save and exit. The Ally starts SteamOS + EAC.
2. A blue screen asks you to confirm the key. It has no on-screen keyboard: plug in a USB keyboard.
3. On SteamOS + EAC, eacsteam checks Epic's requirements by itself.
4. **Desktop Mode**: start Epic Games Launcher, sign in (it needs a browser, which Game Mode
   doesn't have), install Fortnite.
5. Back to **Game Mode**: Play Fortnite from the plugin or your library.

Running setup again is always safe: it picks up wherever things are.

### Manual steps the wizard walks you through

1. **TPM on**: BIOS → Advanced → Trusted Computing → Security Device Support: Enabled (on by default on the Ally X).
2. **MOK (Bazzite kernel only)**: after a reboot, a blue *Shim UEFI key management* screen appears
   once. Choose Enroll MOK → Continue → Yes, type the password you chose, then Reboot.
3. **Keys** (`SB_KEYS` in `/home/.eacsteam/eacsteam.conf`, default `auto`):
   * **factory** (chosen automatically when it works): the firmware's own keys already trust
     Microsoft's UEFI CA, which signs Fedora's shim, so nothing is enrolled. The catch: with Secure
     Boot on, stock SteamOS won't start, so you turn Secure Boot off in the BIOS to go back to stock.
     The ROG Ally X's factory db has Microsoft's UEFI CA 2011 and 2023.
   * **owner** (`sb use-own-keys`): the wizard backs up the key store and restarts into the BIOS,
     where you *Clear Secure Boot keys* once. Back in SteamOS it enrolls Microsoft's keys, ASUS's own
     certs and yours (db, KEK, PK last) and restores the revocation list (dbx). Valve's kernel then
     gets signed, so you switch normal/EAC from eacsteam's menu with Secure Boot always on.
4. **Secure Boot on**: in the same BIOS menu, set Secure Boot to Enabled, then boot "SteamOS + EAC".

## Entries

* **SteamOS + EAC**: SteamOS on Bazzite's signed kernel, Secure Boot on. Anti-cheat games run here.
* **SteamOS (Secure Boot)**: SteamOS on Valve's kernel, signed with your own key. Only with own keys.
* **SteamOS**: Valve's own boot entry. Needs Secure Boot off.

All three are the same install: same games, saves and settings.

## Everyday use

```bash
eacsteam status                         # what's installed, how this boot started, what's next
eacsteam check                          # Epic's anti-cheat requirements on this boot
sudo eacsteam restart eac               # restart into SteamOS + EAC, once
sudo eacsteam restart secure            # SteamOS (Secure Boot), own keys only
sudo eacsteam restart steamos           # SteamOS via Valve's own entry (Secure Boot off)
sudo eacsteam default eac --apply       # what starts on power-on (eac, secure or steamos)
eacsteam kernel list
sudo eacsteam kernel add cachyos-eac-7.3.7-3 --apply
sudo eacsteam kernel use cachyos-eac-7.3.7-3 --apply
sudo eacsteam keys own --apply          # switch to your own Secure Boot keys
sudo eacsteam anticheat install --apply # Easy Anti-Cheat's service
sudo eacsteam launcher install --apply  # Epic Games Launcher
sudo eacsteam repair --apply            # put back anything missing
```

Old command names (`boot`, `sb`, `eac`, `epic`, `kernels`, `self-update`) still work.

Every command that changes something is a dry run unless you pass `--apply`. Add `--json`
for machine-readable output; the Decky plugin uses this.

## Decky plugin

The installer sets it up; the zip is also on every release (Decky: Settings → Developer → *Install
Plugin from ZIP File*), or build it with `scripts/package-decky.sh` (needs node). It covers
everything the CLI does:

* the **next step** of setup, as one button: set up, restart into the BIOS, restart into SteamOS
  EAC, sign in to Epic, play
* every change shown as a **dry run first**, then run with **live output**
* **restart into** SteamOS + EAC, SteamOS (Secure Boot) or SteamOS; "Restart and play"
  starts Fortnite by itself once SteamOS + EAC is up
* Epic's anti-cheat **checks** for the current boot
* advanced: EAC kernels, your own Secure Boot keys, key backups, the EAC service, updates (the boot
  files are refreshed right after), undo, removal

## Epic Games Launcher, Easy Anti-Cheat and Fortnite

All built in. The setup wizard's last step does it, or the Decky plugin's buttons, or:

```bash
sudo eacsteam launcher install --apply     # Epic's official AppImage, wrapper, launcher links
sudo eacsteam anticheat install --apply      # Easy Anti-Cheat's service (Epic's standalone setup)
```

`eac install` runs Epic's documented standalone service setup
(`easyanticheat_eos_setup install standalone`): the service for every game, no launcher or game
needed (and the only way when the launcher is a Flatpak). On SteamOS the setup builds a
systemd-sysext image in `/var/lib/extensions`, so it doesn't need a writable `/usr`. The service
is socket-activated: it only runs while a protected game does. `eac uninstall` reverts it.

You only sign in to Epic and install Fortnite yourself. Sign in once from **Desktop Mode**: the
launcher signs in through a web browser, which Game Mode doesn't have. It remembers you afterwards
(eacsteam starts KWallet for it in Game Mode). The plugin also adds the launcher and Fortnite to
your Steam library.

## Updating eacsteam

```bash
sudo eacsteam update --apply             # latest release
sudo eacsteam update --channel master --apply
sudo eacsteam update --undo --apply
```

Updates replace only eacsteam's code. Keys, enrolled certificates, kernels and settings stay as
they are, so you never have to enroll anything again. After an update, eacsteam refreshes its boot
files with the new code (a dry run shows what changes); the plugin offers this by itself when it
notices a new version.

## Safety

* **Secure Boot off ⇒ everything boots as before.** Installing eacsteam changes nothing about
  how stock SteamOS starts.
* **Key enrolment cannot brick the key store.** The steps run in order: db, check, KEK, check,
  then PK last. That last step ends Setup Mode, and the wizard asks you to type `yes` first. If
  anything fails before the PK step, the firmware stays in Setup Mode, where everything boots.
  Microsoft's CAs always stay in db, because GPU option ROMs and Windows need them. eacsteam never
  overrides sbctl's option-ROM safety check. Your Secure Boot variables are backed up to
  `/home/.eacsteam/backup/` on every setup run where they changed.
* **Way back**: BIOS → Secure Boot → *Restore factory keys* returns to ASUS's keys. Secure Boot
  off returns to stock SteamOS.
* **ESP backup**: the whole ESP is saved to `/home/.eacsteam/backup/esp-*.tar` before the first
  write.
* **With Secure Boot on, the stock "SteamOS" entry won't start** (Valve's loader isn't signed).
  Turn Secure Boot off, or use your own keys for "SteamOS (Secure Boot)".
* **Not for the Steam Deck.** Its firmware only half supports Secure Boot and the MOK step can
  leave SteamOS unable to start; setup and the installer refuse to run there.

## Uninstall

```bash
sudo eacsteam uninstall --apply            # boot entry, ESP folder, units
sudo eacsteam uninstall --everything --apply    # also kernels and code (keys/backups kept)
```

Enrolled keys stay enrolled. To return to ASUS's defaults, choose *Restore factory keys* in the
BIOS. To remove Universal Blue's MOK, use `mokutil --delete` or MokManager.

## Test checklist (on the device)

- [x] `setup` dry run lists only the expected changes
- [x] After install with SB **off**: the stock entry boots, the EAC entry boots, `eacsteam check` explains what's missing
- [x] MOK screen appears; after enrolment `eacsteam check` shows the ublue key
- [x] SB on (factory keys): the EAC entry boots, `eacsteam check` passes 12/12
- [x] Game Mode on the EAC entry: gamepad, Wi-Fi, TDP
- [x] Easy Anti-Cheat's service installs (standalone, sysext)
- [x] Fortnite gets past the anti-cheat and plays
- [ ] Sleep and wake, audio, brightness on the EAC entry
- [ ] One-pass setup and the Decky plugin, end to end on a fresh install
- [ ] Owner keys: enrolment verified, ASUS certs and dbx kept, Valve-kernel entry boots
- [ ] `eacsteam restart eac --later|sb` one-shot works and the next boot returns to the default
- [ ] SteamOS update (A→B): the menu follows the new image; EAC's sysext image survives; stock still boots
- [ ] `uninstall --apply` leaves the stock boot exactly as before

## Docs

* `docs/design.md`: how it works, kernel comparison, key model, unknowns
* `docs/recon.md`: what eacsteam assumes about SteamOS, and how to check it
* `docs/dev-notes.md`: technical notes, pins, decisions, open questions
* `tests/`: unit tests and the QEMU/OVMF/swtpm boot test

## Credits

Ported from [samos667/eacnix](https://github.com/samos667/eacnix) (NixOS). Epic launcher notes
from [rorupuntou/nixos-epic-eac](https://github.com/rorupuntou/nixos-epic-eac). Kernels by
Universal Blue/Bazzite and CachyOS; shim and grub by Fedora.

## License

[Unlicense](LICENSE): public domain.
