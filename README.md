# eacsteam

A second boot entry for **stock SteamOS 3.x** (made for the ROG Ally X) that starts the
*same* SteamOS install on a signed kernel with Secure Boot. Easy Anti-Cheat's Linux v2
checks, used by Fortnite for example, then pass. Your normal SteamOS entry keeps working.

> Status: early. Unit-tested, and the whole Secure Boot chain is VM-tested (QEMU + OVMF + swtpm,
> with the real Fedora shim/grub and the real Bazzite and CachyOS kernels). It has **not yet been
> tested on a real Ally X**. Read the safety notes below before you start.

## What it does

```
firmware ──► SteamOS (stock entry, untouched)
        └──► "SteamOS EAC": Fedora shim (Microsoft-signed) ► Fedora grub (signed by Fedora)
                 ► menu in EFI/eacsteam/ ► signed kernel (Bazzite or CachyOS EAC) + SteamOS's own initramfs
                 ► the same SteamOS root filesystem, the A/B image SteamOS has selected
```

* **Same SteamOS.** The EAC entry boots the A/B image that SteamOS itself selected, with
  SteamOS's own initramfs and arguments. Only the kernel is swapped, and a few EAC
  requirements are added (`lockdown=integrity`, kexec off, BPF LSM, IOMMU passthrough off).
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
  boot entry, placed *last* in the boot order.
* **Secure Boot entry for the Valve kernel.** It boots a copy of Valve's kernel signed with
  *your own* key, so you can run stock SteamOS with Secure Boot on. Off by default (it puts a new
  ~15 MB signed copy on the ESP after every SteamOS update): set `SB_ENTRY=yes` in
  `/home/.eacsteam/eacsteam.conf` to turn it on.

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

## Quick start

```bash
git clone https://github.com/decky-slopware/eacsteam-boot ~/eacsteam-boot
```

```bash
sudo ~/eacsteam-boot/bin/eacsteam setup
```

That first run is a **dry run**: it only prints what it would do. When you're happy:

```bash
sudo ~/eacsteam-boot/bin/eacsteam setup --apply
```

One run does everything that doesn't need a reboot: boot files and boot entry, the Epic Games
Launcher, Easy Anti-Cheat's service, and the kernel vendor's key request (you choose a one-time
password). Then it offers **one reboot, into the BIOS**:

1. Turn **Secure Boot** on, save and exit. The Ally starts SteamOS EAC.
2. A blue screen asks you to confirm the key (plug in a USB keyboard for the password).
3. On SteamOS EAC, eacsteam checks Epic's requirements by itself (`eacsteam status` shows it).
4. **Desktop Mode** → start Epic Games Launcher → sign in → install Fortnite and add it to Steam.
5. Back to **Game Mode** and play.

Running `setup --apply` again is always safe: it picks up wherever things are.

### Manual steps the wizard walks you through

1. **TPM on**: BIOS → Advanced → Trusted Computing → Security Device Support: Enabled (on by default on the Ally X).
2. **MOK (Bazzite kernel only)**: after a reboot, a blue *Shim UEFI key management* screen appears
   once. Choose Enroll MOK → Continue → Yes, type the password you chose, then Reboot.
3. **Keys** (`SB_KEYS` in `/home/.eacsteam/eacsteam.conf`, default `auto`):
   * **factory** (chosen automatically when it works): the firmware's own keys already trust
     Microsoft's UEFI CA, which signs Fedora's shim, so nothing is enrolled. The catch: with Secure
     Boot on, stock SteamOS won't start, so you turn Secure Boot off in the BIOS to go back to stock.
     The ROG Ally X's factory db has Microsoft's UEFI CA 2011 and 2023.
   * **owner**: power off, then hold **Volume Down + Power** to open the BIOS. Go to Advanced mode →
     Security → Secure Boot → Key Management → *Clear Secure Boot keys*, keeping Secure Boot itself
     off, then save. SteamOS boots as normal; run the wizard again and it enrolls Microsoft's keys plus
     yours. Valve's kernel then gets signed, so you switch normal/EAC from eacsteam's menu with Secure
     Boot always on. You can move from factory to owner later: set `SB_KEYS=owner`, run the wizard.
4. **Secure Boot on**: in the same BIOS menu, set Secure Boot to Enabled, then boot "SteamOS EAC".

## Everyday use

```bash
eacsteam status                        # what's installed, how this boot started
eacsteam check                         # Epic's EAC requirements, one by one
sudo eacsteam boot eac --reboot        # boot the EAC entry once
sudo eacsteam boot sb --reboot         # Valve kernel with Secure Boot, once
sudo eacsteam boot stock --reboot      # stock SteamOS (only with Secure Boot off)
eacsteam kernels list
sudo eacsteam kernels add cachyos-eac-7.3.7-3 --apply
sudo eacsteam kernels select cachyos-eac-7.3.7-3 --apply
sudo eacsteam repair --apply           # put back anything missing
```

