#!/usr/bin/env bash
# Switch the frame's screen on or off.
#
#   display.sh on | off      switch now
#   display.sh auto          on or off depending on QUIET_HOURS (used by the timer)
#   display.sh status        show what the USB ports or the compositor report
#
# Options: --wait N   wait up to N seconds for the Wayland session
#          --dry-run  print the command instead of running it
# The method comes from DISPLAY_POWER in bot/.env (via state/frame.env):
#   uhubctl - cut USB power to the screen: uhubctl -l 1-1 -a off/on
#             (on a Pi 4 all four USB ports switch together)
#   wlopm   - wlopm --off/--on <output> inside the user's Wayland session
#   overlay - do nothing; the page draws a black overlay during quiet hours
#
# uhubctl and wlopm both exit 0 when nothing was switched, so the result is
# read back and checked. Exit status 1 means the screen did not switch;
# frame-display.service then tries again.
set -euo pipefail

FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DISPLAY_POWER=uhubctl
OUTPUT=HDMI-A-1
ROTATE=0
QUIET_START=23:00
QUIET_END=07:00
ENV_FILE="${FRAME_ENV_SH:-$FRAME_DIR/state/frame.env}"
if [ -r "$ENV_FILE" ]; then
    # shellcheck source=/dev/null
    . "$ENV_FILE"
fi

PAUSE="${FRAME_PAUSE:-4}"      # seconds between tries, and for the panel to start up
SYSFS="${FRAME_SYSFS:-/sys}"  # only changed by the tests
SUDO=(sudo)
[ "$(id -u)" -eq 0 ] && SUDO=()

action="${1:-}"
[ $# -gt 0 ] && shift
WAIT=0
DRY_RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --wait) WAIT="${2:?--wait needs seconds}"; shift ;;
        --dry-run) DRY_RUN=1 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

log() { echo "display: $*"; }

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        echo "[dry-run] $*"
    else
        "$@"
    fi
}

# The frame's user owns the checkout; the Wayland session belongs to them.
FRAME_USER="$(stat -c %U "$FRAME_DIR")"
FRAME_UID="$(id -u "$FRAME_USER")"

