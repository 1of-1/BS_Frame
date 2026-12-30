"""Shell scripts: shellcheck, installer dry run, unit verification, and the
display / kiosk / ingest scripts run against fakes."""

import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = sorted([*ROOT.glob("scripts/*.sh"), ROOT / "scripts" / "ingest", ROOT / "system" / "kiosk.sh"])
VENV_BIN = Path(sys.executable).parent


def sh(*args, env=None, cwd=ROOT, timeout=120):
    full_env = {**os.environ, **(env or {})}
    return subprocess.run(list(map(str, args)), capture_output=True, text=True, env=full_env,
                          cwd=cwd, timeout=timeout)


def git_status():
    return sh("git", "status", "--porcelain", "--ignored").stdout


def shellcheck_bin():
    return shutil.which("shellcheck", path=f"{VENV_BIN}{os.pathsep}{os.environ.get('PATH', '')}")


# ---------------------------------------------------------------- static checks

def test_scripts_are_executable():
    for script in SCRIPTS:
        assert script.stat().st_mode & stat.S_IXUSR, f"{script} is not executable"


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: str(p.relative_to(ROOT)))
def test_shellcheck(script):
    exe = shellcheck_bin()
    if not exe:
        pytest.fail("shellcheck not found (pip install -r requirements-dev.txt)")
    res = sh(exe, "--shell=bash", "--severity=style", script)
    assert res.returncode == 0, res.stdout + res.stderr


# ---------------------------------------------------------------- installer

def test_install_dry_run_changes_nothing():
    before = git_status()
    res = sh("bash", ROOT / "scripts" / "install.sh", "--dry-run")
    assert res.returncode == 0, res.stdout + res.stderr
    out = res.stdout
    for needle in ("System packages", "python3-venv", "wlopm", "uhubctl", "Python environment",
                   "www/config.json", "frame-web.service", "frame-bot.service", "frame-display.timer",
                   "OnCalendar=*-*-* 23:00:00", "OnCalendar=*-*-* 07:00:00", "labwc/autostart",
                   "system/kiosk.sh &", "wifi.powersave = 2", "SystemMaxUse=50M", "Still to do",
                   "BOT_TOKEN"):
        assert needle in out, f"dry run output lacks {needle!r}"
    assert "127.0.0.1" in out and "0.0.0.0" not in out
    assert git_status() == before, "dry run must not touch the checkout"
    assert not Path("/etc/systemd/system/frame-web.service").exists()


def test_install_refuses_root_without_dry_run():
    if os.geteuid() != 0:
        pytest.skip("only meaningful as root")
    res = sh("bash", ROOT / "scripts" / "install.sh")
    assert res.returncode == 1 and "normal user" in res.stderr


def test_install_quiet_hours_off_renders_boot_only_timer(tmp_path):
    env_file = tmp_path / "test.env"
    env_file.write_text("QUIET_HOURS=off\n")
    res = sh("bash", ROOT / "scripts" / "install.sh", "--render-units", tmp_path / "units",
             env={"FRAME_ENV": str(env_file)})
    assert res.returncode == 0, res.stderr
    timer = (tmp_path / "units" / "frame-display.timer").read_text()
    assert not [line for line in timer.splitlines() if line.startswith("OnCalendar=")]
    assert "QUIET_HOURS is off" in timer
    assert "OnBootSec=90s" in timer


def test_install_dry_run_holds_the_hdmi_signal(tmp_path):
    cmdline = tmp_path / "cmdline.txt"
    cmdline.write_text("console=tty1 root=PARTUUID=abc-02 rootwait quiet\n")
    before = cmdline.read_text()
    res = sh("bash", ROOT / "scripts" / "install.sh", "--dry-run", env={"BOOT_CMDLINE": str(cmdline)})
    assert res.returncode == 0, res.stderr
    assert "+console=tty1 root=PARTUUID=abc-02 rootwait quiet vc4.force_hotplug=1" in res.stdout
    assert cmdline.read_text() == before, "dry run must not touch cmdline.txt"

    cmdline.write_text(before.replace("\n", " vc4.force_hotplug=1\n"))
    res = sh("bash", ROOT / "scripts" / "install.sh", "--dry-run", env={"BOOT_CMDLINE": str(cmdline)})
    assert f"unchanged: {cmdline}" in res.stdout
    res = sh("bash", ROOT / "scripts" / "uninstall.sh", "--dry-run", env={"BOOT_CMDLINE": str(cmdline)})
    assert f"Removed the HDMI setting from {cmdline}" in res.stdout


