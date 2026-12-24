#!/usr/bin/env bash
# Baumann Solutions boot screen for the Raspberry Pi photo frame.
#
# Shows the logo at startup, at shutdown and behind the slideshow while it
# loads, and hides the desktop and the mouse pointer.
#
#   scripts/boot-screen.sh           install or repair (safe to run again)
#   scripts/boot-screen.sh --check   only report what is and isn't in place
#   scripts/boot-screen.sh --undo    put everything back
#
# Run it as your normal user, not with sudo. Run it again if you change ROTATE
# (after scripts/install.sh). Install output is saved in state/boot-screen.log
#
# No "set -e": one failed part shouldn't stop the rest, and the checklist at
# the end reports whatever is missing.
# shellcheck disable=SC2317,SC2329  # the small check functions are called through check()
set -uo pipefail

FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ART="$FRAME_DIR/branding"

# Some logins leave the sbin folders out, and the boot-screen tools live there.
PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"

ROOT="${BS_ROOT:-}" # only used for testing
NAME=baumann-solutions
THEME="$ROOT/usr/share/plymouth/themes/$NAME"
SHARE="$ROOT/usr/local/share/$NAME"
BG_SCRIPT="$ROOT/usr/local/bin/$NAME-background"
CURSORS="$ROOT/usr/share/icons/$NAME-blank"
RAMFS_CONF="$ROOT/etc/initramfs-tools/conf.d/bs-splash"
RAMFS_HOOK="$ROOT/etc/initramfs-tools/hooks/bs-splash"
SYS_AUTOSTART="$ROOT/etc/xdg/labwc/autostart"
USER_AUTOSTART="$HOME/.config/labwc/autostart"
LABWC_ENV="$HOME/.config/labwc/environment"
CMDLINE="$ROOT/boot/firmware/cmdline.txt"
CONFIG="$ROOT/boot/firmware/config.txt"
MARK="#$NAME# "
FRAME_ENV="$FRAME_DIR/state/frame.env"
PARAMS=(quiet splash plymouth.ignore-serial-consoles logo.nologo loglevel=3 vt.global_cursor_default=0)
KERNEL="$(uname -r)"

say() { printf '\n==> %s\n' "$*"; }
warn() { printf '    PROBLEM: %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*"; exit 1; }
as_root() { if [ -n "$ROOT" ]; then "$@"; else sudo "$@"; fi; }

[ "$(id -u)" -ne 0 ] || [ -n "$ROOT" ] || die "run this as your normal user, without sudo"
[ -f "$CMDLINE" ] || die "$CMDLINE not found. Are you connected to the Pi?"

# The startup image this kernel is booted with.
boot_image() {
    local f
    case "$KERNEL" in
        *2712*) f=initramfs_2712 ;;
        *v8*) f=initramfs8 ;;
        *v7l*) f=initramfs7l ;;
        *v7*) f=initramfs7 ;;
        *) f=none ;;
    esac
    if [ -f "$ROOT/boot/firmware/$f" ]; then
        echo "$ROOT/boot/firmware/$f"
    else
        echo "$ROOT/boot/initrd.img-$KERNEL"
    fi
}

FAILED=0
check() { # check "description" command...
    local what=$1
    shift
    if "$@" >/dev/null 2>&1; then
        printf '    [ ok ] %s\n' "$what"
    else
        printf '    [FAIL] %s\n' "$what"
        FAILED=$((FAILED + 1))
    fi
}
theme_is_ours() { [ "$(plymouth-set-default-theme)" = "$NAME" ]; }
has_params() {
    local line p
    line=" $(cat "$CMDLINE") "
    for p in "${PARAMS[@]}"; do case "$line" in *" $p "*) ;; *) return 1 ;; esac done
}
no_desktop() { ! grep -qE '^[^#]*(pcmanfm|wf-panel)' "$SYS_AUTOSTART"; }
blank_cursor() {
    [ -f "$CURSORS/cursors/left_ptr" ] &&
        [ "$(grep '^XCURSOR_THEME=' "$LABWC_ENV" | tail -1)" = "XCURSOR_THEME=$NAME-blank" ]
}
report() {
    local image listing
    say "Checking"
    image="$(boot_image)"
    listing="$(mktemp)"
    as_root lsinitramfs "$image" >"$listing" 2>/dev/null
    check "logo is the chosen boot and shutdown screen" theme_is_ours
    check "logo is inside the startup image ($image)" grep -q "$NAME/splash.png" "$listing"
    check "boot-screen drawing code is in the startup image" grep -q 'plymouth/script\.so' "$listing"
    check "display driver is in the startup image" grep -qE '/vc4\.ko' "$listing"
    check "boot settings are in cmdline.txt" has_params
    check "logo replaces the desktop" grep -q "$NAME-background" "$USER_AUTOSTART"
    check "logo program (swaybg) is installed" command -v swaybg
    check "wallpaper and taskbar are off" no_desktop
    check "mouse pointer is hidden" blank_cursor
    rm -f "$listing"
    printf '\n    system: %s, theme now: %s\n' "$KERNEL" "$(plymouth-set-default-theme 2>&1 | head -1)"
    df -h "$ROOT/boot/firmware" | tail -1 | awk '{print "    boot partition: " $4 " free of " $2}'
}

