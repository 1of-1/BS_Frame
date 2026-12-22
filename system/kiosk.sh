#!/usr/bin/env bash
# Full-screen Chromium showing the slideshow, restarted whenever it exits.
# Started from ~/.config/labwc/autostart (added by scripts/install.sh):
#     /home/<user>/frame/system/kiosk.sh &
# Log: ~/frame/state/kiosk.log
set -uo pipefail

FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
URL="${KIOSK_URL:-http://127.0.0.1:8080/}"
PROFILE="${XDG_CACHE_HOME:-$HOME/.cache}/frame-kiosk"
STATE="$FRAME_DIR/state"
LOG="$STATE/kiosk.log"
ROTATE=0
OUTPUT=HDMI-A-1

mkdir -p "$STATE" "$PROFILE"
# Keep the log small for the SD card: start over past 1 MB.
if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 1048576 ]; then
    mv -f "$LOG" "$LOG.old"
fi
exec >>"$LOG" 2>&1
log() { echo "$(date '+%F %T') kiosk: $*"; }

# One instance per session.
exec 9>"$STATE/kiosk.lock"
if ! flock -n 9; then
    log "another kiosk.sh is running; exiting"
    exit 0
fi

if [ -r "$STATE/frame.env" ]; then
    # shellcheck source=/dev/null
    . "$STATE/frame.env"
fi

# Rotation (ROTATE in bot/.env). Always applied, so going back to 0 works too.
case "$ROTATE" in
    90 | 180 | 270) transform=$ROTATE ;;
    *) transform=normal ;;
esac
if command -v wlr-randr >/dev/null 2>&1; then
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        if wlr-randr --output "$OUTPUT" --transform "$transform"; then
            log "rotation $transform applied to $OUTPUT"
            break
        fi
        sleep 1
    done
else
    log "wlr-randr not installed; rotation not applied"
fi

# Wait for the web server (frame-web.service).
waited=0
until curl -fsS -o /dev/null --max-time 3 "$URL"; do
    [ "$waited" -eq 0 ] && log "waiting for $URL"
    waited=$((waited + 1))
    sleep 2
done
log "web server is up"

BROWSER="$(command -v chromium || command -v chromium-browser || true)"
if [ -z "$BROWSER" ]; then
    log "chromium not found"
    exit 1
fi

# Flags beyond the four required ones, each for a reason:
#   --user-data-dir         private profile, so lock files are ours to clear
#   --ozone-platform=wayland  run natively under labwc (no Xwayland)
#   --no-first-run          no welcome page or default-browser prompt
#   --password-store=basic  no keyring unlock dialog blocking the screen
#   --check-for-update-interval  no "Chromium is out of date" bubble
#   --disable-features=Translate  no "translate this page?" bubble
FLAGS=(
    --kiosk --noerrdialogs --disable-infobars --incognito
    --user-data-dir="$PROFILE"
    --ozone-platform=wayland
    --no-first-run
    --password-store=basic
    --check-for-update-interval=31536000
    --disable-features=Translate
)

while :; do
    # Leftovers from a crash or power cut would stop Chromium starting or
    # show a "restore pages?" prompt.
    rm -f "$PROFILE/SingletonLock" "$PROFILE/SingletonSocket" "$PROFILE/SingletonCookie"
    rm -rf "$PROFILE/Crash Reports" "$PROFILE/Crashpad"
    if [ -f "$PROFILE/Default/Preferences" ]; then
        sed -i -e 's/"exited_cleanly":false/"exited_cleanly":true/' \
            -e 's/"exit_type":"[^"]*"/"exit_type":"Normal"/' "$PROFILE/Default/Preferences"
    fi
    log "starting $BROWSER"
    "$BROWSER" "${FLAGS[@]}" "$URL"
    log "chromium exited with status $?"
    [ "${KIOSK_ONCE:-0}" = 1 ] && break
    sleep 5
done
