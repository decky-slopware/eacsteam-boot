# eacsteam — notes for Claude sessions

Read `docs/dev-notes.md` first: it holds the hard-won facts (pinned hashes, kernel configs,
SteamOS layout, EGL details, verified/unverified items, progress log). Keep it updated
as you work: context compaction loses most details, and the repo is the only memory.

## What this is
Second, Secure-Boot-compliant boot entry for stock SteamOS 3.x on an ROG Ally X so
EAC Linux v2 games (Fortnite) work. Stock SteamOS entry must keep booting. One Python
tool (`bin/eacsteam`, `lib/eacsteam/`) + systemd units + (later) a Decky plugin.

## Hard rules (from the maintainer)
- Anything writing ESP / EFI vars / SB or MOK state / firmware: print exactly what it
  will do and stop for confirmation. Dry-run by default (`--apply` to execute).
- Back up the ESP before the first write. Never touch Valve's boot files.
- Firmware entry is appended to BootOrder, never first, never default.
- Must work with SteamOS read-only ON (no `steamos-readonly disable`).
- Must survive / self-heal across SteamOS A/B updates and across eacsteam's own updates
  (no re-enrolling). /etc files are listed in `/etc/atomic-update.conf.d/eacsteam.conf`.
- Never leave the UEFI key store broken: db -> verify -> KEK -> verify -> PK last.
- Installing must not break boot with Secure Boot OFF.
- Foolproof guided wizard; note unknowns instead of guessing.
- Commit and push as you go (branch `master`, remote griffi-gh/eacsteam-boot).
- Python/Bash only, no exotic deps (SteamOS userland).
- Priority: core features per plan first, then Decky plugin, Epic launcher/Fortnite
  setup + Steam shortcuts, EAC service management, self-update.

## Testing
Maintainer offered SSH to a machine with KVM for VM tests — ask them when TCG is too slow.