undo() {
    local old=pix line p tmp
    say "Restoring the original boot screen and desktop"
    [ -f "$SYS_AUTOSTART" ] && as_root sed -i "s/^$MARK//" "$SYS_AUTOSTART"
    [ -f "$USER_AUTOSTART" ] && sed -i "\|$NAME-background|d" "$USER_AUTOSTART"
    [ -f "$LABWC_ENV" ] && sed -i "/$NAME-blank/d" "$LABWC_ENV"
    if [ -s "$SHARE/added-params" ]; then
        line=" $(cat "$CMDLINE") "
        while read -r p; do line="${line/ $p / }"; done <"$SHARE/added-params"
        line="${line# }"
        tmp="$(mktemp)"
        printf '%s\n' "${line% }" >"$tmp"
        case "$line" in *root=*) as_root cp "$tmp" "$CMDLINE" ;; esac
        rm -f "$tmp"
    fi
    as_root sed -i "/^# >>> $NAME\$/,/^# <<< $NAME\$/d" "$CONFIG"
    [ -s "$SHARE/old-theme" ] && old="$(cat "$SHARE/old-theme")"
    as_root plymouth-set-default-theme "$old"
    as_root rm -f "$RAMFS_HOOK" "$RAMFS_CONF" "$BG_SCRIPT"
    # The driver setting goes back too, but this one rebuild keeps all drivers,
    # so the original boot screen shows again.
    echo 'MODULES=most' | as_root tee "$RAMFS_CONF" >/dev/null
    as_root update-initramfs -u -k all
    as_root rm -f "$RAMFS_CONF"
    as_root rm -rf "$ROOT/usr/share/plymouth/themes/$NAME" "$ROOT/usr/local/share/$NAME" \
        "$ROOT/usr/share/icons/$NAME-blank"
    say "Done. Restart with: sudo reboot"
}

case "${1:-}" in
    --check)
        report
        exit "$FAILED"
        ;;
    --undo)
        undo
        exit 0
        ;;
    "") ;;
    *) die "unknown option: $1" ;;
esac

ROTATE=0
if [ -r "$FRAME_ENV" ]; then
    # shellcheck source=/dev/null
    . "$FRAME_ENV"
fi
case "$ROTATE" in 0 | 90 | 180 | 270) ;; *) ROTATE=0 ;; esac

for f in "boot-$ROTATE.png" upright-landscape.png upright-portrait.png blank-cursor; do
    [ -f "$ART/$f" ] || die "$ART/$f is missing; run: git -C $FRAME_DIR checkout -- branding"
done
mkdir -p "$FRAME_DIR/state"
exec > >(tee "$FRAME_DIR/state/boot-screen.log") 2>&1

say "Packages"
missing=()
for pkg in plymouth plymouth-themes swaybg wlr-randr initramfs-tools; do
    [ "$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null)" = "install ok installed" ] || missing+=("$pkg")
done
if [ ${#missing[@]} -eq 0 ]; then
    echo "    already installed"
else
    echo "    installing: ${missing[*]}"
    as_root apt-get update || warn "could not refresh the package list"
    for pkg in "${missing[@]}"; do
        as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$pkg" || warn "$pkg did not install"
    done
fi
command -v plymouth-set-default-theme >/dev/null || die "plymouth is not installed; check the Pi's internet connection and run this again"

say "Logo files (rotation: $ROTATE)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
as_root mkdir -p "$THEME" "$SHARE" "$(dirname "$BG_SCRIPT")" "$CURSORS/cursors"
as_root cp "$ART/boot-$ROTATE.png" "$THEME/splash.png"
as_root cp "$ART/upright-landscape.png" "$ART/upright-portrait.png" "$SHARE/"
as_root tee "$THEME/$NAME.plymouth" >/dev/null <<PLY
[Plymouth Theme]
Name=Baumann Solutions
Description=Baumann Solutions boot screen
ModuleName=script

[script]
ImageDir=/usr/share/plymouth/themes/$NAME
ScriptFile=/usr/share/plymouth/themes/$NAME/$NAME.script
PLY
as_root tee "$THEME/$NAME.script" >/dev/null <<'PLY'
Window.SetBackgroundTopColor(0.106, 0.271, 0.769);
Window.SetBackgroundBottomColor(0.106, 0.271, 0.769);
logo = Image("splash.png");
sx = Window.GetWidth() / logo.GetWidth();
sy = Window.GetHeight() / logo.GetHeight();
scale = sx;
if (sy < sx) scale = sy;
logo = logo.Scale(logo.GetWidth() * scale, logo.GetHeight() * scale);
sprite = Sprite(logo);
sprite.SetX(Window.GetX() + (Window.GetWidth() - logo.GetWidth()) / 2);
sprite.SetY(Window.GetY() + (Window.GetHeight() - logo.GetHeight()) / 2);
PLY

say "Logo in place of the desktop, and no mouse pointer"
as_root tee "$BG_SCRIPT" >/dev/null <<BG
#!/bin/sh
# Logo behind the slideshow. Started from ~/.config/labwc/autostart.
ROTATE=0
OUTPUT=HDMI-A-1
[ -r "$FRAME_ENV" ] && . "$FRAME_ENV"
image=upright-landscape.png
transform=normal
case "\$ROTATE" in
    90 | 270) image=upright-portrait.png; transform=\$ROTATE ;;
    180) transform=180 ;;