def test_install_points_out_the_old_night_mode(tmp_path):
    env_file = tmp_path / "test.env"
    for mode, expected in (("wlopm", True), ("uhubctl", False), ("overlay", False)):
        env_file.write_text(f"DISPLAY_POWER={mode}\n")
        res = sh("bash", ROOT / "scripts" / "install.sh", "--dry-run", env={"FRAME_ENV": str(env_file)})
        assert res.returncode == 0, res.stderr
        assert ("some screens never wake from" in res.stdout) is expected, mode


def test_night_mode_is_retried_when_the_screen_does_not_switch(rendered_units):
    unit = (rendered_units / "frame-display.service").read_text()
    assert "Restart=on-failure" in unit and "RestartSec=60" in unit


@pytest.fixture(scope="module")
def rendered_units(tmp_path_factory):
    out = tmp_path_factory.mktemp("units")
    res = sh("bash", ROOT / "scripts" / "install.sh", "--render-units", out)
    assert res.returncode == 0, res.stderr
    return out


def test_rendered_units_have_real_paths(rendered_units):
    for unit in rendered_units.iterdir():
        text = unit.read_text()
        assert "@" not in text.replace("@BotFather", ""), f"unrendered placeholder in {unit.name}"
    web = (rendered_units / "frame-web.service").read_text()
    assert f"--root {ROOT}/www --host 127.0.0.1 --port 8080" in web
    assert "IPAddressDeny=any" in web


def test_systemd_analyze_verify(rendered_units):
    exe = shutil.which("systemd-analyze")
    if not exe:
        pytest.skip("systemd-analyze not available")
    if not (ROOT / ".venv" / "bin" / "python").exists():
        pytest.skip("verify checks ExecStart exists; needs the repo .venv")
    units = sorted(rendered_units.iterdir())
    res = sh(exe, "verify", "--man=no", *units)
    assert res.returncode == 0, res.stdout + res.stderr


def test_update_dry_run():
    res = sh("bash", ROOT / "scripts" / "update.sh", "--dry-run")
    assert res.returncode == 0, res.stderr
    assert "git" in res.stdout and "pull --ff-only" in res.stdout and "Photo frame installer" in res.stdout


def test_uninstall_dry_run():
    before = git_status()
    res = sh("bash", ROOT / "scripts" / "uninstall.sh", "--dry-run")
    assert res.returncode == 0, res.stderr
    assert "disable --now frame-bot.service" in res.stdout and "Kept:" in res.stdout
    assert git_status() == before


def test_healthcheck_runs():
    res = sh("bash", ROOT / "scripts" / "healthcheck.sh")
    assert res.returncode in (0, 1), res.stderr
    for needle in ("Photo frame health", "photos", "disk", "bot last error"):
        assert needle in res.stdout


# ---------------------------------------------------------------- display.sh

@pytest.fixture
def frame_env(tmp_path):
    def make(**values):
        base = {"DISPLAY_POWER": "wlopm", "OUTPUT": "HDMI-A-1", "QUIET_START": "23:00", "QUIET_END": "07:00"}
        base.update(values)
        path = tmp_path / "frame.env"
        path.write_text("".join(f"{k}='{v}'\n" for k, v in base.items()))
        return str(path)
    return make


@pytest.mark.parametrize("now,expected", [("23:30", "--off"), ("06:59", "--off"), ("07:00", "--on"),
                                          ("12:00", "--on"), ("23:00", "--off"), ("00:00", "--off")])
def test_display_auto_wlopm(frame_env, now, expected):
    res = sh("bash", ROOT / "scripts" / "display.sh", "auto", "--dry-run",
             env={"FRAME_ENV_SH": frame_env(), "FRAME_NOW": now})
    assert res.returncode == 0, res.stderr
    assert f"wlopm {expected} HDMI-A-1" in res.stdout


def test_display_daytime_quiet_hours(frame_env):
    env = {"FRAME_ENV_SH": frame_env(QUIET_START="09:00", QUIET_END="17:00")}
    assert "--off" in sh("bash", ROOT / "scripts" / "display.sh", "auto", "--dry-run",
                         env={**env, "FRAME_NOW": "12:00"}).stdout
    assert "--on" in sh("bash", ROOT / "scripts" / "display.sh", "auto", "--dry-run",
                        env={**env, "FRAME_NOW": "08:00"}).stdout


