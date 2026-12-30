import json

from frame import config
from frame.config import Settings, parse_quiet_hours


def write_env(tmp_path, text):
    (tmp_path / "bot").mkdir(exist_ok=True)
    env = tmp_path / "bot" / ".env"
    env.write_text(text)
    return env


def test_defaults_without_env(tmp_path):
    s = Settings.load(base=tmp_path)
    assert s.bot_token == "" and s.slide_seconds == 30 and s.quiet_hours == ("23:00", "07:00")
    assert s.display_power == "uhubctl" and s.rotate == 0 and s.captions is False


def test_parses_example_env(tmp_path):
    from pathlib import Path
    example = Path(config.DEFAULT_FRAME_DIR, "bot", ".env.example").read_text()
    s = Settings.load(write_env(tmp_path, example), base=tmp_path)
    assert s.slide_seconds == 30 and s.fade_seconds == 2 and s.max_edge == 1600
    assert s.tz == "America/New_York"
    assert s.display_power == "uhubctl" and s.force_hotplug == 1


def test_parses_values_quotes_and_comments(tmp_path):
    env = write_env(tmp_path, """
# comment
export BOT_TOKEN="123:abc"
ALLOWED_IDS=111, 222 ,x
ADMIN_IDS=333
NAMES=111=Mom,222=Uncle Bob, bad
SLIDE_SECONDS=12   # trailing comment
FADE_SECONDS=20
QUIET_HOURS=22:30-6:15
DISPLAY_POWER=UHUBCTL
ROTATE=180
CAPTIONS=on
""")
    s = Settings.load(env, base=tmp_path)
    assert s.bot_token == "123:abc"
    assert s.allowed_ids == {111, 222} and s.admin_ids == {333}
    assert s.names == {111: "Mom", 222: "Uncle Bob"}
    assert s.slide_seconds == 12 and s.fade_seconds == 6  # fade capped at half a slide
    assert s.quiet_hours == ("22:30", "06:15")
    assert s.display_power == "uhubctl" and s.rotate == 180 and s.captions
    assert s.is_allowed(333) and s.is_admin(333) and not s.is_admin(111) and not s.is_allowed(999)


def test_bad_values_fall_back(tmp_path):
    env = write_env(tmp_path, "SLIDE_SECONDS=abc\nROTATE=45\nDISPLAY_POWER=hdmi\nQUIET_HOURS=late\nMAX_EDGE=5\n")
    s = Settings.load(env, base=tmp_path)
    assert s.slide_seconds == 30 and s.rotate == 0 and s.display_power == "uhubctl"
    assert s.quiet_hours == ("23:00", "07:00") and s.max_edge == 1600


def test_quiet_hours_off():
    assert parse_quiet_hours("off") is None and parse_quiet_hours("") is None
    assert parse_quiet_hours("07:00-07:00") is None


def test_page_config_preserves_paused(tmp_path):
    s = Settings.load(base=tmp_path)
    config.write_page_config(s, paused=True)
    config.write_page_config(s)  # re-render (install.sh) keeps the flag
    data = json.loads((tmp_path / "www" / "config.json").read_text())
    assert data["paused"] is True and data["slide_seconds"] == 30 and data["quiet_hours"] == "23:00-07:00"
    config.write_page_config(s, paused=False)
    assert config.read_paused(s) is False


def test_render_cli_writes_shell_env(tmp_path, capsys):
    write_env(tmp_path, "NAMES=1=Aunt May's\nQUIET_HOURS=off\n")
    assert config.main(["--frame-dir", str(tmp_path), "render"]) == 0
    env = (tmp_path / "state" / "frame.env").read_text()
    assert "QUIET_START=''" in env and "DISPLAY_POWER=uhubctl" in env and "FORCE_HOTPLUG=1" in env
    assert config.main(["--frame-dir", str(tmp_path), "get", "bot_token"]) == 0
    assert config.main(["--frame-dir", str(tmp_path), "get", "allowed_ids"]) == 0


# ---------------------------------------------------------------- HDMI signal

CMDLINE = "console=serial0,115200 console=tty1 root=PARTUUID=4b1e2c3d-02 rootfstype=ext4 rootwait quiet splash\n"


def test_hdmi_hold_follows_the_output(tmp_path):
    def value(text):
        return Settings.load(write_env(tmp_path, text), base=tmp_path).force_hotplug
    assert value("") == 1 and value("HDMI_HOLD=\n") == 1
    assert value("OUTPUT=HDMI-A-2\n") == 2
    assert value("HDMI_HOLD=off\n") == 0
    assert value("OUTPUT=DSI-1\n") == 0  # not an HDMI port: nothing to hold


def test_cmdline_gets_the_setting_once_and_gives_it_back():
    once = config.render_cmdline(CMDLINE, 1)
    assert once == CMDLINE.rstrip("\n") + " vc4.force_hotplug=1\n"
    assert config.render_cmdline(once, 1) == once
    assert config.render_cmdline(once, 0) == CMDLINE
    assert config.render_cmdline(CMDLINE, 0) == CMDLINE