esac
wlr-randr --output "\$OUTPUT" --transform "\$transform"
exec swaybg -c 1B45C4 -m fill -i "/usr/local/share/baumann-solutions/\$image"
BG
as_root chmod 755 "$BG_SCRIPT"
mkdir -p "$HOME/.config/labwc"
touch "$USER_AUTOSTART" "$LABWC_ENV"
if ! grep -q "$NAME-background" "$USER_AUTOSTART"; then
    { echo "/usr/local/bin/$NAME-background &"; cat "$USER_AUTOSTART"; } >"$TMP/autostart"
    cat "$TMP/autostart" >"$USER_AUTOSTART"
fi
[ -f "$SYS_AUTOSTART" ] && as_root sed -i -E "/^[^#]*(pcmanfm|wf-panel)/ s/^/$MARK/" "$SYS_AUTOSTART"
for c in default left_ptr arrow pointer hand2 text xterm; do
    as_root cp "$ART/blank-cursor" "$CURSORS/cursors/$c"
done
printf '[Icon Theme]\nName=%s-blank\n' "$NAME" | as_root tee "$CURSORS/index.theme" >/dev/null
# The last XCURSOR_THEME line wins, so ours always goes at the end.
sed -i "/$NAME-blank/d" "$LABWC_ENV"
[ -z "$(tail -c1 "$LABWC_ENV")" ] || echo >>"$LABWC_ENV"
printf 'XCURSOR_THEME=%s-blank\n' "$NAME" >>"$LABWC_ENV"

say "Hiding boot text"
line="$(tr '\r\n' '  ' <"$CMDLINE" | sed -E 's/ +/ /g; s/^ //; s/ $//')"
case "$line" in
    *root=*)
        [ -f "$SHARE/cmdline.txt.orig" ] || as_root cp "$CMDLINE" "$SHARE/cmdline.txt.orig"
        for p in "${PARAMS[@]}"; do
            case " $line " in *" $p "*) ;; *)
                line="$line $p"
                echo "$p" | as_root tee -a "$SHARE/added-params" >/dev/null
                ;;
            esac
        done
        printf '%s\n' "$line" >"$TMP/cmdline"
        cmp -s "$TMP/cmdline" "$CMDLINE" || as_root cp "$TMP/cmdline" "$CMDLINE"
        ;;
    *) warn "cmdline.txt looks unusual; left alone" ;;
esac
if ! grep -qE '^[[:space:]]*disable_splash=1' "$CONFIG"; then
    printf '\n# >>> %s\n[all]\ndisable_splash=1\n# <<< %s\n' "$NAME" "$NAME" | as_root tee -a "$CONFIG" >/dev/null
fi

say "Choosing the logo and rebuilding the startup image (a minute or two)"
now="$(plymouth-set-default-theme 2>/dev/null)"
[ -s "$SHARE/old-theme" ] || [ "$now" = "$NAME" ] || [ -z "$now" ] ||
    echo "$now" | as_root tee "$SHARE/old-theme" >/dev/null
as_root plymouth-set-default-theme "$NAME" || warn "could not choose the logo"
# Raspberry Pi OS keeps only the drivers it thinks it needs when it rebuilds
# this image, which can drop the display driver. Keep it.
as_root mkdir -p "$(dirname "$RAMFS_CONF")" "$(dirname "$RAMFS_HOOK")"
echo 'MODULES=most' | as_root tee "$RAMFS_CONF" >/dev/null
as_root tee "$RAMFS_HOOK" >/dev/null <<'HOOK'
#!/bin/sh
[ "$1" = prereqs ] && exit 0
. /usr/share/initramfs-tools/hook-functions
manual_add_modules vc4 || true
HOOK
as_root chmod 755 "$RAMFS_HOOK"
as_root update-initramfs -u -k all || warn "the rebuild failed; the lines above say why"
sync

report
if [ "$FAILED" -eq 0 ]; then
    say "Done, everything is in place. Restart with: sudo reboot"
else
    say "$FAILED check(s) failed. See state/boot-screen.log, and fix these before restarting."
fi
exit "$FAILED"
