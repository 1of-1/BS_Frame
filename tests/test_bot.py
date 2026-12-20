"""Bot tests: handlers called with fakes. Nothing here contacts Telegram."""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from frame import bot as botmod
from frame.bot import FrameBot, RateLimiter, RedactFilter
from frame.config import Settings
from imgutil import jpeg_with_orientation, to_bytes, unique_jpeg, upright

MOM, DAD, ADMIN, STRANGER = 111, 222, 999, 555


class FakeMessage:
    def __init__(self, photo=None, document=None, video=None, media_group_id=None, text=None):
        self.photo = photo or []
        self.document = document
        self.video = video
        self.animation = None
        self.video_note = None
        self.media_group_id = media_group_id
        self.text = text
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class FakeUpdate:
    def __init__(self, uid, message=None, chat_type="private", first_name="Someone"):
        self.effective_user = SimpleNamespace(id=uid, first_name=first_name)
        self.effective_chat = SimpleNamespace(id=uid, type=chat_type)
        self.effective_message = message or FakeMessage()


class FakeTgFile:
    def __init__(self, data):
        self.data = data

    async def download_as_bytearray(self):
        if isinstance(self.data, Exception):
            raise self.data
        return bytearray(self.data)


class FakeBot:
    def __init__(self):
        self.files = {}
        self.requested = []

    async def get_file(self, file_id):
        self.requested.append(file_id)
        value = self.files[file_id]
        if isinstance(value, Exception) and not isinstance(value, ConnectionError):
            raise value
        return FakeTgFile(value)


@pytest.fixture
def env(tmp_path):
    settings = Settings(bot_token="123456:SECRET-token", allowed_ids=frozenset({MOM, DAD}),
                        admin_ids=frozenset({ADMIN}), names={MOM: "Mom"}, frame_dir=tmp_path,
                        tz="America/New_York")
    fb = FrameBot(settings, album_wait=0.05)
    ctx = SimpleNamespace(bot=FakeBot())
    return SimpleNamespace(fb=fb, ctx=ctx, settings=settings, tmp=tmp_path)


def run(coro):
    return asyncio.run(coro)


def photo_msg(env, file_id, data, group=None):
    env.ctx.bot.files[file_id] = data
    sizes = [SimpleNamespace(file_id=f"{file_id}-thumb", width=90, height=60, file_size=1000),
             SimpleNamespace(file_id=file_id, width=1280, height=853, file_size=len(data) if isinstance(data, bytes) else 1),
             SimpleNamespace(file_id=f"{file_id}-mid", width=320, height=213, file_size=5000)]
    return FakeMessage(photo=sizes, media_group_id=group)


def doc_msg(env, file_id, data, name, mime, size=None):
    env.ctx.bot.files[file_id] = data
    doc = SimpleNamespace(file_id=file_id, file_name=name, mime_type=mime,
                          file_size=size if size is not None else len(data))
    return FakeMessage(document=doc)


# ---------------------------------------------------------------- allowlist

def test_stranger_gets_their_id_and_nothing_else(env):
    msg = photo_msg(env, "p1", unique_jpeg(1))
    run(env.fb.on_media(FakeUpdate(STRANGER, msg), env.ctx))
    assert msg.replies == ["This is a private photo frame. Your Telegram ID is 555 — send it to Grant."]
    assert env.ctx.bot.requested == [], "never downloads a stranger's file"
    assert env.fb.library.count() == 0


def test_stranger_replies_are_rate_limited(env):
    replies = []
    for handler in (env.fb.cmd_start, env.fb.on_text, env.fb.cmd_count, env.fb.cmd_status):
        msg = FakeMessage(text="hi")
        run(handler(FakeUpdate(STRANGER, msg), env.ctx))
        replies += msg.replies
    assert len(replies) == 1


def test_rate_limiter_global_cap_and_window():
    now = [0.0]
    rl = RateLimiter(per_key=600, global_max=3, window=3600, clock=lambda: now[0])
    assert [rl.allow(k) for k in (1, 1, 2, 3, 4)] == [True, False, True, True, False]
    now[0] = 3601
    assert rl.allow(1) and rl.allow(4)


def test_group_chats_are_ignored(env):
    msg = photo_msg(env, "p1", unique_jpeg(1))
    run(env.fb.on_media(FakeUpdate(MOM, msg, chat_type="group"), env.ctx))
    assert msg.replies == [] and env.fb.library.count() == 0


