#!/usr/bin/env bash
# Remove the frame's services, autostart entry and system tweaks.
# Keeps your photos (www/photos, www/archive), bot/.env and the checkout itself.
#   scripts/uninstall.sh [--dry-run]
set -euo pipefail

FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

if [ "$(id -u)" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
    echo "Run this as your normal user, without sudo." >&2
    exit 1
fi
if [ "$(id -u)" -eq 0 ]; then SUDO=(); FRAME_USER="$(stat -c %U "$FRAME_DIR")"; else SUDO=(sudo); FRAME_USER="$(id -un)"; fi
FRAME_HOME="$(getent passwd "$FRAME_USER" | cut -d: -f6)"

run() { if [ "$DRY_RUN" -eq 1 ]; then printf '[dry-run] %s\n' "$*"; else "$@"; fi; }
as_root() { run "${SUDO[@]}" "$@"; }

UNITS=(frame-display.timer frame-display.service frame-bot.service frame-web.service)
echo "==> Stopping and removing services"
for unit in "${UNITS[@]}"; do
    as_root systemctl disable --now "$unit" 2>/dev/null || true
    [ -f "/etc/systemd/system/$unit" ] && as_root rm -f "/etc/systemd/system/$unit"
done
as_root systemctl daemon-reload

echo "==> Turning the screen back on"
as_root "$FRAME_DIR/scripts/display.sh" on || true

echo "==> Removing the kiosk from labwc autostart"
AUTOSTART="$FRAME_HOME/.config/labwc/autostart"
if [ -f "$AUTOSTART" ] && grep -qF "$FRAME_DIR/system/kiosk.sh" "$AUTOSTART"; then
    run sed -i "\\#$FRAME_DIR/system/kiosk.sh#d" "$AUTOSTART"
    run sed -i 's/^# disabled by frame installer: //' "$AUTOSTART"
fi
run pkill -f "$FRAME_DIR/system/kiosk.sh" || true
run pkill -f "frame-kiosk" || true  # the kiosk's Chromium profile name

echo "==> Removing system tweaks"
for f in /etc/NetworkManager/conf.d/frame-wifi-powersave.conf \
         /etc/systemd/journald.conf.d/frame.conf \
         /etc/systemd/system.conf.d/frame-watchdog.conf; do
    [ -f "$f" ] && as_root rm -f "$f"
done
as_root systemctl daemon-reexec || true
as_root systemctl restart systemd-journald || true
for boot_cmdline in ${BOOT_CMDLINE:-/boot/firmware/cmdline.txt /boot/cmdline.txt}; do
    if [ -f "$boot_cmdline" ] && grep -q "vc4.force_hotplug=" "$boot_cmdline"; then
        tmp="$(mktemp)"
        env PYTHONPATH="$FRAME_DIR/bot" python3 -m frame.config cmdline --remove "$boot_cmdline" >"$tmp"
        as_root cp "$tmp" "$boot_cmdline"
        rm -f "$tmp"
        echo "Removed the HDMI setting from $boot_cmdline (takes effect after a reboot)."
    fi
done
for boot_config in /boot/firmware/config.txt /boot/config.txt; do
    if [ -f "$boot_config" ] && grep -q "BEGIN photo frame fan" "$boot_config"; then
        tmp="$(mktemp)"
        env PYTHONPATH="$FRAME_DIR/bot" python3 -m frame.config bootconfig --remove "$boot_config" >"$tmp"
        as_root cp "$tmp" "$boot_config"
        rm -f "$tmp"
        echo "Removed the fan setting from $boot_config (takes effect after a reboot)."
    fi
done

echo "==> Removing the Python virtualenv"
[ -d "$FRAME_DIR/.venv" ] && run rm -rf "$FRAME_DIR/.venv"

echo
echo "Uninstalled. Kept: $FRAME_DIR/www/photos, $FRAME_DIR/www/archive and $FRAME_DIR/bot/.env."
echo "Packages (wlopm, wlr-randr, uhubctl) were left installed. Reboot to return to the normal desktop."