def test_display_uhubctl(frame_env):
    res = sh("bash", ROOT / "scripts" / "display.sh", "off", "--dry-run",
             env={"FRAME_ENV_SH": frame_env(DISPLAY_POWER="uhubctl")})
    assert "uhubctl -l 1-1 -a off" in res.stdout


def test_display_overlay_and_quiet_off(frame_env):
    res = sh("bash", ROOT / "scripts" / "display.sh", "auto", "--dry-run",
             env={"FRAME_ENV_SH": frame_env(DISPLAY_POWER="overlay"), "FRAME_NOW": "23:30"})
    assert res.returncode == 0 and "nothing to switch" in res.stdout
    res = sh("bash", ROOT / "scripts" / "display.sh", "auto", "--dry-run",
             env={"FRAME_ENV_SH": frame_env(QUIET_START="", QUIET_END=""), "FRAME_NOW": "23:30"})
    assert "wlopm --on" in res.stdout


@pytest.fixture
def desk(tmp_path, frame_env):
    """display.sh for real, with stand-ins for the desktop session, wlopm,
    uhubctl and wlr-randr. Both power tools exit 0 whatever happens, as the
    real ones do."""
    if os.geteuid() != 0:
        pytest.skip("needs root to create /run/user/<uid>")
    import socket
    fakebin, sysfs, log = tmp_path / "bin", tmp_path / "sys", tmp_path / "calls.log"
    fakebin.mkdir()
    for name in ("block", "net"):
        (sysfs / "class" / name).mkdir(parents=True)
    usb, output, stuck = tmp_path / "usb", tmp_path / "output", tmp_path / "stuck"
    usb.write_text("on")
    output.write_text("on")
    tools = {
        "wlopm": f"""
            [ $# = 0 ] || echo "wlopm $WAYLAND_DISPLAY $XDG_RUNTIME_DIR $*" >>{log}
            [ -s {output} ] || {{ [ $# = 0 ] || echo "ERROR: Output '$2' does not exist." >&2; exit 0; }}
            case "$1" in --on) printf on >{output} ;; --off) printf off >{output} ;; esac
            [ $# = 0 ] && echo "HDMI-A-1 $(cat {output})"
            exit 0""",
        "uhubctl": f"""
            [ "$3" = -a ] && {{ echo "uhubctl $*" >>{log}; [ -e {stuck} ] || printf "$4" >{usb}; }}
            if [ "$(cat {usb})" = on ]; then a="0100 power"; b="02a0 power 5gbps Rx.Detect"
            else a="0000 off"; b="0080 off"; fi
            echo "Current status for hub 1-1 [2109:3431 USB2.0 Hub, USB 2.10, 4 ports, ppps]"
            for p in 1 2 3; do echo "  Port $p: $a"; done
            echo "  Port 4: $a [1a86:e5e3 with power in its name]"
            echo "Current status for hub 2 [1d6b:0003 Linux xhci-hcd, USB 3.00, 4 ports, ppps]"
            for p in 1 2 3 4; do echo "  Port $p: $b"; done""",
        "wlr-randr": f'echo "wlr-randr $*" >>{log}',
    }
    for name, body in tools.items():
        (fakebin / name).write_text(f"#!/bin/bash\n{body}\n")
        (fakebin / name).chmod(0o755)

    rundir = Path(f"/run/user/{os.getuid()}")
    created = not rundir.exists()
    rundir.mkdir(parents=True, exist_ok=True)
    sock_path = rundir / "wayland-7"
    sock_path.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(sock_path))
    (rundir / "wayland-7.lock").touch()

    class Desk:
        def run(self, action, mode, **env):
            log.write_text("")
            return sh("bash", ROOT / "scripts" / "display.sh", action, env={
                "FRAME_ENV_SH": frame_env(DISPLAY_POWER=mode), "FRAME_PAUSE": "0", "FRAME_SYSFS": str(sysfs),
                "PATH": f"{fakebin}{os.pathsep}{os.environ['PATH']}", **env})

        def plug_in(self, kind, name, bus="pci0000:00/0000:01:00.0/usb2/2-1"):
            device = sysfs / "devices" / bus / name
            device.mkdir(parents=True)
            (sysfs / "class" / kind / name).symlink_to(device)

        calls = property(lambda self: log.read_text().splitlines())
        usb = property(lambda self: usb.read_text(), lambda self, v: usb.write_text(v))
        output = property(lambda self: output.read_text(), lambda self, v: output.write_text(v))
        stuck_usb = staticmethod(stuck.touch)

    Desk.rundir = rundir
    try:
        yield Desk()
    finally:
        s.close()
        for p in (sock_path, rundir / "wayland-7.lock"):
            p.unlink(missing_ok=True)
        if created:
            shutil.rmtree(rundir, ignore_errors=True)