def test_start_shows_sender_id(env):
    msg = FakeMessage(text="/start")
    run(env.fb.cmd_start(FakeUpdate(MOM, msg), env.ctx))
    assert "Hi Mom" in msg.replies[0] and "111" in msg.replies[0]


def test_help_hides_admin_commands_from_family(env):
    m1, m2 = FakeMessage(), FakeMessage()
    run(env.fb.cmd_help(FakeUpdate(MOM, m1), env.ctx))
    run(env.fb.cmd_help(FakeUpdate(ADMIN, m2), env.ctx))
    assert "/undo" in m1.replies[0] and "/status" not in m1.replies[0]
    assert "/status" in m2.replies[0]


# ---------------------------------------------------------------- photos

def test_photo_is_added_using_largest_size(env):
    msg = photo_msg(env, "p1", unique_jpeg(1))
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert env.ctx.bot.requested == ["p1"]
    assert msg.replies == ["Added ✓ (1 photo on the frame)"]
    entry = env.fb.library.photos()[0]
    assert entry["from"] == "Mom" and entry["from_id"] == MOM


def test_unnamed_sender_uses_first_name(env):
    msg = photo_msg(env, "p1", unique_jpeg(1))
    run(env.fb.on_media(FakeUpdate(DAD, msg, first_name="Robert"), env.ctx))
    assert env.fb.library.photos()[0]["from"] == "Robert"


def test_duplicate_photo_is_reported(env):
    data = unique_jpeg(1)
    run(env.fb.on_media(FakeUpdate(MOM, photo_msg(env, "a", data)), env.ctx))
    msg = photo_msg(env, "b", data)
    run(env.fb.on_media(FakeUpdate(DAD, msg), env.ctx))
    assert msg.replies == ["That photo is already on the frame (1 photo on the frame)."]


def test_heic_document_is_accepted(env):
    import pillow_heif
    pillow_heif.register_heif_opener()
    msg = doc_msg(env, "h1", to_bytes(upright(), "HEIF"), "IMG_0001.HEIC", "image/heic")
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert msg.replies == ["Added ✓ (1 photo on the frame)"]


def test_image_document_without_mime_uses_extension(env):
    msg = doc_msg(env, "j1", jpeg_with_orientation(6), "photo.jpg", None)
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert msg.replies[0].startswith("Added ✓")


def test_non_image_document_is_rejected_without_download(env):
    msg = doc_msg(env, "d1", b"%PDF-1.4", "letter.pdf", "application/pdf")
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert env.ctx.bot.requested == []
    assert "only put photos" in msg.replies[0]


def test_image_named_file_that_is_not_an_image(env):
    msg = doc_msg(env, "d2", b"hello world", "fake.jpg", "image/jpeg")
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert "isn't a photo the frame can show" in msg.replies[0]
    assert env.fb.library.count() == 0


def test_video_is_rejected(env):
    msg = FakeMessage(video=SimpleNamespace(file_id="v"))
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert "not videos" in msg.replies[0]


def test_oversized_file_rejected_before_download(env):
    msg = doc_msg(env, "big", b"x", "huge.jpg", "image/jpeg", size=25 * 1024 * 1024)
    run(env.fb.on_media(FakeUpdate(MOM, msg), env.ctx))
    assert env.ctx.bot.requested == [] and "20 MB" in msg.replies[0]


def test_album_gets_one_reply_with_totals(env):
    async def scenario():
        dup = unique_jpeg(1)
        await env.fb.on_media(FakeUpdate(MOM, photo_msg(env, "pre", dup)), env.ctx)
        msgs = [photo_msg(env, "a1", unique_jpeg(2), group="G"),
                photo_msg(env, "a2", unique_jpeg(3), group="G"),
                photo_msg(env, "a3", dup, group="G"),
                photo_msg(env, "a4", b"\xff\xd8 broken", group="G"),
                photo_msg(env, "a5", unique_jpeg(4), group="G")]
        for m in msgs:
            await env.fb.on_media(FakeUpdate(MOM, m), env.ctx)
        await asyncio.sleep(0.3)
        return msgs

    msgs = run(scenario())
    replies = [r for m in msgs for r in m.replies]
    assert len(replies) == 1, replies
    text = replies[0]
    assert text.startswith("Added 3 photos ✓ (4 photos on the frame)")
    assert "1 photo was already on the frame." in text
    assert "1 photo couldn't be added" in text
    assert env.fb.albums == {}


