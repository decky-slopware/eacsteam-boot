#!/bin/bash
# eacsteam installer: fetches the latest release, installs the Decky plugin if Decky is
# there, then starts the guided setup (a dry run first, nothing changes until you say so).
#
#   curl -fsSL https://github.com/decky-slopware/eacsteam-boot/releases/latest/download/install.sh | bash
set -euo pipefail

REPO="decky-slopware/eacsteam-boot"
DEST="$HOME/.local/share/eacsteam-installer"
PLUGINS="$HOME/homebrew/plugins"

say() { printf '%s\n' "$*"; }
ask() {  # ask "question" default(y|n)
    local a
    read -r -p "$1 [$( [ "$2" = y ] && echo Y/n || echo y/N )] " a </dev/tty || a=""
    a=${a:-$2}
    [[ $a =~ ^[Yy] ]]
}
die() { say "eacsteam: $*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run this as your normal user (deck), not root; it uses sudo where needed"
[ -r /dev/tty ] || die "needs a terminal (run it in Konsole or over SSH)"

vendor=$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null || true)
if [ "$vendor" = "Valve" ]; then
    say ""
    say "This is a Steam Deck. Its firmware only half supports Secure Boot, and the step that"
    say "makes the firmware trust the EAC kernel can leave SteamOS unable to start, with no easy"
    say "way back. eacsteam won't install here."
    exit 1
fi
. /etc/os-release 2>/dev/null || true
[ "${ID:-}" = "steamos" ] || say "Warning: this doesn't look like SteamOS (ID=${ID:-unknown}); eacsteam is made for SteamOS."

if ! sudo -n true 2>/dev/null; then
    if passwd --status "$USER" 2>/dev/null | awk '{exit !($2=="NP" || $2=="L")}'; then
        say "Your user has no password yet, and eacsteam needs sudo. Set one first:"
        say "    passwd"
        exit 1
    fi
    say "eacsteam needs sudo for the boot setup; enter your password:"
    sudo -v </dev/tty || die "sudo didn't work"
fi

say "Looking up the latest eacsteam release..."
json=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest") || die "couldn't reach GitHub"
read -r tag tarball zip < <(python3 -c '
import json, sys
r = json.load(sys.stdin)
z = [a["browser_download_url"] for a in r.get("assets", []) if a["name"].endswith("-decky.zip")]
print(r["tag_name"], r["tarball_url"], z[0] if z else "-")' <<<"$json")
say "Latest: $tag"

src="$DEST/$tag"
if [ ! -x "$src/bin/eacsteam" ]; then
    rm -rf "$src.tmp" && mkdir -p "$src.tmp"
    curl -fsSL "$tarball" | tar xz -C "$src.tmp" --strip-components=1 || die "download failed"
    rm -rf "$src" && mv "$src.tmp" "$src"
fi

if [ -d "$PLUGINS" ] && [ "$zip" != "-" ]; then
    say ""
    if ask "Decky is installed. Install (or update) the eacsteam plugin?" y; then
        tmp=$(mktemp -d)
        curl -fsSL "$zip" -o "$tmp/plugin.zip" || die "plugin download failed"
        sudo rm -rf "$PLUGINS/eacsteam"
        sudo python3 -m zipfile -e "$tmp/plugin.zip" "$PLUGINS/"
        rm -rf "$tmp"
        sudo systemctl restart plugin_loader.service 2>/dev/null || true
        say "Plugin installed: open the Quick Access menu (...) and pick eacsteam."
        say "You can do the whole setup from there instead of here."
    fi
fi

say ""
ask "Start the guided setup here now? (you'll see everything before anything changes)" y || {
    say "Later: sudo $src/bin/eacsteam setup   (or use the Decky plugin)"
    exit 0
}
sudo python3 "$src/bin/eacsteam" setup </dev/tty
say ""
ask "Apply this?" n || { say "Nothing was changed."; exit 0; }
sudo python3 "$src/bin/eacsteam" setup --apply </dev/tty
