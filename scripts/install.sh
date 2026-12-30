#!/usr/bin/env bash
# Install or update the photo frame on Raspberry Pi OS (Trixie, labwc).
# Run as the normal desktop user, not with sudo; it calls sudo where needed.
# Idempotent: safe to re-run after `git pull` or after editing bot/.env.
#
#   scripts/install.sh                     install / update / apply bot/.env
#   scripts/install.sh --dry-run           print every action, change nothing
#   scripts/install.sh --render-units DIR  only render the systemd units into DIR
#   scripts/install.sh --no-apt            skip apt (offline re-run)
set -euo pipefail

FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRY_RUN=0
RENDER_DIR=""
SKIP_APT=0
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --render-units) RENDER_DIR="${2:?--render-units needs a directory}"; shift ;;
        --no-apt) SKIP_APT=1 ;;
        -h | --help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
    esac
    shift
done

APT_PACKAGES=(python3-venv wlopm wlr-randr uhubctl curl)
SERVICES=(frame-web.service frame-bot.service)
TIMER=frame-display.timer
UNIT_DIR=/etc/systemd/system
TODO=()

say() { printf '\n==> %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
dry() { [ "$DRY_RUN" -eq 1 ]; }
todo() { TODO+=("$*"); }

run() {
    if dry; then
        printf '    [dry-run] %s\n' "$*"
    else
        "$@"
    fi
}

# ---------------------------------------------------------------- who and where

if [ "$(id -u)" -eq 0 ] && [ "$DRY_RUN" -eq 0 ] && [ -z "$RENDER_DIR" ]; then
    echo "Run this as your normal user, without sudo (it uses sudo itself)." >&2
    exit 1
fi
if [ "$(id -u)" -eq 0 ]; then
    FRAME_USER="$(stat -c %U "$FRAME_DIR")"  # dry-run/render as root: use the checkout's owner
    SUDO=()
else
    FRAME_USER="$(id -un)"
    SUDO=(sudo)
fi
FRAME_UID="$(id -u "$FRAME_USER")"
FRAME_GROUP="$(id -gn "$FRAME_USER")"
FRAME_HOME="$(getent passwd "$FRAME_USER" | cut -d: -f6)"

as_root() { run "${SUDO[@]}" "$@"; }

if [ -x "$FRAME_DIR/.venv/bin/python" ]; then
    PY="$FRAME_DIR/.venv/bin/python"
else
    PY="$(command -v python3)"  # config.py is stdlib-only, so this works before the venv exists
fi
cfg() { env FRAME_DIR="$FRAME_DIR" PYTHONPATH="$FRAME_DIR/bot" "$PY" -m frame.config "$@"; }

# put_file DEST MODE OWNER < content   ->  returns 0 if it changed (or would change)
put_file() {
    local dest=$1 mode=$2 owner=$3 tmp
    tmp="$(mktemp)"
    cat >"$tmp"
    if [ -f "$dest" ] && cmp -s "$tmp" "$dest"; then
        rm -f "$tmp"
        note "unchanged: $dest"
        return 1
    fi
    if dry; then
        note "[dry-run] would write $dest (mode $mode, owner $owner):"
        sed 's/^/        | /' "$tmp"
        rm -f "$tmp"
        return 0
    fi
    if [ "$owner" = root ]; then
        "${SUDO[@]}" install -D -m "$mode" -o root -g root "$tmp" "$dest"
    else
        install -D -m "$mode" "$tmp" "$dest"
    fi
    rm -f "$tmp"
    note "wrote $dest"
    return 0
}

# ---------------------------------------------------------------- units

oncalendar_lines() {
    local quiet start end
    quiet="$(cfg get quiet_hours)"
    if [ -z "$quiet" ]; then
        echo "# QUIET_HOURS is off: only the boot-time check runs (it turns the screen on)."
        return
    fi
    start="${quiet%-*}"
    end="${quiet#*-}"
    printf 'OnCalendar=*-*-* %s:00\nOnCalendar=*-*-* %s:00\n' "$start" "$end"
}

render_unit() {  # render_unit TEMPLATE  -> stdout
    local cal
    cal="$(oncalendar_lines)"
    sed -e "s|@USER@|$FRAME_USER|g" -e "s|@GROUP@|$FRAME_GROUP|g" -e "s|@UID@|$FRAME_UID|g" \
        -e "s|@HOME@|$FRAME_HOME|g" -e "s|@FRAME_DIR@|$FRAME_DIR|g" "$1" |
        while IFS= read -r line; do
            if [ "$line" = "@ONCALENDAR@" ]; then printf '%s\n' "$cal"; else printf '%s\n' "$line"; fi
        done
}

ALL_UNITS=(frame-web.service frame-bot.service frame-display.service frame-display.timer)

if [ -n "$RENDER_DIR" ]; then
    mkdir -p "$RENDER_DIR"
    for unit in "${ALL_UNITS[@]}"; do
        render_unit "$FRAME_DIR/system/$unit.in" >"$RENDER_DIR/$unit"
    done
    echo "rendered ${#ALL_UNITS[@]} units into $RENDER_DIR"
    exit 0
fi

# ---------------------------------------------------------------- start

say "Photo frame installer$(dry && echo ' (dry run: nothing will change)')"
note "checkout: $FRAME_DIR"
note "user:     $FRAME_USER (uid $FRAME_UID, home $FRAME_HOME)"
if [ -r /etc/os-release ]; then
    # shellcheck source=/dev/null
    . /etc/os-release
    note "system:   ${PRETTY_NAME:-unknown}, $(uname -m)"
    if [ "${VERSION_CODENAME:-}" != trixie ] || [ "$(uname -m)" != aarch64 ]; then
        note "warning:  built for Raspberry Pi OS Trixie 64-bit; continuing anyway"
    fi
fi
if [ "$FRAME_DIR" != "$FRAME_HOME/frame" ]; then
    note "note:     the docs assume ~/frame; this checkout is elsewhere, which also works"
fi

# ---------------------------------------------------------------- packages

say "System packages"
missing=()
for pkg in "${APT_PACKAGES[@]}"; do
    status="$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)"
    [ "$status" = "install ok installed" ] || missing+=("$pkg")
done
if [ "$SKIP_APT" -eq 1 ]; then
    note "skipped (--no-apt)"
elif [ ${#missing[@]} -eq 0 ]; then
    note "already installed: ${APT_PACKAGES[*]}"
else
    note "installing: ${missing[*]}"
    as_root apt-get update
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
fi

# ---------------------------------------------------------------- folders and .env

say "Folders and settings"
for d in www/photos www/archive state; do
    if [ -d "$FRAME_DIR/$d" ]; then note "exists: $d/"; else run mkdir -p "$FRAME_DIR/$d"; fi
done
ENV_FILE="$FRAME_DIR/bot/.env"
if [ ! -f "$ENV_FILE" ]; then
    run cp "$FRAME_DIR/bot/.env.example" "$ENV_FILE"
    note "created bot/.env from bot/.env.example"
fi
run chmod 600 "$ENV_FILE"

# ---------------------------------------------------------------- python

say "Python environment"
VENV="$FRAME_DIR/.venv"
REQ="$FRAME_DIR/requirements.txt"
if [ -x "$VENV/bin/python" ]; then
    note "exists: .venv"
else
    run python3 -m venv "$VENV"
fi
req_hash="$(sha256sum "$REQ" | cut -d' ' -f1)"
if [ -f "$VENV/.requirements.sha256" ] && [ "$(cat "$VENV/.requirements.sha256")" = "$req_hash" ]; then
    note "requirements already installed"
else
    run "$VENV/bin/pip" install --disable-pip-version-check -q -r "$REQ"
    if dry; then note "[dry-run] would record the requirements hash"; else echo "$req_hash" >"$VENV/.requirements.sha256"; fi
fi
[ -x "$VENV/bin/python" ] && PY="$VENV/bin/python"

# ---------------------------------------------------------------- config for page and scripts

say "Page and script configuration (from bot/.env)"
if dry; then
    cfg render --dry-run | sed 's/^/    /'
else
    cfg render | sed 's/^/    /'
fi
token_set="$(cfg get bot_token)"
[ -n "$token_set" ] || todo "Put BOT_TOKEN (from @BotFather) in $ENV_FILE, then run scripts/install.sh again"
[ -n "$(cfg get allowed_ids)" ] || todo "ALLOWED_IDS is empty: have each family member message the bot, add the IDs it replies with, re-run install.sh"
[ -n "$(cfg get admin_ids)" ] || todo "ADMIN_IDS is empty: add your own ID to use /status, /pause and /resume"
[ "$(cfg get display_power)" != wlopm ] ||
    todo "Night mode is wlopm, which some screens never wake from. If yours is powered from the Pi's USB port, set DISPLAY_POWER=uhubctl in $ENV_FILE and run scripts/install.sh again (README section 7)"

# ---------------------------------------------------------------- time zone

say "Time zone"
want_tz="$(cfg get tz)"
have_tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
if [ -z "$have_tz" ]; then
    note "timedatectl unavailable; skipping (wanted $want_tz)"
elif [ "$have_tz" = "$want_tz" ]; then
    note "already $want_tz"
else
    as_root timedatectl set-timezone "$want_tz"
fi

# ---------------------------------------------------------------- systemd

say "systemd units"
units_changed=0
for unit in "${ALL_UNITS[@]}"; do
    if render_unit "$FRAME_DIR/system/$unit.in" | put_file "$UNIT_DIR/$unit" 0644 root; then
        units_changed=1
    fi
done
[ "$units_changed" -eq 1 ] && as_root systemctl daemon-reload
as_root systemctl enable "${SERVICES[@]}" "$TIMER"
# Restart so a `git pull` takes effect; the page keeps its last good list meanwhile.
as_root systemctl restart "${SERVICES[@]}"
as_root systemctl restart "$TIMER"
# Apply night mode now (e.g. installing at 23:30 turns the screen off).
as_root systemctl start --no-block frame-display.service

# ---------------------------------------------------------------- desktop session

say "Kiosk autostart (labwc)"
AUTOSTART="$FRAME_HOME/.config/labwc/autostart"
KIOSK_LINE="$FRAME_DIR/system/kiosk.sh &"
if [ -f "$AUTOSTART" ] && grep -qF "$FRAME_DIR/system/kiosk.sh" "$AUTOSTART"; then
    note "already in $AUTOSTART"
else
    if dry; then
        note "[dry-run] would append to $AUTOSTART: $KIOSK_LINE"
    else
        mkdir -p "$(dirname "$AUTOSTART")"
        printf '%s\n' "$KIOSK_LINE" >>"$AUTOSTART"
        note "appended to $AUTOSTART: $KIOSK_LINE"
    fi
    todo "Reboot once (sudo reboot) so the desktop session starts the kiosk"
fi
# Screen blanking off: raspi-config's switch, plus any swayidle line in our autostart.
if command -v raspi-config >/dev/null 2>&1; then
    as_root raspi-config nonint do_blanking 1
else
    note "raspi-config not found; skipping its blanking switch"
fi
if [ -f "$AUTOSTART" ] && grep -qE '^[[:space:]]*[^#].*swayidle' "$AUTOSTART"; then
    if dry; then
        note "[dry-run] would comment out swayidle lines in $AUTOSTART"
    else
        sed -i -E 's/^([[:space:]]*[^#].*swayidle.*)$/# disabled by frame installer: \1/' "$AUTOSTART"
        note "commented out swayidle (screen blanking) in $AUTOSTART"
    fi
fi

# ---------------------------------------------------------------- system tweaks

say "System tweaks"
if [ -d /etc/NetworkManager ] || dry; then
    if put_file /etc/NetworkManager/conf.d/frame-wifi-powersave.conf 0644 root <<'EOF'; then
# Written by the photo frame installer: Wi-Fi power saving off (2 = disable).
# Power saving makes the Pi drop off Wi-Fi and Tailscale after idle periods.
[connection]
wifi.powersave = 2
EOF
        note "Wi-Fi power saving stays off from the next reconnect or reboot"
    fi
    if command -v iw >/dev/null 2>&1 && ip link show wlan0 >/dev/null 2>&1; then
        as_root iw dev wlan0 set power_save off || true
    fi
else
    note "NetworkManager not found; skipping Wi-Fi power-save setting"
fi

if put_file /etc/systemd/journald.conf.d/frame.conf 0644 root <<'EOF'; then
# Written by the photo frame installer: keep logs small to spare the SD card.
[Journal]
SystemMaxUse=50M
RuntimeMaxUse=20M
EOF
    as_root systemctl restart systemd-journald
fi

if put_file /etc/systemd/system.conf.d/frame-watchdog.conf 0644 root <<'EOF'; then
# Written by the photo frame installer: reboot automatically if the system
# hangs (the Pi 4's hardware watchdog allows at most ~15 s).
[Manager]
RuntimeWatchdogSec=14s
RebootWatchdogSec=2min
EOF
    as_root systemctl daemon-reexec
fi

# ---------------------------------------------------------------- boot files

boot_file() {  # boot_file NAME  -> its path, or nothing if this isn't a Pi
    local dir
    for dir in /boot/firmware /boot; do
        if [ -f "$dir/$1" ]; then echo "$dir/$1"; return; fi
    done
}

# put_boot_file NEW DEST   Boot files live on a FAT partition: plain cp + rename
# (no chmod/chown, which FAT refuses), with a one-time backup.
put_boot_file() {
    chmod 644 "$1"
    [ -f "$2.frame-backup" ] || "${SUDO[@]}" cp "$2" "$2.frame-backup"
    "${SUDO[@]}" cp "$1" "$2.frame-new"
    "${SUDO[@]}" mv "$2.frame-new" "$2"
    sync
    note "updated $2 (backup: $2.frame-backup)"
}

say "HDMI signal"
BOOT_CMDLINE="${BOOT_CMDLINE:-$(boot_file cmdline.txt)}"
if [ -z "$BOOT_CMDLINE" ]; then
    note "no cmdline.txt found (not a Raspberry Pi?); skipping"
else
    if [ "$(cfg get force_hotplug)" = 0 ]; then
        note "not held on (HDMI_HOLD=off, or OUTPUT isn't an HDMI port)"
    else
        note "held on while the screen is off, so a waking screen finds a picture"
    fi
    new_boot="$(mktemp)"
    cfg cmdline "$BOOT_CMDLINE" >"$new_boot"
    if cmp -s "$new_boot" "$BOOT_CMDLINE"; then
        note "unchanged: $BOOT_CMDLINE"
    elif dry; then
        note "[dry-run] would change $BOOT_CMDLINE:"
        diff -u "$BOOT_CMDLINE" "$new_boot" | sed 's/^/        | /' || true
    else
        put_boot_file "$new_boot" "$BOOT_CMDLINE"
        todo "Reboot (sudo reboot) so the HDMI setting takes effect"
    fi
    rm -f "$new_boot"
fi

say "Case fan"
BOOT_CONFIG="${BOOT_CONFIG:-$(boot_file config.txt)}"
if [ -z "$BOOT_CONFIG" ]; then
    note "no config.txt found (not a Raspberry Pi?); skipping"
else
    fan_gpio="$(cfg get fan_gpio)"
    if [ "$fan_gpio" = 0 ]; then
        note "FAN_GPIO=off: removing any fan setting this installer added"
    else
        note "fan on GPIO $fan_gpio, switches on at $(cfg get fan_temp)°C"
    fi
    new_boot="$(mktemp)"
    cfg bootconfig "$BOOT_CONFIG" >"$new_boot"
    if cmp -s "$new_boot" "$BOOT_CONFIG"; then
        note "unchanged: $BOOT_CONFIG"
    elif dry; then
        note "[dry-run] would change $BOOT_CONFIG:"
        diff -u "$BOOT_CONFIG" "$new_boot" | sed 's/^/        | /' || true
    else
        put_boot_file "$new_boot" "$BOOT_CONFIG"
        todo "Reboot (sudo reboot) so the new fan setting takes effect"
    fi
    rm -f "$new_boot"
fi

# ---------------------------------------------------------------- checklist

command -v tailscale >/dev/null 2>&1 ||
    todo "Install Tailscale for remote access: curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up --ssh"

say "Done$(dry && echo ' (dry run)')"
if [ ${#TODO[@]} -eq 0 ]; then
    note "Nothing left to do. Check health any time with: $FRAME_DIR/scripts/healthcheck.sh"
else
    note "Still to do:"
    for item in "${TODO[@]}"; do note "  [ ] $item"; done
    note "Then check health with: $FRAME_DIR/scripts/healthcheck.sh"
fi
