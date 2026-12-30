#!/usr/bin/env bash
# One-screen health report for the frame. Exit status 1 if something is wrong.
#   scripts/healthcheck.sh
set -uo pipefail

FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WWW="$FRAME_DIR/www"
PROBLEMS=0

row() { printf '%-16s %s\n' "$1" "$2"; }
bad() { row "$1" "FAIL  $2"; PROBLEMS=$((PROBLEMS + 1)); }
ok() { row "$1" "ok    $2"; }
warn() { row "$1" "warn  $2"; }

DISPLAY_POWER=""
FORCE_HOTPLUG=0
FAN_GPIO=0
FAN_TEMP=65
if [ -r "$FRAME_DIR/state/frame.env" ]; then
    # shellcheck source=/dev/null
    . "$FRAME_DIR/state/frame.env"
fi

echo "Photo frame health — $(hostname) — $(date '+%F %T %Z')"
echo

if command -v systemctl >/dev/null 2>&1 && systemctl list-units >/dev/null 2>&1; then
    for unit in frame-web.service frame-bot.service frame-display.timer; do
        state="$(systemctl is-active "$unit" 2>/dev/null)"
        if [ "$state" = active ]; then ok "$unit" "active"; else bad "$unit" "${state:-unknown} (journalctl -u $unit -n 50)"; fi
    done
    next="$(systemctl list-timers frame-display.timer --no-legend 2>/dev/null | awk '{print $1, $2, $3}')"
    [ -n "$next" ] && row "night mode next" "$next"
    result="$(systemctl show -p Result --value frame-display.service 2>/dev/null)"
    if [ "${result:-success}" != success ]; then
        bad "night mode" "the screen did not switch last time (journalctl -u frame-display -n 20)"
    elif [ "$DISPLAY_POWER" = wlopm ]; then
        warn "night mode" "wlopm, which some screens never wake from (README section 7)"
    elif [ -n "$DISPLAY_POWER" ]; then
        ok "night mode" "$DISPLAY_POWER"
    fi
else
    warn "systemd" "not available here"
fi

if curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:8080/ 2>/dev/null; then
    ok "web page" "http://127.0.0.1:8080/ answers"
else
    bad "web page" "http://127.0.0.1:8080/ does not answer"
fi

if pgrep -f "frame-kiosk" >/dev/null 2>&1; then
    ok "kiosk browser" "running"
elif pgrep -f "system/kiosk.sh" >/dev/null 2>&1; then
    warn "kiosk browser" "kiosk.sh running, Chromium not (yet) up"
else
    bad "kiosk browser" "not running (see $FRAME_DIR/state/kiosk.log; reboot starts it)"
fi

hold=/sys/module/vc4/parameters/force_hotplug
if [ "${FORCE_HOTPLUG:-0}" != 0 ] && [ -r "$hold" ]; then
    if [ $(($(cat "$hold") & FORCE_HOTPLUG)) -ne 0 ]; then
        ok "hdmi signal" "held on while the screen is off"
    else
        warn "hdmi signal" "not held on yet (reboot after install.sh)"
    fi
fi

if command -v vcgencmd >/dev/null 2>&1; then
    temp="$(vcgencmd measure_temp 2>/dev/null | sed 's/temp=//')"
    row "temperature" "${temp:-unknown}"
    throttled="$(vcgencmd get_throttled 2>/dev/null | sed 's/throttled=//')"
    if [ -n "$throttled" ]; then
        flags=$((throttled))
        msgs=()
        [ $((flags & 0x1)) -ne 0 ] && msgs+=("UNDER-VOLTAGE NOW")
        [ $((flags & 0x2)) -ne 0 ] && msgs+=("frequency capped now")
        [ $((flags & 0x4)) -ne 0 ] && msgs+=("THROTTLED NOW")
        [ $((flags & 0x8)) -ne 0 ] && msgs+=("soft temperature limit now")
        [ $((flags & 0x10000)) -ne 0 ] && msgs+=("under-voltage since boot")
        [ $((flags & 0x40000)) -ne 0 ] && msgs+=("throttled since boot")
        if [ $((flags & 0xF)) -ne 0 ]; then
            bad "throttled" "$throttled: ${msgs[*]} (check the power supply)"
        elif [ "$flags" -ne 0 ]; then
            warn "throttled" "$throttled: ${msgs[*]:-earlier events since boot}"
        else
            ok "throttled" "$throttled (no power or heat problems)"
        fi
    fi
else
    t="$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || true)"
    if [ -n "$t" ]; then row "temperature" "$((t / 1000))'C"; else row "temperature" "unknown (no vcgencmd)"; fi
fi

if [ "${FAN_GPIO:-0}" != 0 ]; then
    fan_state=""
    for dev in /sys/class/thermal/cooling_device*; do
        if grep -q fan "$dev/type" 2>/dev/null; then
            fan_state="$(cat "$dev/cur_state" 2>/dev/null)"
            break
        fi
    done
    if [ -z "$fan_state" ]; then
        warn "fan" "not detected on GPIO $FAN_GPIO (reboot after install.sh; check the wiring)"
    elif [ "$fan_state" -gt 0 ]; then
        ok "fan" "spinning (switches on at ${FAN_TEMP}'C)"
    else
        ok "fan" "off (switches on at ${FAN_TEMP}'C)"
    fi
fi

read -r size used avail pct < <(df -h --output=size,used,avail,pcent "$FRAME_DIR" | tail -1)
pct_num="${pct%\%}"
if [ "$pct_num" -ge 95 ]; then bad "disk" "$avail free of $size ($pct used)"
elif [ "$pct_num" -ge 85 ]; then warn "disk" "$avail free of $size ($pct used)"
else ok "disk" "$avail free of $size ($pct used)"; fi
: "$used"

photos=0
[ -f "$WWW/photos.json" ] && photos="$(grep -o '"file"' "$WWW/photos.json" | wc -l)"
archived="$(find "$WWW/archive" -maxdepth 1 -name '*.jpg' 2>/dev/null | wc -l)"
row "photos" "$photos on the frame, $archived archived"
if [ -f "$WWW/config.json" ] && grep -q '"paused": true' "$WWW/config.json"; then
    warn "paused" "yes (send /resume to the bot)"
fi

if [ -s "$FRAME_DIR/state/last_error.json" ]; then
    row "bot last error" "$(cat "$FRAME_DIR/state/last_error.json")"
else
    row "bot last error" "none recorded"
fi

if [ -f "$FRAME_DIR/bot/.env" ]; then
    grep -qE '^BOT_TOKEN=.+:' "$FRAME_DIR/bot/.env" || bad "bot token" "BOT_TOKEN missing in bot/.env"
else
    bad "settings" "bot/.env missing (run scripts/install.sh)"
fi

if command -v iw >/dev/null 2>&1 && iw dev wlan0 get power_save >/dev/null 2>&1; then
    row "wifi powersave" "$(iw dev wlan0 get power_save 2>/dev/null | awk '{print $NF}')"
fi
row "uptime" "$(uptime -p 2>/dev/null || uptime)"

echo
if [ "$PROBLEMS" -eq 0 ]; then echo "All good."; exit 0; fi
echo "$PROBLEMS problem(s) found."
exit 1