def test_display_finds_wayland_socket_and_calls_wlopm(desk):
    res = desk.run("off", "wlopm")
    assert res.returncode == 0, res.stdout + res.stderr
    assert desk.calls == [f"wlopm wayland-7 {desk.rundir} --off HDMI-A-1"]
    assert desk.output == "off" and "screen off (wlopm)" in res.stdout


def test_display_does_not_claim_a_lost_screen_is_on(desk):
    """The 7 AM bug: wlopm exits 0 for an output that is gone, and the frame
    logged "screen on" while the screen stayed dark."""
    desk.output = ""
    res = desk.run("on", "wlopm")
    assert res.returncode == 1
    assert "does not exist" in res.stderr and "the desktop has lost HDMI-A-1" in res.stdout
    assert "screen on" not in res.stdout
    assert len([c for c in desk.calls if "--on" in c]) == 3, "should try more than once"


def test_display_cuts_and_restores_usb_power(desk):
    res = desk.run("auto", "uhubctl", FRAME_NOW="23:00")
    assert res.returncode == 0 and desk.usb == "off", res.stdout + res.stderr
    assert "screen off (uhubctl)" in res.stdout
    assert desk.output == "on", "the HDMI signal has to stay on"
    res = desk.run("auto", "uhubctl", FRAME_NOW="07:00")
    assert res.returncode == 0 and desk.usb == "on", res.stdout + res.stderr
    assert "screen on (uhubctl)" in res.stdout
    assert "wlr-randr --output HDMI-A-1 --transform normal" in desk.calls


def test_display_reports_usb_power_that_does_not_switch(desk):
    desk.stuck_usb()
    res = desk.run("off", "uhubctl")
    assert res.returncode == 1
    assert "USB power did not turn off (uhubctl reports: on)" in res.stdout and "screen off" not in res.stdout
    desk.usb = "off"
    res = desk.run("on", "uhubctl")
    assert res.returncode == 1 and "screen on" not in res.stdout
    assert any(c.startswith("wlr-randr") for c in desk.calls), "should still try everything that could help"


@pytest.mark.parametrize("kind,name", [("block", "sda"), ("net", "eth1")])
def test_display_never_cuts_power_to_a_usb_drive_or_network_adapter(desk, kind, name):
    desk.plug_in("net", "eth0", bus="platform/scb/fd580000.ethernet/net")  # the Pi 4's own socket isn't USB
    assert desk.run("off", "uhubctl").returncode == 0 and desk.usb == "off"
    desk.usb = "on"
    desk.plug_in(kind, name)
    res = desk.run("off", "uhubctl")
    assert res.returncode == 0 and desk.usb == "on" and not desk.calls
    assert f"keeping USB power on because {name} uses it" in res.stdout and "screen off" not in res.stdout


@pytest.mark.parametrize("old,new", [("uhubctl", "overlay"), ("uhubctl", "wlopm"),
                                     ("wlopm", "uhubctl"), ("wlopm", "overlay")])
def test_changing_night_mode_during_the_night_does_not_strand_the_screen(desk, old, new):
    assert desk.run("off", old).returncode == 0
    assert "off" in (desk.usb, desk.output)
    res = desk.run("on", new)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (desk.usb, desk.output) == ("on", "on")


# ---------------------------------------------------------------- kiosk.sh

