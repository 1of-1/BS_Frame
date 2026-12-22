"""Telegram bot that puts family photos on the frame.

Long polling only (no webhook, no open ports). Run with:
    cd ~/frame/bot && ../.venv/bin/python -m frame.bot

Handlers live on FrameBot so tests can call them with fake updates; nothing
here talks to Telegram except through the `update`/`context` objects passed in.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import config
from .config import Settings
from .images import MAX_FILE_BYTES, SUFFIXES, AddResult, ImageError, Library, TooLarge, UnsupportedImage

log = logging.getLogger("frame.bot")

EX_CONFIG = 78  # systemd unit uses RestartPreventExitStatus=78 for "fix .env first"


def plural(n: int, word: str = "photo") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def on_frame(n: int) -> str:
    return f"({plural(n)} on the frame)"


# ---------------------------------------------------------------- helpers

class RateLimiter:
    """At most one event per key per `per_key` seconds and `global_max` events
    per `window` seconds overall. Memory stays bounded."""

    def __init__(self, per_key: float = 600, global_max: int = 30, window: float = 3600,
                 clock=time.monotonic):
        self.per_key, self.global_max, self.window, self.clock = per_key, global_max, window, clock
        self.last: dict[int, float] = {}
        self.recent: deque[float] = deque()

    def allow(self, key: int) -> bool:
        now = self.clock()
        while self.recent and now - self.recent[0] > self.window:
            self.recent.popleft()
        if len(self.last) > 1000:  # forget old keys
            self.last = {k: t for k, t in self.last.items() if now - t < self.per_key}
        if now - self.last.get(key, -1e18) < self.per_key or len(self.recent) >= self.global_max:
            return False
        self.last[key] = now
        self.recent.append(now)
        return True


class RedactFilter(logging.Filter):
    """Belt and braces: scrub the bot token from every log record."""

    def __init__(self, secret: str):
        super().__init__()
        self.secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secret:
            msg = record.getMessage()
            if self.secret in msg:
                record.msg, record.args = msg.replace(self.secret, "<BOT_TOKEN>"), None
        return True


@dataclass
class Album:
    pending: int = 0
    added: int = 0
    duplicates: int = 0
    failures: list[str] = field(default_factory=list)
    count: int = 0
    message: object = None
    flush_task: asyncio.Task | None = None


async def reply(update, text: str) -> None:
    msg = getattr(update, "effective_message", None)
    if msg is not None:
        await msg.reply_text(text)


def _fmt_time(iso: str | None, tz) -> str:
    try:
        dt = datetime.fromisoformat(iso or "")
    except ValueError:
        return "unknown time"
    if tz is not None and dt.tzinfo is not None:
        dt = dt.astimezone(tz)
    hour = dt.strftime("%I").lstrip("0") or "12"
    return f"{dt:%b} {dt.day}, {hour}:{dt:%M} {dt:%p}"


def _fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def guarded(admin: bool = False):
    """Private chats only; allowlist; optional admin check; never raise."""

    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(self: "FrameBot", update, context):
            try:
                chat = getattr(update, "effective_chat", None)
                if chat is None or getattr(chat, "type", None) != "private":
                    return  # ignore groups and channels entirely
                user = getattr(update, "effective_user", None)
                uid = getattr(user, "id", None)
                if not self.settings.is_allowed(uid):
                    await self.reject_stranger(update, uid)
                    return
                if admin and not self.settings.is_admin(uid):
                    await reply(update, "Sorry, that command is only for the frame's admins.")
                    return
                await fn(self, update, context)
            except Exception as exc:  # one bad update must never take the bot down
                self.record_error(f"{fn.__name__}: {type(exc).__name__}: {exc}")
                log.exception("handler %s failed", fn.__name__)
                try:
                    await reply(update, "Sorry, something went wrong. Please try again in a bit.")
                except Exception:
                    pass

        return wrapper

    return deco


# ---------------------------------------------------------------- the bot

class FrameBot:
    def __init__(self, settings: Settings, library: Library | None = None, album_wait: float = 2.5):
        self.settings = settings
        self.library = library or Library(settings.www_dir, settings.max_photos, settings.tz, settings.max_edge)
        self.library.ensure_dirs()
        self.album_wait = album_wait
        self.started = time.monotonic()
        self.stranger_limiter = RateLimiter()
        self.albums: dict[str, Album] = {}
        self._process_lock = asyncio.Lock()
        self.error_path = settings.state_dir / "last_error.json"

    # -- errors

    def record_error(self, message: str) -> None:
        message = message.replace(self.settings.bot_token, "<BOT_TOKEN>") if self.settings.bot_token else message
        data = {"time": self.library.now().isoformat(timespec="seconds"), "error": message[:500]}
        try:
            self.error_path.parent.mkdir(parents=True, exist_ok=True)
            from .images import atomic_write_bytes

            atomic_write_bytes(self.error_path, json.dumps(data).encode())
        except OSError:
            log.warning("could not write %s", self.error_path)

    def last_error(self) -> dict | None:
        try:
            return json.loads(self.error_path.read_text())
        except (OSError, ValueError):
            return None

    async def on_error(self, update, context) -> None:
        """Application-level error handler (errors outside our handlers)."""
        err = getattr(context, "error", None)
        try:
            from telegram.error import NetworkError

            if isinstance(err, NetworkError):  # outages are expected; PTB retries
                log.warning("network problem: %s", err)
                return
        except ImportError:  # pragma: no cover
            pass
        log.error("unhandled error: %r", err)
        self.record_error(f"{type(err).__name__}: {err}")

    # -- strangers

    async def reject_stranger(self, update, uid) -> None:
        log.info("message from unlisted Telegram ID %s", uid)
        if uid is None or not self.stranger_limiter.allow(uid):
            return
        await reply(update, f"This is a private photo frame. Your Telegram ID is {uid} — "
                            f"send it to {self.settings.owner_name}.")

    def sender_name(self, update) -> str | None:
        user = update.effective_user
        return self.settings.names.get(user.id) or getattr(user, "first_name", None) or None

    # -- commands

    @guarded()
    async def cmd_start(self, update, context):
        name = self.sender_name(update) or "there"
        await reply(update, f"Hi {name}! Send me photos and they'll appear on the family photo frame.\n"
                            f"Your Telegram ID is {update.effective_user.id}.\n"
                            f"Type /help to see what else I can do.")

    @guarded()
    async def cmd_help(self, update, context):
        lines = [
            "Send me photos (one at a time, an album, or as files, including iPhone HEIC) "
            "and they'll appear on the frame.",
            "",
            "/count – how many photos are on the frame",
            "/recent – the last 5 photos added, and by whom",
            "/undo – remove the last photo you sent (within 24 hours)",
        ]
        if self.settings.is_admin(update.effective_user.id):
            lines += ["", "Admin:", "/status – health of the frame",
                      "/pause – black screen until /resume", "/resume – start the slideshow again"]
        await reply(update, "\n".join(lines))

    @guarded()
    async def cmd_count(self, update, context):
        n = await asyncio.to_thread(self.library.count)
        await reply(update, f"There {'is' if n == 1 else 'are'} {plural(n)} on the frame.")

    @guarded()
    async def cmd_undo(self, update, context):
        async with self._process_lock:
            removed = await asyncio.to_thread(self.library.undo_last, update.effective_user.id)
            n = await asyncio.to_thread(self.library.count)
        if removed is None:
            await reply(update, "I couldn't find a photo from you in the last 24 hours.")
            return
        log.info("undo: removed %s for %s", removed["file"], update.effective_user.id)
        await reply(update, f"Removed the photo you sent {_fmt_time(removed.get('added'), self.library.tz)}. "
                            f"{on_frame(n)[1:-1].capitalize()}.")

    @guarded()
    async def cmd_recent(self, update, context):
        recent = await asyncio.to_thread(self.library.recent, 5)
        if not recent:
            await reply(update, "No photos yet. Send one!")
            return
        lines = ["Last photos added:"]
        for p in recent:
            lines.append(f"• {_fmt_time(p.get('added'), self.library.tz)} — {p.get('from') or 'unknown'}")
        await reply(update, "\n".join(lines))

    @guarded(admin=True)
    async def cmd_status(self, update, context):
        info = await asyncio.to_thread(self.status_info)
        await reply(update, info)

    def status_info(self) -> str:
        lines = ["Frame status"]
        up = f"Bot up {_fmt_duration(time.monotonic() - self.started)}"
        try:
            sys_up = float(Path("/proc/uptime").read_text().split()[0])
            up += f" (system up {_fmt_duration(sys_up)})"
        except (OSError, ValueError, IndexError):
            pass
        lines.append(up)
        lines.append(f"Temperature: {read_temperature() or 'unknown'}")
        if self.settings.fan_gpio:
            fan = read_fan()
            state = {True: "spinning", False: "off"}.get(fan, "not detected (reboot after install?)")
            lines.append(f"Fan: {state} (switches on at {self.settings.fan_temp}°C)")
        try:
            du = shutil.disk_usage(self.settings.www_dir)
            lines.append(f"Free disk: {du.free / 1e9:.1f} GB of {du.total / 1e9:.1f} GB")
        except OSError:
            lines.append("Free disk: unknown")
        archived = len(list(self.library.archive_dir.glob("*.jpg")))
        lines.append(f"Photos: {self.library.count()}" + (f" (+{archived} archived)" if archived else ""))
        lines.append(f"Paused: {'yes' if config.read_paused(self.settings) else 'no'}")
        err = self.last_error()
        lines.append(f"Last error: {err['time']} — {err['error']}" if err else "Last error: none")
        return "\n".join(lines)

    @guarded(admin=True)
    async def cmd_pause(self, update, context):
        await asyncio.to_thread(config.write_page_config, self.settings, True)
        await reply(update, "Paused. The frame shows a black screen until you send /resume.")

    @guarded(admin=True)
    async def cmd_resume(self, update, context):
        await asyncio.to_thread(config.write_page_config, self.settings, False)
        await reply(update, "Resumed. The slideshow is back on.")

    @guarded()
    async def on_text(self, update, context):
        await reply(update, "Send me a photo and it will appear on the frame. Type /help for more.")

    # -- photos

    @staticmethod
    def pick_file(msg) -> tuple[str, int | None]:
        """Return (file_id, size) of the image in a message, or raise ImageError."""
        if getattr(msg, "photo", None):
            best = max(msg.photo, key=lambda p: ((p.width or 0) * (p.height or 0), p.file_size or 0))
            return best.file_id, best.file_size
        doc = getattr(msg, "document", None)
        if doc is not None:
            mime = (doc.mime_type or "").lower()
            suffix = Path(doc.file_name or "").suffix.lower()
            if mime.startswith("image/") or suffix in SUFFIXES:
                return doc.file_id, doc.file_size
            raise UnsupportedImage("Sorry, I can only put photos on the frame "
                                   "(JPEG, PNG, WebP, GIF or HEIC). That file wasn't added.")
        if getattr(msg, "video", None) or getattr(msg, "animation", None) or getattr(msg, "video_note", None):
            raise UnsupportedImage("Sorry, the frame can only show photos, not videos.")
        raise UnsupportedImage("Sorry, I can only put photos on the frame.")

    @guarded()
    async def on_media(self, update, context):
        msg = update.effective_message
        group = getattr(msg, "media_group_id", None)
        album = None
        if group:
            album = self.albums.setdefault(group, Album())
            album.pending += 1
            album.message = msg
            if album.flush_task:
                album.flush_task.cancel()
                album.flush_task = None
        try:
            result, error = await self.ingest(msg, update, context), None
        except ImageError as exc:
            result, error = None, str(exc)
        except Exception as exc:  # download failures, disk errors, anything
            log.exception("could not add a photo")
            self.record_error(f"photo: {type(exc).__name__}: {exc}")
            result, error = None, "Sorry, something went wrong with that photo. Please try sending it again."

        if album is None:
            if result is None:
                await reply(update, error)
            elif result.status == "duplicate":
                await reply(update, f"That photo is already on the frame {on_frame(result.count)}.")
            else:
                await reply(update, f"Added ✓ {on_frame(result.count)}")
            return

        album.pending -= 1
        if result is None:
            album.failures.append(error)
        elif result.status == "duplicate":
            album.duplicates += 1
            album.count = result.count
        else:
            album.added += 1
            album.count = result.count
        if album.pending == 0:
            album.flush_task = asyncio.create_task(self._flush_album(group))

    async def ingest(self, msg, update, context) -> AddResult:
        file_id, size = self.pick_file(msg)
        if size and size > MAX_FILE_BYTES:
            raise TooLarge("That file is over 20 MB, which is too big for Telegram bots to receive. "
                           "Try sending it as a photo instead of a file.")
        async with self._process_lock:  # one photo at a time keeps memory use low
            tg_file = await context.bot.get_file(file_id)
            data = bytes(await tg_file.download_as_bytearray())
            result = await asyncio.to_thread(self.library.add, data, self.sender_name(update),
                                             update.effective_user.id)
        log.info("%s %s from %s", result.status, result.entry["file"], update.effective_user.id)
        return result

    async def _flush_album(self, group: str) -> None:
        await asyncio.sleep(self.album_wait)
        album = self.albums.pop(group, None)
        if album is None:
            return
        if album.count == 0:
            album.count = await asyncio.to_thread(self.library.count)
        parts = []
        if album.added:
            parts.append(f"Added {plural(album.added)} ✓ {on_frame(album.count)}")
        if album.duplicates:
            if album.added or album.failures:
                parts.append(f"{plural(album.duplicates)} {'was' if album.duplicates == 1 else 'were'} "
                             f"already on the frame.")
            else:
                parts.append(f"{'That photo is' if album.duplicates == 1 else 'Those photos are'} "
                             f"already on the frame {on_frame(album.count)}.")
        if album.failures:
            parts.append(f"{plural(len(album.failures))} couldn't be added: {album.failures[0]}")
        try:
            await album.message.reply_text("\n".join(parts))
        except Exception as exc:
            log.warning("could not send album reply: %s", exc)

    # -- wiring

    def build_application(self):
        from telegram.ext import Application, CommandHandler, MessageHandler, filters

        app = (Application.builder().token(self.settings.bot_token)
               .connect_timeout(20).read_timeout(60).write_timeout(60).pool_timeout(20)
               .build())
        private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
        for name in ("start", "help", "count", "undo", "recent", "status", "pause", "resume"):
            app.add_handler(CommandHandler(name, getattr(self, f"cmd_{name}"), filters=private))
        media = filters.PHOTO | filters.Document.ALL | filters.VIDEO | filters.ANIMATION | filters.VIDEO_NOTE
        app.add_handler(MessageHandler(private & media, self.on_media))
        app.add_handler(MessageHandler(private & ~media, self.on_text))  # text, unknown commands, stickers
        app.add_error_handler(self.on_error)
        return app


def read_temperature() -> str | None:
    if shutil.which("vcgencmd"):
        try:
            out = subprocess.run(["vcgencmd", "measure_temp"], capture_output=True, text=True,
                                 timeout=5).stdout
            m = re.search(r"([\d.]+)", out)
            if m:
                return f"{float(m.group(1)):.1f}°C"
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    try:
        milli = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip())
        return f"{milli / 1000:.1f}°C"
    except (OSError, ValueError):
        return None


def read_fan(thermal: Path = Path("/sys/class/thermal")) -> bool | None:
    """True/False if the gpio-fan cooling device is on/off, None if absent."""
    for dev in sorted(thermal.glob("cooling_device*")):
        try:
            if "fan" in (dev / "type").read_text():
                return int((dev / "cur_state").read_text().strip()) > 0
        except (OSError, ValueError):
            continue
    return None


def setup_logging(token: str) -> None:
    handler = logging.StreamHandler(sys.stdout)  # journald adds timestamps
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactFilter(token))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # httpx logs every request URL at INFO, and Bot API URLs contain the token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def main() -> int:
    settings = Settings.load()
    setup_logging(settings.bot_token)
    if not settings.bot_token or ":" not in settings.bot_token:
        log.error("BOT_TOKEN is missing in %s. Fill it in, then: sudo systemctl restart frame-bot",
                  os.environ.get("FRAME_ENV", settings.frame_dir / "bot" / ".env"))
        return EX_CONFIG
    if not settings.allowed_ids and not settings.admin_ids:
        log.warning("ALLOWED_IDS is empty: nobody can add photos yet (strangers are told their ID)")
    bot = FrameBot(settings)
    log.info("starting: %d photos, %d allowed senders", bot.library.count(),
             len(settings.allowed_ids | settings.admin_ids))
    app = bot.build_application()
    # bootstrap_retries=-1: keep retrying startup calls during outages.
    app.run_polling(allowed_updates=["message"], bootstrap_retries=-1, drop_pending_updates=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
