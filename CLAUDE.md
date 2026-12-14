# eacsteam — notes for Claude sessions

Read `docs/dev-notes.md` first, starting with "Current status / handoff": it holds the hard-won facts (pinned hashes, kernel configs,
SteamOS layout, EGL details, verified/unverified items, progress log). Keep it updated
as you work: context compaction loses most details, and the repo is the only memory.

## What this is
Second, Secure-Boot-compliant boot entry for stock SteamOS 3.x on an ROG Ally X so
EAC Linux v2 games (Fortnite) work. Stock SteamOS entry must keep booting. One Python
tool (`bin/eacsteam`, `lib/eacsteam/`) + systemd units + (later) a Decky plugin.

## Hard rules (from the maintainer)
- Anything writing ESP / EFI vars / SB or MOK state / firmware: print exactly what it
  will do and stop for confirmation. Dry-run by default (`--apply` to execute).
  Exception (maintainer, against confirmation fatigue): picking a boot target or the default
  in the plugin (BootNext/BootOrder/grubenv, reversible) needs no extra dialog; the pick is
  the confirmation. Installs, kernels, keys, MOK, updates and removal keep the dry-run dialog.
- Back up the ESP before the first write. Never touch Valve's boot files.
- Firmware entry is appended to BootOrder. It only becomes first when the user explicitly
  picks it as the default (`eacsteam default eac|sb --apply`, plugin "Starts by default");
  nothing else ever reorders BootOrder, and `default stock` puts it back last.
- Must work with SteamOS read-only ON (no `steamos-readonly disable`).
- Must survive / self-heal across SteamOS A/B updates and across eacsteam's own updates
  (no re-enrolling). /etc files are listed in `/etc/atomic-update.conf.d/eacsteam.conf`.
- Never leave the UEFI key store broken: db -> verify -> KEK -> verify -> PK last.
- Installing must not break boot with Secure Boot OFF.
- Foolproof guided wizard; note unknowns instead of guessing.
- Commit and push as you go (branch `master`, remote decky-slopware/eacsteam-boot). Author and
  committer are the maintainer (local git config); Claude only in a `Co-Authored-By:` trailer.
- Python/Bash only, no exotic deps (SteamOS userland).
- Priority: core features per plan first, then Decky plugin, Epic launcher/Fortnite
  setup + Steam shortcuts, EAC service management, self-update.

## Layout
lib/eacsteam/: common, efi, steamos (slots + Valve grub.cfg), artifacts (pinned downloads), initrd
(add-on cpio), bootcfg (grub stub/menu, cmdlines), sync, mounts (EAC-boot overlays), secureboot,
mok, check, install (etc/ESP/boot entry, manifest), epic, selfupdate, cli. decky/: plugin.
units/: systemd templates. tests/: unit, mount (root), vm/run.py (QEMU SB boot test).

## Working with the device
The maintainer tests on a real ROG Ally X over SSH and pastes output. Never assume a device fact:
mark it UNKNOWN in dev-notes until seen. Facts seen on the device go into the progress log.
Keep personal details (names, real partition UUIDs, serials) out of the repo.

## Testing
`python3 -m unittest discover -s tests` · `python3 tests/vm/run.py --seed <dir with cached pkgs>`
(needs virt-fw-vars: `pip install virt-firmware`). Decky: `cd decky && pnpm i && npx tsc --noEmit && pnpm test && pnpm build`.
The panel's show/hide decisions live in `decky/src/view.ts` (pure) and are tested in
`decky/tests/view.test.ts` against real status snapshots (`tests/fixtures/status-*.json`).
Add a case there for every panel bug before fixing it.
Maintainer offered SSH to a machine with KVM for VM tests — ask them when TCG is too slow.