def test_album_of_only_duplicates(env):
    async def scenario():
        data = unique_jpeg(1)
        await env.fb.on_media(FakeUpdate(MOM, photo_msg(env, "pre", data)), env.ctx)
        m1, m2 = photo_msg(env, "x1", data, group="D"), photo_msg(env, "x2", data, group="D")
        for m in (m1, m2):
            await env.fb.on_media(FakeUpdate(MOM, m), env.ctx)
        await asyncio.sleep(0.3)
        return m1.replies + m2.replies

    assert run(scenario()) == ["Those photos are already on the frame (1 photo on the frame)."]


# ---------------------------------------------------------------- commands

def test_undo_removes_only_senders_last_photo(env):
    run(env.fb.on_media(FakeUpdate(MOM, photo_msg(env, "m1", unique_jpeg(1))), env.ctx))
    run(env.fb.on_media(FakeUpdate(MOM, photo_msg(env, "m2", unique_jpeg(2))), env.ctx))
    run(env.fb.on_media(FakeUpdate(DAD, photo_msg(env, "d1", unique_jpeg(3))), env.ctx))
    first = env.fb.library.photos()[0]["file"]
    msg = FakeMessage()
    run(env.fb.cmd_undo(FakeUpdate(MOM, msg), env.ctx))
    assert msg.replies[0].startswith("Removed the photo you sent") and "2 photos on the frame" in msg.replies[0]
    files = [p["file"] for p in env.fb.library.photos()]
    assert len(files) == 2 and first in files
    run(env.fb.cmd_undo(FakeUpdate(MOM, FakeMessage()), env.ctx))
    msg = FakeMessage()
    run(env.fb.cmd_undo(FakeUpdate(MOM, msg), env.ctx))
    assert msg.replies == ["I couldn't find a photo from you in the last 24 hours."]
    assert [p["from"] for p in env.fb.library.photos()] == ["Someone"]


def test_count_and_recent(env):
    msg = FakeMessage()
    run(env.fb.cmd_recent(FakeUpdate(MOM, msg), env.ctx))
    assert msg.replies == ["No photos yet. Send one!"]
    for i, uid in enumerate((MOM, DAD, MOM)):
        run(env.fb.on_media(FakeUpdate(uid, photo_msg(env, f"r{i}", unique_jpeg(i)), first_name="Dad"), env.ctx))
    msg = FakeMessage()
    run(env.fb.cmd_count(FakeUpdate(DAD, msg), env.ctx))
    assert msg.replies == ["There are 3 photos on the frame."]
    msg = FakeMessage()
    run(env.fb.cmd_recent(FakeUpdate(DAD, msg), env.ctx))
    lines = msg.replies[0].splitlines()
    assert lines[0] == "Last photos added:" and len(lines) == 4
    assert lines[1].endswith("— Mom") and lines[2].endswith("— Dad")


@pytest.mark.parametrize("cmd", ["cmd_status", "cmd_pause", "cmd_resume"])
def test_admin_commands_refuse_family(env, cmd):
    msg = FakeMessage()
    run(getattr(env.fb, cmd)(FakeUpdate(MOM, msg), env.ctx))
    assert msg.replies == ["Sorry, that command is only for the frame's admins."]
    assert not (env.tmp / "www" / "config.json").exists()


def test_status_for_admin(env):
    run(env.fb.on_media(FakeUpdate(MOM, photo_msg(env, "s1", unique_jpeg(1))), env.ctx))
    msg = FakeMessage()
    run(env.fb.cmd_status(FakeUpdate(ADMIN, msg), env.ctx))
    text = msg.replies[0]
    for needle in ("Frame status", "Bot up", "Temperature:", "Free disk:", "Photos: 1", "Paused: no",
                   "Last error: none"):
        assert needle in text, needle


