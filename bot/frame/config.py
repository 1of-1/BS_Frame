"""Settings for the photo frame, read from bot/.env.

The .env format is deliberately simple: KEY=VALUE per line, '#' comments,
optional surrounding quotes, optional leading 'export '. Bad values fall back
to defaults with a warning, so a typo never takes the frame down; only a
missing BOT_TOKEN is fatal, and only for the bot.

Also a small CLI used by install.sh:
    python -m frame.config render   # write www/config.json and state/frame.env
    python -m frame.config get KEY  # print one setting
    python -m frame.config bootconfig|cmdline PATH  # print the edited boot file
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# bot/frame/config.py -> repo root is two levels above the package.
DEFAULT_FRAME_DIR = Path(__file__).resolve().parents[2]

DISPLAY_POWER_MODES = ("uhubctl", "wlopm", "overlay")
HOTPLUG_BITS = {"HDMI-A-1": 1, "HDMI-A-2": 2}  # vc4.force_hotplug, one bit per port
ROTATIONS = (0, 90, 180, 270)
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def frame_dir() -> Path:
    return Path(os.environ.get("FRAME_DIR", DEFAULT_FRAME_DIR)).resolve()


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a .env file into a dict. Missing file -> empty dict."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return values
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            log.warning("%s:%d: ignoring line that is not KEY=VALUE", path, lineno)
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            # Allow trailing comments on unquoted values: FOO=bar  # note
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    return values


def parse_ids(text: str) -> frozenset[int]:
    ids = set()
    for part in re.split(r"[,\s]+", text or ""):
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError:
            log.warning("ignoring non-numeric Telegram ID %r", part)
    return frozenset(ids)


def parse_names(text: str) -> dict[int, str]:
    """'123=Mom,456=Uncle Bob' -> {123: 'Mom', 456: 'Uncle Bob'}"""
    names: dict[int, str] = {}
    for part in (text or "").split(","):
        if "=" not in part:
            if part.strip():
                log.warning("ignoring NAMES entry %r (expected id=name)", part)
            continue
        key, _, name = part.partition("=")
        try:
            names[int(key.strip())] = name.strip()
        except ValueError:
            log.warning("ignoring NAMES entry %r (id is not a number)", part)
    return names


def parse_quiet_hours(text: str) -> tuple[str, str] | None:
    """'23:00-07:00' -> ('23:00', '07:00'); '', 'off', 'none' -> None."""
    text = (text or "").strip().lower()
    if text in ("", "off", "none", "no", "0"):
        return None
    start, sep, end = text.partition("-")
    m1, m2 = _HHMM.match(start.strip()), _HHMM.match(end.strip())
    if not sep or not m1 or not m2:
        raise ValueError(f"QUIET_HOURS must look like 23:00-07:00, got {text!r}")
    start = f"{int(m1.group(1)):02d}:{m1.group(2)}"
    end = f"{int(m2.group(1)):02d}:{m2.group(2)}"
    if start == end:
        return None
    return start, end


def _bool(text: str) -> bool:
    return (text or "").strip().lower() in ("1", "on", "yes", "true")


@dataclass
class Settings:
    bot_token: str = ""
    allowed_ids: frozenset[int] = frozenset()
    admin_ids: frozenset[int] = frozenset()
    names: dict[int, str] = field(default_factory=dict)
    slide_seconds: float = 30.0
    fade_seconds: float = 2.0
    quiet_hours: tuple[str, str] | None = ("23:00", "07:00")
    display_power: str = "uhubctl"
    hdmi_hold: bool = True  # keep the HDMI signal on while the screen is off
    rotate: int = 0
    max_edge: int = 1600
    max_photos: int = 2000
    captions: bool = False
    tz: str = "America/New_York"
    output: str = "HDMI-A-1"
    owner_name: str = "Grant"
    fan_gpio: int = 14  # 0 = don't manage a fan
    fan_temp: int = 65  # degrees C at which the fan switches on
    frame_dir: Path = field(default_factory=frame_dir)

    @property
    def www_dir(self) -> Path:
        return self.frame_dir / "www"

    @property
    def state_dir(self) -> Path:
        return self.frame_dir / "state"

    @property
    def force_hotplug(self) -> int:
        """Value for vc4.force_hotplug in cmdline.txt; 0 leaves it out."""
        return HOTPLUG_BITS.get(self.output, 0) if self.hdmi_hold else 0

    def is_allowed(self, user_id: int | None) -> bool:
        # Admins can always add photos, even if left out of ALLOWED_IDS.
        return user_id is not None and (user_id in self.allowed_ids or user_id in self.admin_ids)

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.admin_ids

    @classmethod
    def load(cls, env_path: Path | None = None, base: Path | None = None) -> "Settings":
        base = (base or frame_dir()).resolve()
        env_path = env_path or Path(os.environ.get("FRAME_ENV", base / "bot" / ".env"))
        raw = parse_env_file(env_path)
        s = cls(frame_dir=base)

        def num(key, default, lo, hi, kind=float):
            if key not in raw or raw[key] == "":
                return default
            try:
                value = kind(raw[key])
                if not lo <= value <= hi:
                    raise ValueError
                return value
            except ValueError:
                log.warning("%s=%r is invalid (expected %s..%s); using %s", key, raw[key], lo, hi, default)
                return default

        s.bot_token = raw.get("BOT_TOKEN", "").strip()
        s.allowed_ids = parse_ids(raw.get("ALLOWED_IDS", ""))
        s.admin_ids = parse_ids(raw.get("ADMIN_IDS", ""))
        s.names = parse_names(raw.get("NAMES", ""))
        s.slide_seconds = num("SLIDE_SECONDS", s.slide_seconds, 3, 86400)
        s.fade_seconds = num("FADE_SECONDS", s.fade_seconds, 0, 30)
        s.fade_seconds = min(s.fade_seconds, s.slide_seconds / 2)
        s.max_edge = num("MAX_EDGE", s.max_edge, 400, 8000, int)
        s.max_photos = num("MAX_PHOTOS", s.max_photos, 10, 1_000_000, int)
        s.captions = _bool(raw.get("CAPTIONS", "off"))
        if "QUIET_HOURS" in raw:
            try:
                s.quiet_hours = parse_quiet_hours(raw["QUIET_HOURS"])
            except ValueError as exc:
                log.warning("%s; using %s", exc, "-".join(s.quiet_hours or ()))
        mode = raw.get("DISPLAY_POWER", s.display_power).strip().lower() or s.display_power
        if mode not in DISPLAY_POWER_MODES:
            log.warning("DISPLAY_POWER=%r is invalid; using %s", mode, s.display_power)
            mode = s.display_power
        s.display_power = mode
        s.hdmi_hold = _bool(raw.get("HDMI_HOLD") or "on")
        rotate = num("ROTATE", 0, 0, 270, int)
        s.rotate = rotate if rotate in ROTATIONS else 0
        s.tz = raw.get("TZ", s.tz).strip() or s.tz
        s.output = raw.get("OUTPUT", s.output).strip() or s.output
        s.owner_name = raw.get("OWNER_NAME", s.owner_name).strip() or s.owner_name
        fan = raw.get("FAN_GPIO", str(s.fan_gpio)).strip().lower()
        if fan in ("", "off", "none", "no", "0"):
            s.fan_gpio = 0
        else:
            s.fan_gpio = num("FAN_GPIO", 14, 2, 27, int)
        s.fan_temp = num("FAN_TEMP", s.fan_temp, 40, 85, int)
        return s

    # ---- rendering for the page and the shell scripts ----

    def page_config(self, paused: bool = False) -> dict:
        return {
            "slide_seconds": self.slide_seconds,
            "fade_seconds": self.fade_seconds,
            "quiet_hours": "-".join(self.quiet_hours) if self.quiet_hours else "",
            "captions": self.captions,
            "tz": self.tz,
            "display_power": self.display_power,
            "paused": paused,
        }

    def shell_env(self) -> str:
        start, end = self.quiet_hours or ("", "")
        pairs = {
            "FRAME_DIR": str(self.frame_dir),
            "DISPLAY_POWER": self.display_power,
            "ROTATE": str(self.rotate),
            "OUTPUT": self.output,
            "FORCE_HOTPLUG": str(self.force_hotplug),
            "QUIET_START": start,
            "QUIET_END": end,
            "FRAME_TZ": self.tz,
            "FAN_GPIO": str(self.fan_gpio),
            "FAN_TEMP": str(self.fan_temp),
        }
        lines = ["# Generated by scripts/install.sh from bot/.env. Do not edit; re-run install.sh."]
        lines += [f"{k}={shlex.quote(v)}" for k, v in pairs.items()]
        return "\n".join(lines) + "\n"


# ---- case fan: a managed block in /boot/firmware/config.txt ----
#
# The official Raspberry Pi 4 Case Fan is switched on and off through one GPIO
# (14 by default). The kernel's gpio-fan overlay does the switching, using the
# SoC temperature, so no service or polling loop is needed. Takes effect
# after a reboot.

FAN_BEGIN = "# BEGIN photo frame fan (managed by ~/frame/scripts/install.sh from bot/.env)"
FAN_END = "# END photo frame fan"
FAN_DISABLED = "# disabled by photo frame installer: "


def render_boot_config(text: str, fan_gpio: int, fan_temp: int) -> str:
    """Return config.txt with our fan block (re)written, or removed when
    fan_gpio is 0. Any other gpio-fan line (e.g. from raspi-config) is
    commented out while ours is active, and restored when ours is removed."""
    out: list[str] = []
    skipping = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == FAN_BEGIN:
            skipping = True
            continue
        if skipping:
            if stripped == FAN_END:
                skipping = False
            continue
        if fan_gpio and re.match(r"^dtoverlay=gpio-fan\b", stripped):
            out.append(FAN_DISABLED + line)
            continue
        if not fan_gpio and line.startswith(FAN_DISABLED):
            out.append(line[len(FAN_DISABLED):])
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    if fan_gpio:
        out += ["", FAN_BEGIN, "[all]",
                f"dtoverlay=gpio-fan,gpiopin={fan_gpio},temp={fan_temp * 1000}", FAN_END]
    return "\n".join(out) + "\n"


# ---- HDMI signal: one setting in /boot/firmware/cmdline.txt ----
#
# With vc4.force_hotplug the Pi's display driver treats the screen as always
# connected. labwc then keeps the output, and the signal, while the screen has
# no power, so a screen that starts up finds a picture waiting. Takes effect
# after a reboot.

_HOTPLUG = re.compile(r"(?:^|\s+)vc4\.force_hotplug=(\S*)")


def render_cmdline(text: str, bits: int) -> str:
    """Return cmdline.txt with vc4.force_hotplug covering bits, or without it
    when bits is 0. Only the first line is edited: the Pi ignores any others,
    so the setting must never end up on a line of its own."""
    line, newline, rest = text.partition("\n")
    if "root=" not in line:
        log.warning("cmdline.txt has no root= on its first line; leaving it alone")
        return text
    found = _HOTPLUG.findall(line)
    current = 0
    for value in found:
        try:
            current |= int(value, 0)
        except ValueError:
            pass  # not a number: replaced below
    if (not found and not bits) or (len(found) == 1 and bits and current & bits == bits):
        return text
    line = _HOTPLUG.sub("", line).strip()
    if bits:
        line += f" vc4.force_hotplug={current | bits}"
    return line + newline + rest


# ---- config.json (read by the page; 'paused' is toggled by the bot) ----

def config_json_path(settings: Settings) -> Path:
    return settings.www_dir / "config.json"


def read_paused(settings: Settings) -> bool:
    try:
        return bool(json.loads(config_json_path(settings).read_text()).get("paused", False))
    except (OSError, ValueError, AttributeError):
        return False


def write_page_config(settings: Settings, paused: bool | None = None) -> dict:
    """Write www/config.json. Keeps the current 'paused' flag unless given."""
    from .images import atomic_write_bytes, file_lock  # local import: avoid a cycle

    path = config_json_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(settings.www_dir / ".config.lock"):
        if paused is None:
            paused = read_paused(settings)
        data = settings.page_config(paused=paused)
        atomic_write_bytes(path, (json.dumps(data, indent=2) + "\n").encode())
    return data


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="python -m frame.config")
    p.add_argument("--frame-dir", type=Path, default=None)
    p.add_argument("--env", type=Path, default=None, help="path to .env (default bot/.env)")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render", help="write www/config.json and state/frame.env")
    r.add_argument("--dry-run", action="store_true")
    g = sub.add_parser("get", help="print one setting")
    g.add_argument("key")
    b = sub.add_parser("bootconfig", help="print config.txt with the fan block applied")
    b.add_argument("path", type=Path)
    b.add_argument("--remove", action="store_true", help="remove the fan block instead")
    c = sub.add_parser("cmdline", help="print cmdline.txt with the HDMI setting applied")
    c.add_argument("path", type=Path)
    c.add_argument("--remove", action="store_true", help="remove the HDMI setting instead")
    args = p.parse_args(argv)

    s = Settings.load(args.env, args.frame_dir)
    if args.cmd == "bootconfig":
        text = args.path.read_text(encoding="utf-8")
        gpio = 0 if args.remove else s.fan_gpio
        sys.stdout.write(render_boot_config(text, gpio, s.fan_temp))
        return 0
    if args.cmd == "cmdline":
        text = args.path.read_text(encoding="utf-8")
        sys.stdout.write(render_cmdline(text, 0 if args.remove else s.force_hotplug))
        return 0
    if args.cmd == "get":
        key = args.key.lower()
        if key == "bot_token":
            print("set" if s.bot_token else "")
            return 0
        if key == "quiet_hours":
            print("-".join(s.quiet_hours) if s.quiet_hours else "")
            return 0
        value = getattr(s, key, None)
        if value is None:
            print(f"unknown setting {args.key}", file=sys.stderr)
            return 2
        if isinstance(value, (set, frozenset)):
            value = ",".join(str(v) for v in sorted(value))
        print(value)
        return 0

    if args.dry_run:
        print(f"would write {config_json_path(s)}:")
        print(json.dumps(s.page_config(read_paused(s)), indent=2))
        print(f"would write {s.state_dir / 'frame.env'}:")
        print(s.shell_env(), end="")
        return 0
    write_page_config(s)
    s.state_dir.mkdir(parents=True, exist_ok=True)
    from .images import atomic_write_bytes

    atomic_write_bytes(s.state_dir / "frame.env", s.shell_env().encode())
    print(f"wrote {config_json_path(s)} and {s.state_dir / 'frame.env'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