def test_cmdline_stays_on_one_line():
    for text in (CMDLINE.rstrip("\n"), CMDLINE.replace("\n", " \n"), CMDLINE.replace("\n", "\r\n")):
        first = config.render_cmdline(text, 1).split("\n")[0]
        assert first.endswith("quiet splash vc4.force_hotplug=1"), repr(text)


def test_cmdline_respects_what_is_already_there():
    both = CMDLINE.replace("\n", " vc4.force_hotplug=3\n")  # someone holds both ports
    assert config.render_cmdline(both, 1) == both
    other = CMDLINE.replace("console=tty1", "vc4.force_hotplug=2 console=tty1")
    assert config.render_cmdline(other, 1) == CMDLINE.replace("\n", " vc4.force_hotplug=3\n")
    zero = CMDLINE.replace("\n", " vc4.force_hotplug=0 vc4.force_hotplug=oops\n")
    assert config.render_cmdline(zero, 1) == CMDLINE.replace("\n", " vc4.force_hotplug=1\n")


def test_cmdline_that_looks_wrong_is_left_alone():
    for text in ("", "\n", "quiet splash\n", "\nroot=PARTUUID=x\n"):
        assert config.render_cmdline(text, 1) == text


def test_cmdline_cli(tmp_path, capsys):
    path = tmp_path / "cmdline.txt"
    path.write_text(CMDLINE)
    assert config.main(["--frame-dir", str(tmp_path), "cmdline", str(path)]) == 0
    out = capsys.readouterr().out
    assert out.endswith(" vc4.force_hotplug=1\n") and path.read_text() == CMDLINE
    path.write_text(out)
    assert config.main(["--frame-dir", str(tmp_path), "cmdline", "--remove", str(path)]) == 0
    assert capsys.readouterr().out == CMDLINE


# ---------------------------------------------------------------- case fan

from frame.config import FAN_BEGIN, FAN_DISABLED, render_boot_config

STOCK = """# For more options and information see
# http://rptl.io/configtxt
dtparam=audio=on
camera_auto_detect=1
display_auto_detect=1
dtoverlay=vc4-kms-v3d
max_framebuffers=2
arm_64bit=1

[cm4]
otg_mode=1

[all]
"""


def test_fan_settings_parse(tmp_path):
    s = Settings.load(base=tmp_path)
    assert s.fan_gpio == 14 and s.fan_temp == 65
    s = Settings.load(write_env(tmp_path, "FAN_GPIO=18\nFAN_TEMP=70\n"), base=tmp_path)
    assert s.fan_gpio == 18 and s.fan_temp == 70
    s = Settings.load(write_env(tmp_path, "FAN_GPIO=off\nFAN_TEMP=120\n"), base=tmp_path)
    assert s.fan_gpio == 0 and s.fan_temp == 65
    s = Settings.load(write_env(tmp_path, "FAN_GPIO=99\n"), base=tmp_path)
    assert s.fan_gpio == 14


def test_fan_block_appended_under_all_and_idempotent():
    once = render_boot_config(STOCK, 14, 65)
    assert once.startswith(STOCK.rstrip("\n"))
    assert once.endswith(f"\n\n{FAN_BEGIN}\n[all]\ndtoverlay=gpio-fan,gpiopin=14,temp=65000\n# END photo frame fan\n")
    assert render_boot_config(once, 14, 65) == once
    changed = render_boot_config(once, 14, 70)
    assert "temp=70000" in changed and "temp=65000" not in changed and changed.count(FAN_BEGIN) == 1


def test_existing_raspi_config_fan_line_is_replaced_then_restored():
    text = STOCK + "dtoverlay=gpio-fan,gpiopin=14,temp=80000\n"
    ours = render_boot_config(text, 14, 65)
    assert f"{FAN_DISABLED}dtoverlay=gpio-fan,gpiopin=14,temp=80000" in ours
    active = [line for line in ours.splitlines() if line.startswith("dtoverlay=gpio-fan")]
    assert active == ["dtoverlay=gpio-fan,gpiopin=14,temp=65000"]
    assert render_boot_config(ours, 14, 65) == ours
    removed = render_boot_config(ours, 0, 65)
    assert FAN_BEGIN not in removed and FAN_DISABLED not in removed
    assert removed == text


def test_fan_off_leaves_stock_config_alone():
    assert render_boot_config(STOCK, 0, 65) == STOCK


def test_bootconfig_cli(tmp_path, capsys):
    cfg = tmp_path / "config.txt"
    cfg.write_text(STOCK)
    write_env(tmp_path, "FAN_TEMP=60\n")
    assert config.main(["--frame-dir", str(tmp_path), "bootconfig", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "dtoverlay=gpio-fan,gpiopin=14,temp=60000" in out
    cfg.write_text(out)
    assert config.main(["--frame-dir", str(tmp_path), "bootconfig", "--remove", str(cfg)]) == 0
    assert capsys.readouterr().out == STOCK