to_minutes() {
    local h=${1%%:*} m=${1##*:}
    echo $((10#$h * 60 + 10#$m))
}

in_quiet_hours() {
    [ -n "$QUIET_START" ] && [ -n "$QUIET_END" ] || return 1
    local now start end
    now=$(to_minutes "${FRAME_NOW:-$(date +%H:%M)}")
    start=$(to_minutes "$QUIET_START")
    end=$(to_minutes "$QUIET_END")
    if [ "$start" -eq "$end" ]; then return 1; fi
    if [ "$start" -lt "$end" ]; then
        [ "$now" -ge "$start" ] && [ "$now" -lt "$end" ]
    else
        [ "$now" -ge "$start" ] || [ "$now" -lt "$end" ]
    fi
}

find_wayland() {
    # Sets XDG_RUNTIME_DIR and WAYLAND_DISPLAY for the frame user's session.
    local deadline=$((SECONDS + WAIT)) sock
    XDG_RUNTIME_DIR="/run/user/$FRAME_UID"
    while :; do
        for sock in "$XDG_RUNTIME_DIR"/wayland-*; do
            case "$sock" in *.lock) continue ;; esac
            if [ -S "$sock" ]; then
                WAYLAND_DISPLAY="$(basename "$sock")"
                return 0
            fi
        done
        if [ "$SECONDS" -ge "$deadline" ]; then
            WAIT=0  # waited once; later calls shouldn't wait all over again
            return 1
        fi
        sleep 3
    done
}

in_session() {  # run a command as the frame user inside its Wayland session
    if [ "$DRY_RUN" -eq 1 ]; then
        echo "[dry-run] $* (as $FRAME_USER in its Wayland session)"
        return 0
    fi
    if ! find_wayland; then
        log "no Wayland session found under /run/user/$FRAME_UID"
        return 1
    fi
    if [ "$(id -u)" -eq 0 ] && [ "$FRAME_UID" -ne 0 ]; then
        runuser -u "$FRAME_USER" -- env XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" \
            WAYLAND_DISPLAY="$WAYLAND_DISPLAY" "$@"
    else
        XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" WAYLAND_DISPLAY="$WAYLAND_DISPLAY" "$@"
    fi
}

output_state() {  # what the compositor says about the output: on, off, or nothing if it's gone
    in_session wlopm 2>/dev/null | awk -v o="$OUTPUT" '$1 == o { print $2; exit }'
}

output_power() {  # output_power on|off
    local want=$1 now _
    for _ in 1 2 3; do
        in_session wlopm "--$want" "$OUTPUT" || true
        [ "$DRY_RUN" -eq 0 ] || return 0
        now="$(output_state || true)"
        [ "$now" != "$want" ] || return 0
        sleep "$PAUSE"
    done
    if [ -n "$now" ]; then log "$OUTPUT is still $now"; else log "the desktop has lost $OUTPUT"; fi
    return 1
}

usb_state() {  # power on the ports of hub 1-1 and its USB 3 twin: on, off, mixed or unknown
    local ports
    ports="$("${SUDO[@]}" uhubctl -l 1-1 2>/dev/null | sed -n 's/ \[.*//; /^ *Port /p' || true)"
    if [ -z "$ports" ]; then echo unknown
    elif ! grep -qv ' power' <<<"$ports"; then echo on
    elif ! grep -q ' power' <<<"$ports"; then echo off
    else echo mixed; fi
}

usb_power() {  # usb_power on|off
    local want=$1 now _
    local cmd=("${SUDO[@]}" uhubctl -l 1-1 -a "$want")
    if [ "$DRY_RUN" -eq 1 ]; then run "${cmd[@]}"; return 0; fi
    for _ in 1 2 3; do
        "${cmd[@]}" >/dev/null || true
        now="$(usb_state)"
        [ "$now" != "$want" ] || return 0
        sleep "$PAUSE"
    done
    log "USB power did not turn $want (uhubctl reports: $now)"
    return 1
}

usb_in_use() {  # name a USB drive or network adapter, if one is plugged in
    local entry
    for entry in "$SYSFS"/class/block/* "$SYSFS"/class/net/*; do
        case "$(readlink -f "$entry" || true)" in
            */usb[0-9]*/*) basename "$entry"; return 0 ;;
        esac
    done
    return 1
}

reapply_rotation() {
    # If the panel lost power, the compositor may re-create the output with
    # the default transform. Put ROTATE back (best effort).
    local transform=normal
    case "${ROTATE:-0}" in 90 | 180 | 270) transform=$ROTATE ;; esac
    command -v wlr-randr >/dev/null 2>&1 || [ "$DRY_RUN" -eq 1 ] || return 0
    local _
    for _ in 1 2 3 4 5; do
        if in_session wlr-randr --output "$OUTPUT" --transform "$transform" 2>/dev/null; then
            return 0
        fi
        [ "$DRY_RUN" -eq 1 ] && return 0
        sleep "$PAUSE"
    done
    log "could not re-apply rotation $transform to $OUTPUT"
}

undo_other_modes() {
    # DISPLAY_POWER may have been changed during the night. Turn back on
    # whatever the earlier mode left off, or the screen would stay dark.
    [ "$DRY_RUN" -eq 0 ] || return 0
    if [ "$DISPLAY_POWER" != uhubctl ] && command -v uhubctl >/dev/null 2>&1; then
        [ ${#SUDO[@]} -eq 0 ] || local SUDO=(sudo -n)  # don't stop to ask for a password
        if [ "$(usb_state)" = off ]; then usb_power on || true; fi
    fi
    if [ "$DISPLAY_POWER" != wlopm ] && find_wayland && [ "$(output_state || true)" = off ]; then
        output_power on || true
    fi
}

switch() {  # switch on|off
    local state=$1 failed=0 device
    case "$DISPLAY_POWER" in
        uhubctl)
            if [ "$state" = off ] && device="$(usb_in_use)"; then
                log "keeping USB power on because $device uses it (the page shows black instead)"
                return 0
            fi
            usb_power "$state" || failed=1
            ;;
        wlopm) output_power "$state" || failed=1 ;;
        overlay) log "DISPLAY_POWER=overlay: nothing to switch (the page shows black at night)" ;;
        *) log "unknown DISPLAY_POWER=$DISPLAY_POWER"; return 2 ;;
    esac
    [ "$failed" -eq 1 ] || log "screen $state ($DISPLAY_POWER)"
    if [ "$state" = on ]; then
        undo_other_modes
        if [ "$DISPLAY_POWER" = uhubctl ]; then
            [ "$DRY_RUN" -eq 1 ] || sleep "$PAUSE"  # give the panel time to come up
            reapply_rotation || true
        fi
    fi
    return "$failed"
}

case "$action" in
    on | off) switch "$action" ;;
    auto)
        if in_quiet_hours; then switch off; else switch on; fi
        ;;
    status)
        case "$DISPLAY_POWER" in
            wlopm) in_session wlopm ;;
            uhubctl) run "${SUDO[@]}" uhubctl -l 1-1 ;;
            *) log "DISPLAY_POWER=$DISPLAY_POWER" ;;
        esac
        if in_quiet_hours; then log "now inside quiet hours ($QUIET_START-$QUIET_END)"; else log "now outside quiet hours"; fi
        ;;
    *)
        echo "usage: $(basename "$0") on|off|auto|status [--wait N] [--dry-run]" >&2
        exit 2
        ;;
esac