def test_kiosk_clears_locks_rotates_and_launches(tmp_path):
    from frame.web import make_server

    frame = tmp_path / "frame"
    (frame / "system").mkdir(parents=True)
    (frame / "state").mkdir()
    (frame / "www").mkdir()
    (frame / "www" / "index.html").write_text("<!doctype html>ok")
    shutil.copy(ROOT / "system" / "kiosk.sh", frame / "system" / "kiosk.sh")
    (frame / "state" / "frame.env").write_text("ROTATE='180'\nOUTPUT='HDMI-A-1'\n")

    home = tmp_path / "home"
    profile = home / ".cache" / "frame-kiosk"
    (profile / "Default").mkdir(parents=True)
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        (profile / name).write_text("stale")
    (profile / "Crash Reports").mkdir()
    (profile / "Default" / "Preferences").write_text('{"exited_cleanly":false,"exit_type":"Crashed"}')

    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    calls = tmp_path / "calls.log"
    for name in ("chromium", "wlr-randr"):
        (fakebin / name).write_text(
            f'#!/bin/bash\n{{ echo "{name} $*"; ls -A "{profile}"; }} >> {calls}\n')
        (fakebin / name).chmod(0o755)

    server = make_server(frame / "www", "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res = sh("bash", frame / "system" / "kiosk.sh", timeout=60, env={
            "HOME": str(home), "XDG_CACHE_HOME": str(home / ".cache"), "KIOSK_ONCE": "1",
            "KIOSK_URL": f"http://127.0.0.1:{server.server_address[1]}/",
            "PATH": f"{fakebin}:{os.environ['PATH']}"})
    finally:
        server.shutdown()
        server.server_close()
    assert res.returncode == 0, res.stderr
    text = calls.read_text()
    assert "wlr-randr --output HDMI-A-1 --transform 180" in text
    chromium_line = next(line for line in text.splitlines() if line.startswith("chromium "))
    for flag in ("--kiosk", "--noerrdialogs", "--disable-infobars", "--incognito",
                 f"--user-data-dir={profile}", "--ozone-platform=wayland"):
        assert flag in chromium_line
    after_launch = text.split(chromium_line, 1)[1]
    assert "Singleton" not in after_launch and "Crash Reports" not in after_launch
    assert '"exited_cleanly":true' in (profile / "Default" / "Preferences").read_text()
    assert "web server is up" in (frame / "state" / "kiosk.log").read_text()


# ---------------------------------------------------------------- ingest wrapper

def test_ingest_wrapper_dry_run(tmp_path):
    if not (ROOT / ".venv" / "bin" / "python").exists():
        pytest.skip("wrapper uses the repo .venv")
    sys.path.insert(0, str(ROOT / "tests"))
    from imgutil import unique_jpeg
    src = tmp_path / "pics"
    src.mkdir()
    for i in range(3):
        (src / f"{i}.jpg").write_bytes(unique_jpeg(i))
    res = sh(ROOT / "scripts" / "ingest", "--dry-run", src, env={"FRAME_DIR": str(tmp_path / "frame")},
             cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "Dry run: would have added 3, skipped 0 duplicate(s), 0 failed." in res.stdout
    assert not (tmp_path / "frame" / "www" / "photos.json").exists()


def test_display_on_with_uhubctl_reapplies_rotation(frame_env):
    res = sh("bash", ROOT / "scripts" / "display.sh", "on", "--dry-run",
             env={"FRAME_ENV_SH": frame_env(DISPLAY_POWER="uhubctl", ROTATE="180")})
    assert res.returncode == 0, res.stderr
    assert "uhubctl -l 1-1 -a on" in res.stdout
    assert "wlr-randr --output HDMI-A-1 --transform 180" in res.stdout


def test_install_dry_run_shows_fan_change(tmp_path):
    boot = tmp_path / "config.txt"
    boot.write_text("dtparam=audio=on\n[all]\ndtoverlay=gpio-fan,gpiopin=14,temp=80000\n")
    before = boot.read_text()
    res = sh("bash", ROOT / "scripts" / "install.sh", "--dry-run", env={"BOOT_CONFIG": str(boot)})
    assert res.returncode == 0, res.stderr
    assert "fan on GPIO 14, switches on at 65°C" in res.stdout
    assert "+dtoverlay=gpio-fan,gpiopin=14,temp=65000" in res.stdout
    assert "+# disabled by photo frame installer: dtoverlay=gpio-fan,gpiopin=14,temp=80000" in res.stdout
    assert boot.read_text() == before, "dry run must not touch config.txt"


def test_healthcheck_reports_missing_fan(tmp_path):
    frame = tmp_path / "frame"
    (frame / "scripts").mkdir(parents=True)
    (frame / "state").mkdir()
    shutil.copy(ROOT / "scripts" / "healthcheck.sh", frame / "scripts" / "healthcheck.sh")
    (frame / "state" / "frame.env").write_text("FAN_GPIO='14'\nFAN_TEMP='65'\n")
    res = sh("bash", frame / "scripts" / "healthcheck.sh")
    has_fan = any("fan" in p.read_text() for p in Path("/sys/class/thermal").glob("cooling_device*/type"))
    assert ("not detected on GPIO 14" in res.stdout) != has_fan