def test_pause_and_resume_toggle_config(env):
    cfg = env.tmp / "www" / "config.json"
    run(env.fb.cmd_pause(FakeUpdate(ADMIN, FakeMessage()), env.ctx))
    assert json.loads(cfg.read_text())["paused"] is True
    msg = FakeMessage()
    run(env.fb.cmd_status(FakeUpdate(ADMIN, msg), env.ctx))
    assert "Paused: yes" in msg.replies[0]
    run(env.fb.cmd_resume(FakeUpdate(ADMIN, FakeMessage()), env.ctx))
    assert json.loads(cfg.read_text())["paused"] is False


# ---------------------------------------------------------------- resilience

def test_download_failure_is_isolated(env):
    bad = photo_msg(env, "bad", RuntimeError("Telegram hiccup"))
    run(env.fb.on_media(FakeUpdate(MOM, bad), env.ctx))
    assert "something went wrong" in bad.replies[0]
    err = env.fb.last_error()
    assert err and "Telegram hiccup" in err["error"]
    good = photo_msg(env, "good", unique_jpeg(9))
    run(env.fb.on_media(FakeUpdate(MOM, good), env.ctx))
    assert good.replies == ["Added ✓ (1 photo on the frame)"]


def test_unexpected_handler_crash_is_contained(env, monkeypatch):
    def explode():
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(env.fb.library, "count", explode)
    msg = FakeMessage()
    run(env.fb.cmd_count(FakeUpdate(MOM, msg), env.ctx))  # must not raise
    assert "something went wrong" in msg.replies[0]
    assert "disk on fire" in env.fb.last_error()["error"]


def test_error_text_never_contains_token(env):
    env.fb.record_error("failed calling https://api.telegram.org/bot123456:SECRET-token/getMe")
    assert "SECRET" not in json.dumps(env.fb.last_error())


def test_network_errors_are_not_recorded_as_last_error(env):
    from telegram.error import NetworkError
    run(env.fb.on_error(None, SimpleNamespace(error=NetworkError("offline"))))
    assert env.fb.last_error() is None
    run(env.fb.on_error(None, SimpleNamespace(error=ValueError("boom"))))
    assert "boom" in env.fb.last_error()["error"]


def test_log_redaction(caplog):
    logger = logging.getLogger("redact-test")
    f = RedactFilter("123456:SECRET-token")
    logger.addFilter(f)
    with caplog.at_level(logging.INFO, logger="redact-test"):
        logger.info("GET https://api.telegram.org/bot%s/getUpdates", "123456:SECRET-token")
    assert "SECRET" not in caplog.text and "<BOT_TOKEN>" in caplog.text
    logger.removeFilter(f)


def test_setup_logging_quiets_httpx():
    botmod.setup_logging("123:abc")
    assert logging.getLogger("httpx").level == logging.WARNING


def test_application_wiring_without_network(env):
    app = env.fb.build_application()  # builds handlers; makes no requests
    handlers = app.handlers[0]
    commands = {c for h in handlers for c in getattr(h, "commands", ())}
    assert {"start", "help", "count", "undo", "recent", "status", "pause", "resume"} <= commands
    assert len(app.error_handlers) == 1


def test_main_exits_with_config_error_without_token(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME_DIR", str(tmp_path))
    monkeypatch.setenv("FRAME_ENV", str(tmp_path / "missing.env"))
    assert botmod.main() == botmod.EX_CONFIG


def test_read_fan_and_status_line(env, tmp_path, monkeypatch):
    thermal = tmp_path / "thermal"
    assert botmod.read_fan(thermal) is None
    for i, (kind, state) in enumerate((("cpu-cooling", "0"), ("gpio-fan", "1"))):
        dev = thermal / f"cooling_device{i}"
        dev.mkdir(parents=True)
        (dev / "type").write_text(kind + "\n")
        (dev / "cur_state").write_text(state + "\n")
    assert botmod.read_fan(thermal) is True
    (thermal / "cooling_device1" / "cur_state").write_text("0\n")
    assert botmod.read_fan(thermal) is False

    monkeypatch.setattr(botmod, "read_fan", lambda: True)
    msg = FakeMessage()
    run(env.fb.cmd_status(FakeUpdate(ADMIN, msg), env.ctx))
    assert "Fan: spinning (switches on at 65°C)" in msg.replies[0]
    monkeypatch.setattr(botmod, "read_fan", lambda: None)
    msg = FakeMessage()
    run(env.fb.cmd_status(FakeUpdate(ADMIN, msg), env.ctx))
    assert "Fan: not detected" in msg.replies[0]