Every command that changes something is a dry run unless you pass `--apply`. Add `--json`
for machine-readable output; the Decky plugin uses this.

## Decky plugin

Build the zip with `scripts/package-decky.sh` (or take it from a release). It works on the
device too: without pnpm it packages the committed `decky/dist/index.js`. Then in Decky:
Settings → General → Developer mode on, then Developer → *Install Plugin from ZIP File*. The plugin lets you:

* restart into the **EAC entry**, the **Valve kernel with Secure Boot**, or **stock SteamOS**, once
* run and continue the guided setup; every change is shown as a dry run first, and you confirm it
* switch or add EAC kernels, and see anti-cheat readiness and the EAC service status
* install the **Epic Games Launcher**, then **add it and Fortnite to Steam**
* check for updates, update, and undo the last update

## Epic Games Launcher, Easy Anti-Cheat and Fortnite

All built in. The setup wizard's last step does it, or the Decky plugin's buttons, or:

```bash
sudo eacsteam epic install --apply     # Epic's official AppImage, wrapper, launcher links
sudo eacsteam eac install --apply      # Easy Anti-Cheat's service (Epic's standalone setup)
```

`eac install` runs Epic's documented standalone service setup
(`easyanticheat_eos_setup install standalone`): the service for every game, no launcher or game
needed (and the only way when the launcher is a Flatpak). On SteamOS the setup builds a
systemd-sysext image in `/var/lib/extensions`, so it doesn't need a writable `/usr`. The service
is socket-activated: it only runs while a protected game does. `eac uninstall` reverts it. The
old route (the launcher's bootstrapper during a 15-minute polkit window) is `--via-launcher`.
You only
sign in to Epic and install Fortnite yourself. Sign in once from **Desktop Mode**: the launcher
signs in through a web browser, which Game Mode doesn't have. It remembers you afterwards. The plugin also adds the launcher and Fortnite
to your Steam library.

## Updating eacsteam

```bash
sudo eacsteam self-update --apply             # latest release
sudo eacsteam self-update --channel master --apply
sudo eacsteam self-update --rollback --apply
```

Updates replace only eacsteam's code. Keys, enrolled certificates, kernels and settings stay as
they are, so you never have to enroll anything again.

## Safety

* **Secure Boot off ⇒ everything boots as before.** Installing eacsteam changes nothing about
  how stock SteamOS starts.
* **Key enrolment cannot brick the key store.** The steps run in order: db, check, KEK, check,
  then PK last. That last step ends Setup Mode, and the wizard asks you to type `yes` first. If
  anything fails before the PK step, the firmware stays in Setup Mode, where everything boots.
  Microsoft's CAs always stay in db, because GPU option ROMs and Windows need them. eacsteam never
  overrides sbctl's option-ROM safety check. Your variables are backed up to
  `/home/.eacsteam/backup/` first.
* **Way back**: BIOS → Secure Boot → *Restore factory keys* returns to ASUS's keys. Secure Boot
  off returns to stock SteamOS.
* **ESP backup**: the whole ESP is saved to `/home/.eacsteam/backup/esp-*.tar` before the first
  write.
* **With Secure Boot on, the stock "SteamOS" entry won't start** (Valve's loader isn't signed).
  Use the "Secure Boot" entry in eacsteam's menu, or turn Secure Boot off.

## Uninstall

```bash
sudo eacsteam uninstall --apply            # boot entry, ESP folder, units
sudo eacsteam uninstall --apply --purge    # also kernels and code (keys/backups kept)
```

Enrolled keys stay enrolled. To return to ASUS's defaults, choose *Restore factory keys* in the
BIOS. To remove Universal Blue's MOK, use `mokutil --delete` or MokManager.

## Test checklist (on the device)

- [ ] `scripts/recon.sh` output attached to `docs/recon.md`
- [ ] `setup` dry run lists only the expected changes
- [ ] After install with SB **off**: the stock entry boots, the EAC entry boots, and `eacsteam check` explains what's missing
- [ ] MOK screen appears; after enrolment, `mokutil --list-enrolled` (or `eacsteam sb status`) shows ublue
- [ ] Enrolment: db, KEK and PK each verified; `eacsteam sb status` shows Setup Mode off
- [ ] SB on: the EAC entry boots, `eacsteam check` is all ✓ or explained !, Wi-Fi, audio, controls, sleep and TDP work
- [ ] SB on: the Secure Boot (Valve kernel) entry boots
- [ ] `eacsteam boot eac|sb` one-shot works and the next boot returns to the default
- [ ] SteamOS update (A→B): the menu follows the new image without manual steps; stock still boots
- [ ] `/etc/systemd/system/eacsteam-*` survive the update
- [ ] Epic launcher installs EAC; Fortnite starts and gets past the anti-cheat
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
