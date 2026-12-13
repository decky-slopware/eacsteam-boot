#!/bin/bash
# eacsteam recon: READ-ONLY survey of a SteamOS machine. Changes nothing.
# Run:   sudo ./scripts/recon.sh > recon.txt 2>&1
# Then share recon.txt (no secrets or serial numbers are collected; efi-A/B are mounted read-only briefly).
set -u
export LC_ALL=C
sec() { printf '\n===== %s =====\n' "$*"; }
try() { printf '$ %s\n' "$*"; "$@" 2>&1 || printf '(exit %s)\n' "$?"; }
have() { command -v "$1" >/dev/null 2>&1; }

[ "$(id -u)" = 0 ] || echo "note: not root; some sections will be incomplete (run with sudo)"

sec "system"
try cat /etc/os-release
try uname -a
try cat /proc/cmdline
for f in sys_vendor product_name product_version board_name bios_version bios_date chassis_type; do
  printf '%s: %s\n' "$f" "$(cat /sys/class/dmi/id/$f 2>/dev/null)"
done
have steamos-readonly && try steamos-readonly status
try systemctl --version

sec "SteamOS images"
have steamos-bootconf && { try steamos-bootconf this-image; try steamos-bootconf selected-image; try steamos-bootconf list-images; }
try ls -l /dev/disk/by-partsets/ /dev/disk/by-partlabel/
try cat /etc/atomic-update.conf.d/*.conf
try cat /usr/lib/rauc/atomic-update-keep.conf
try ls -la /etc/atomic-update.conf.d/

sec "disks and mounts"
try lsblk -o NAME,SIZE,FSTYPE,PARTLABEL,PARTTYPE,LABEL,UUID,PARTUUID,MOUNTPOINTS
try findmnt -o TARGET,SOURCE,FSTYPE,OPTIONS
try df -h /esp /efi /boot/efi /home /usr /etc /var /usr/local

sec "ESP and efi-A/B contents"
for m in /esp /efi /boot/efi; do
  ls "$m" >/dev/null 2>&1   # trigger systemd automounts
  mountpoint -q "$m" 2>/dev/null && try find "$m" -maxdepth 4 -printf '%M %10s %p\n'
done
for slot in A B; do
  dev=/dev/disk/by-partlabel/efi-$slot
  [ -e "$dev" ] || continue
  echo "== efi-$slot =="
  # Reuse an existing (auto)mount: a second ro mount of a rw-mounted vfat is refused.
  mnt=$(findmnt -nro TARGET --source "$(readlink -f "$dev")" 2>/dev/null | head -1)
  tmp=""
  if [ -z "$mnt" ]; then
    tmp=$(mktemp -d)
    if mount -o ro,nodev,nosuid,noexec "$dev" "$tmp" 2>/dev/null; then mnt=$tmp; else echo "(can't mount $dev read-only)"; fi
  fi
  if [ -n "$mnt" ]; then
    try find "$mnt" -maxdepth 4 -printf '%M %10s %p\n'
    for c in "$mnt"/EFI/steamos/grub.cfg "$mnt"/EFI/SteamOS/grub.cfg; do [ -f "$c" ] && { try cat "$c"; break; }; done
    g="$mnt/EFI/steamos/grubx64.efi"
    if [ -f "$g" ]; then
      echo "-- Valve grub: signatures / sections / shim_lock --"
      have sbverify && try sbverify --list "$g"
      have objdump && try objdump -h "$g"
      strings -n 6 "$g" | grep -iE 'shim_lock|verify|prefix|^/EFI|lockdown|steamenv' | sort -u | head -40
    fi
  fi
  if [ -n "$tmp" ]; then
    [ "$mnt" = "$tmp" ] && umount "$tmp"
    rmdir "$tmp"
  fi
done

sec "boot entries"
have efibootmgr && try efibootmgr -v

sec "Secure Boot / MOK / TPM"
for v in SecureBoot SetupMode AuditMode DeployedMode; do
  f=$(ls /sys/firmware/efi/efivars/$v-* 2>/dev/null | head -1)
  [ -n "$f" ] && printf '%s: %s\n' "$v" "$(od -An -tx1 -j4 "$f" | tr -d ' \n')"
done
try ls /sys/firmware/efi/efivars/ 2>/dev/null | grep -E '^(PK|KEK|db|dbx|PKDefault|KEKDefault|dbDefault|dbxDefault|Mok)'
have mokutil && { try mokutil --sb-state; try mokutil --list-enrolled --short; }
have sbctl && try sbctl status
try ls -l /dev/tpm* /sys/class/tpm/
try cat /sys/class/tpm/tpm0/tpm_version_major
try ls -l /sys/kernel/security/tpm0/binary_bios_measurements
try cat /sys/kernel/security/lockdown
try cat /sys/kernel/security/lsm
try sysctl kernel.kexec_load_disabled

sec "IOMMU"
try ls /sys/class/iommu/
try sh -c 'dmesg | grep -iE "iommu|AMD-Vi|DMAR" | head -20'
try cat /sys/kernel/iommu_groups/0/type

sec "initramfs"
try ls -la /boot /usr/lib/modules
have mkinitcpio && try mkinitcpio --version
try ls /etc/mkinitcpio.conf /etc/mkinitcpio.conf.d /etc/mkinitcpio.d
try cat /etc/mkinitcpio.conf
for i in /boot/initramfs*.img; do [ -f "$i" ] && { try file "$i"; have lsinitcpio && lsinitcpio "$i" | grep -E 'hooks|modules-load|systemd|init$' | head -30; }; done

sec "writable paths EAC needs"
for d in /usr/local/bin /usr/lib/systemd/system /usr/local; do
  printf '%s: ' "$d"; findmnt -no SOURCE,FSTYPE,OPTIONS -T "$d"
  touch "$d/.eacsteam-probe" 2>/dev/null && { echo "  writable"; rm -f "$d/.eacsteam-probe"; } || echo "  read-only"
done
try ls -la /home/.steamos/offload/

sec "tools present"
for t in python3 bsdtar tar zstd xz depmod modinfo efibootmgr mokutil sbctl sbsign sbverify objdump \
         openssl pkexec zenity fusermount fusermount3 flatpak tpm2_pcrread systemd-cryptenroll; do
  printf '%-22s %s\n' "$t" "$(command -v $t || echo MISSING)"
done
try python3 --version
try ls /usr/lib/libfuse* /usr/lib/libcrypto* /usr/lib/libpcsclite*

sec "Decky / Steam"
try ls -la /home/deck/homebrew/plugins /home/deck/homebrew/services
try systemctl status plugin_loader --no-pager

echo; echo "recon done (nothing was changed)"
