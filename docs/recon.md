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
| Partitions esp, efi-A/B, rootfs-A/B, var-A/B, home with those partlabels | likely | SteamOS 3 images | disks and mounts | `steamos.partition()` falls back to by-partsets; adjust |
| Valve's grub.cfg lives on efi-X at `EFI/steamos/grub.cfg` and has no `search` | likely | SteamOS images | ESP and efi-A/B contents | `parse_grub_cfg` handles `search --fs-uuid/--label/--file`; fails closed otherwise |
| Valve's grub has no shim_lock and loads modules from disk | likely | SteamOS grub build | Valve grub strings | irrelevant: we never boot through it under SB |
| `/etc` is an overlay, and only paths on a keep list survive updates (3.6+) | likely | SteamOS 3.6 changelog, atomupd | SteamOS images (keep lists) | units would vanish after an update; `boot-done` repairs from /home anyway |
| Keep list accepts explicit paths only (globs unknown) | unknown | — | `cat /usr/lib/rauc/atomic-update-keep.conf` | we already list explicit paths |
| /home is ext4 and grub-readable (not LUKS/dm) | likely | default install | disks and mounts | `sync.home_location()` refuses; kernels would have to live on the ESP |
| ESP is 64 MiB with ~>10 MiB free | likely | default install | df | eacsteam needs ~5 MiB there (shim+mm+grub+stub) |
| Initramfs is mkinitcpio with the systemd hook (`rd.modules-load=` works) | unknown | — | initramfs | fallback: modules autoload through modules.alias in our add-on |
| /usr/local/bin is a bind to /home/.steamos/offload…; /usr/lib/systemd/system is read-only | likely | SteamOS layout | writable paths | the writable overlays cover both either way |
| Chassis type is a handheld (30–32) → IOMMU check exempt | likely | Ally X DMI | system | if not, IOMMU must be on with passthrough off (we already set `iommu.passthrough=0`) |
| TPM 2.0 present (fTPM), event log readable | likely | Ally X spec | Secure Boot / MOK / TPM | enable TPM in the BIOS |
| Firmware exposes PKDefault/dbDefault (factory restore works) | unknown | — | efivars list | enrolment asks for a strong extra confirmation |
| Firmware has option ROMs signed by Microsoft (sbctl warns) | unknown | — | `sbctl status` after fetch | we always keep Microsoft's CAs in db; never override sbctl's refusal |
| python3 present; bsdtar, depmod, efibootmgr present | likely | SteamOS userland | tools present | depmod/bsdtar are required; recon tells us |
| mokutil absent (or needs a libcrypto SteamOS doesn't ship) | likely | Arch packages | tools present | eacsteam writes MokNew/MokAuth itself |

## Recon results

_Not run on the device yet._ Paste the summary here (and update the table) after running it.
