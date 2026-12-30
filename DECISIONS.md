# Decisions and open questions

This was built unattended, without a Raspberry Pi, a screen or a bot token. Where the brief left something open, I made a choice and recorded it here. The second half lists everything that can only be confirmed on the real device.

Sources: the behaviour of Pillow, pillow-heif, python-telegram-bot 22.8, Chromium and systemd described here was checked by running code in the build VM (Ubuntu 24.04, x86_64, systemd 255). Statements about Raspberry Pi OS Trixie, labwc, `wlopm`, `uhubctl`, `raspi-config` and the Pi 4's hardware come from my training knowledge, not from a device, and are marked **(verify on Pi)** where it matters.

## Software choices

- **Pinned versions.** python-telegram-bot 22.8 (the brief asked for ≥ 21), Pillow 13.0.0 and pillow-heif 1.9.0, plus their transitive dependencies (httpx and friends) pinned in `requirements.txt`. I confirmed on PyPI that all three have manylinux aarch64 wheels for CPython 3.13 and wheels for 3.11, so nothing compiles on the Pi. Dev tools (pytest, Playwright, shellcheck-py) are in `requirements-dev.txt` and are not installed on the Pi.
- **No python-dotenv.** `bot/.env` is parsed by about 40 lines in `config.py` (`KEY=VALUE`, comments, optional quotes, optional `export`). This is one less dependency, and systemd's `EnvironmentFile=` parser has different quoting rules, so the bot reads the file itself.
- **Bad settings don't stop the frame.** Invalid values fall back to the defaults with a log warning. Only a missing `BOT_TOKEN` stops the bot, which exits with code 78; the unit has `RestartPreventExitStatus=78`, so it doesn't restart-loop. Fill in the token and re-run `install.sh`.
- **The web server is stdlib.** `frame/web.py` subclasses `http.server` to turn off per-request logging (the page polls every minute, so logging would fill the journal), refuse dotfiles (the lock and temp files) and directory listings, and mark JSON and HTML as `no-store`. The unit also sets `IPAddressDeny=any` / `IPAddressAllow=localhost` as a second guarantee that nothing outside the Pi can reach it.
- **Added setting: `OWNER_NAME` (default `Grant`).** Strangers are told to "send it to Grant". I made the name a setting so the message isn't hard-coded, and the default matches the brief.
- **Admins can always add photos**, even if their ID is missing from `ALLOWED_IDS`.
- **Python package layout.** The code is a package in `bot/frame/`, run as `python -m frame.bot` with `WorkingDirectory=~/frame/bot`, so there's no `setup.py` or install step.

## Photo pipeline

- **`photos.json` schema:** `{"version": 1, "updated", "count", "photos": [{file, added, from, from_id, taken, sha256, width, height}]}`. The outer object leaves room for future fields. `from` is the display name (from `NAMES`, else the Telegram first name), and `from_id` drives `/undo`. The page also accepts a bare list of objects or of filenames.
- **Duplicates are detected by the SHA-256 of the received bytes.** This catches the same file sent twice, including by different people. It doesn't catch the same picture re-encoded (for example sent once as a photo and once as a file). Perceptual hashing would add a dependency and false positives, so I left it out.
- **Filename** `YYYYMMDD-HHMMSS-<first 8 hex of SHA-256>.jpg`, using the time the photo was *added*, in `TZ`. The capture date (EXIF `DateTimeOriginal`, else `DateTime`) is stored as `taken` and used for captions. Telegram strips EXIF from photos sent the compressed way, so those captions show the date they were sent; photos sent as files keep their capture date.
- **Metadata is dropped from saved JPEGs**, which removes GPS location among other things. The embedded ICC colour profile is kept, so iPhone Display P3 photos keep their colours in Chromium.
- **Decompression-bomb guard.** Pixel counts are checked from the header before decoding. JPEGs may be up to 250 MP, because `draft()` makes libjpeg decode them at 1/2, 1/4 or 1/8 scale, so memory stays small. Other formats are capped at 64 MP, because they decode at full size. That still covers 48 MP iPhone HEICs. Files over 20 MB are rejected. Pillow's own `MAX_IMAGE_PIXELS` backstop is set too.
- **Accepted formats** are restricted at `Image.open(formats=...)` to JPEG (including MPO), PNG, WebP, GIF and HEIF, so Pillow never runs its other parsers on untrusted input. BMP, TIFF, AVIF and so on are rejected politely.
- **`/undo` deletes the file.** The archive rule ("never delete") is about the `MAX_PHOTOS` cap. When someone asks to take a photo back, keeping a hidden copy felt wrong, and the sender still has the original in their chat.
- **The archive** moves the oldest photos (by `added`) to `www/archive/` and appends their entries to `www/archive/index.json`, which the page never loads, so the polled `photos.json` stays small. Resending an archived photo adds it again as new.
- **Self-healing list.** If `photos.json` is ever unreadable, the library rebuilds it from the files in `www/photos/`. Names and capture dates are lost that way, but no photo is.
- **Locking** uses `fcntl.flock` on `www/photos/.lock`, a separate file, because `photos.json` is replaced on every write. A second lock, `www/.config.lock`, guards `config.json`, which both the bot (`/pause`) and the installer write.

## Bot

- **Albums.** Telegram delivers each album item as its own message with a shared `media_group_id`. Each item is processed as it arrives, and one summary reply goes out 2.5 s after the last one finishes ("Added 4 photos ✓ (N photos on the frame)", plus duplicate and failure counts). If an album trickles in slower than that, it can produce two replies.
- **Photos are processed one at a time** (an asyncio lock, with the decode in a worker thread) to keep peak memory low on the 3 GB Pi. The unit also sets `MemoryMax=1500M`.
- **Strangers.** The reply is limited to one per user per 10 minutes and 30 per hour overall. Strangers' files are never downloaded, and group chats are ignored completely.
- **Network outages.** python-telegram-bot retries polling on its own, `bootstrap_retries=-1` retries startup forever, and systemd restarts the process with `Restart=always` and no start limit. Network errors are logged as warnings but not stored as the "last error", so `/status` shows real problems.
- **Token safety.** httpx logs every request URL at INFO, and Bot API URLs contain the token, so the httpx and httpcore loggers are set to WARNING. A logging filter also scrubs the token from every record, and stored errors are scrubbed too.
- **The last error** is written to `state/last_error.json`, so both `/status` and `healthcheck.sh` can show it.

## Page

- **Blur once per slide.** The backdrop is the photo drawn into a canvas a tenth of the screen size (80×48 at 800×480), lightly blurred and darkened there, then stretched by CSS. A CSS `filter: blur()` on a full-screen layer can make Chromium re-run the blur on every frame of the fade. Here the GPU only scales a tiny texture.
- **Crossfade without a dip.** The incoming layer fades in on top while the outgoing layer stays fully opaque underneath, and is hidden only after the fade ends. Fading both layers at once would darken the picture halfway through.
- **New photos** go to the front of the queue in the order they were sent, and show as the next slide after the poll that sees them. That's within about 90 seconds at the default 60 s poll and 30 s slides. A shuffle round never repeats a photo, and a new round never starts with the photo just shown.
- **The slideshow stops advancing under the overlay** (quiet hours or paused) to save CPU, and shows a fresh photo when the overlay lifts.
- **`?now=` is frame-local wall-clock time**, and it then ticks forward in real time. Without it, the page computes the time in `TZ` using `Intl`, so it stays right even if the system time zone were wrong.
- **A missing `photos.json` (404) counts as an empty list**, which happens on a fresh install. Malformed JSON keeps the last good list.
- **A daily reload.** At the start of each quiet period, if the page has been up for more than 20 hours, it reloads itself, but only after checking that the server answers. The screen is already black, so nobody sees it. It's cheap insurance against slow leaks in Chromium itself.
- **No emoji on the empty screen.** Raspberry Pi OS may not ship a colour emoji font, so the camera is an inline SVG.

## Display, kiosk and system

- **A single night-mode timer.** `frame-display.timer` fires at both quiet-hours boundaries and 90 s after boot, and runs `display.sh auto`, which decides on or off from the current time. A reboot at 2 am therefore stays dark, which separate "off" and "on" timers would get wrong. The service runs as root (uhubctl needs it) and switches to the desktop user with `runuser` for `wlopm` and `wlr-randr`. It waits up to 180 s for the Wayland socket after boot (`TimeoutStartSec=300`).
- **Night mode cuts the panel's power by default.** The first version used `wlopm`, which stops the HDMI signal and relies on the panel waking when it returns. On the real frame the panel stayed dark in the morning until someone unplugged it (December 2026). Cutting its USB power gives it a cold start, which is what unplugging did. If `uhubctl` turns out not to cut the power on some board, the frame behaves like `overlay`, so this default fails safe.
- **Both power tools exit 0 when nothing was switched.** `wlopm --on HDMI-A-1` only prints an error if the compositor has lost the output, and `uhubctl` returns 0 whatever the ports did (read in the source of wlopm 0.1.0 and uhubctl 2.5.0). The first version therefore logged "screen on" over a dark screen. `display.sh` now reads the state back, tries three times and exits 1 if the screen didn't switch, and `frame-display.service` retries every minute, up to ten times. The script can't see whether the panel is lit, only whether its power or signal is on.
- **The HDMI signal is held on** with `vc4.force_hotplug`, which Raspberry Pi documents for monitors that misbehave after blanking. A panel without power may drop off the connection. labwc would then remove its only output, and Chromium would be left without a screen overnight. `video=HDMI-A-1:800x480@60D` also forces the connector, but it pins a resolution, and the driver would still report the panel coming and going.
- **USB drives and network adapters are left alone.** Cutting power switches all four ports, so `display.sh` won't do it while a USB block device or network interface exists. It logs which one, and the page shows black instead.
- **"On" undoes every mode.** If `DISPLAY_POWER` is changed during the night, the morning run also turns back on whatever the earlier mode left off.
- **Time zone.** `install.sh` sets the system time zone from `TZ`, because timers and the bot use it.
- **uhubctl and rotation.** After powering the panel back on, `display.sh` re-applies `ROTATE`, in case the compositor re-created the output.
- **Chromium flags beyond the required four**, each for a reason: `--user-data-dir` (a private profile, so the lock files are known), `--ozone-platform=wayland` (native under labwc), `--no-first-run`, `--password-store=basic` (no keyring dialog), `--check-for-update-interval=31536000` (no "out of date" bubble) and `--disable-features=Translate`. Before each launch, the script removes `Singleton*` and crash folders and marks the profile as having exited cleanly, to avoid the "Restore pages?" bubble.
- **Kiosk log** goes to `state/kiosk.log` and is rotated at 1 MB, because Chromium is chatty and labwc's own output location varies.
- **Extras I added:**
    - The hardware watchdog (`RuntimeWatchdogSec=14s`), so a hung Pi reboots itself. I chose 14 s because the Pi 4 watchdog's maximum is about 15 s.
    - `RuntimeMaxUse=20M` for the volatile journal, alongside `SystemMaxUse=50M`.
- **Case fan via the kernel, not a script.** The official Raspberry Pi 4 Case Fan is switched by GPIO 14 through the `gpio-fan` device-tree overlay (`dtoverlay=gpio-fan,gpiopin=14,temp=65000` in `config.txt`). The kernel's thermal framework switches it, so nothing can crash and leave the fan off, and there's no polling process. I picked 65°C as the default (raspi-config's default is 80°C, which is where the Pi 4 starts throttling): inside a frame the fan only needs to keep a margin, and lower settings mean more noise in a living room. `install.sh` owns a marked block at the end of `config.txt`, under `[all]` so no earlier `[cm4]`-style section swallows it. It comments out any other `gpio-fan` line while active, restores it when removed, and writes with plain `cp` plus rename because `config.txt` lives on a FAT partition that refuses `chmod` and `chown`.
- **Wi-Fi power saving** is disabled through NetworkManager (`wifi.powersave = 2`) and, where possible, immediately with `iw`.

## Can only be checked on the real Pi

Work through this after the first install. Each item says what to run and what to expect.

1. **labwc autostart semantics (verify on Pi).** I believe labwc runs only the *first* autostart file it finds, so creating `~/.config/labwc/autostart` stops `/etc/xdg/labwc/autostart` from running, which would leave no panel or desktop icons. That suits a kiosk, but check that nothing important was lost: `cat /etc/xdg/labwc/autostart`. If the panel *does* still start, it is hidden behind the kiosk anyway.
2. **Screen blanking.** I assumed `raspi-config nonint do_blanking 1` *disables* blanking (raspi-config uses 0 for on and 1 for off). Leave the frame alone for 15 minutes and confirm the picture is still there.
3. **Night mode.** Run `scripts/display.sh off` and check the panel goes fully dark, then `scripts/display.sh on` and check the photos come back. With `wlopm`, a short test proves little: try a whole night.
4. **`uhubctl` on this Pi and this panel.** Run `sudo uhubctl` to list hubs, and check that `1-1` is the VL805 hub with four ports. Then check that `uhubctl -l 1-1 -a off` really cuts the panel's power (some firmware or EEPROM versions keep VBUS on), and that the picture comes back after `-a on`, including the rotation. After the first reboot, `cat /sys/module/vc4/parameters/force_hotplug` should print `1`. If the picture still doesn't come back, add `video=HDMI-A-1:800x480@60D` to `/boot/firmware/cmdline.txt`.
5. **The output name.** Run `wlr-randr` in the session and confirm the panel is `HDMI-A-1` and that 800×480 is the preferred mode. If not, set `OUTPUT=` in `bot/.env` (commented out in the example file).
6. **Rotation.** With `ROTATE=180`, reboot and check the picture is upright, and that Chromium fills the rotated screen.
7. **Chromium.** Check that the `chromium` binary name and Wayland flag work on Trixie (`state/kiosk.log` shows each launch), that no keyring, first-run or crash-restore bubble appears after `sudo reboot` and after a hard power cut, and that the cursor is hidden.
8. **The crossfade on the Pi 4's GPU.** Watch a few transitions at 800×480 for stutter. If they stutter, try `FADE_SECONDS=1`.
9. **Memory over time.** Run `ps -o rss,cmd -C chromium` daily for a week. The page itself keeps its DOM and arrays bounded (tested), and reloads daily.
10. **The night-mode timer.** `systemctl list-timers frame-display.timer` should show both boundaries in local time. Check `journalctl -u frame-display` the next morning.
11. **The hardware watchdog.** `systemctl show -p RuntimeWatchdogUSec` should be 14 s. If you want proof, `echo c | sudo tee /proc/sysrq-trigger` crashes the kernel, and the Pi should reboot by itself, so only do it if you're happy to wait.
12. **Wi-Fi power saving.** After a reboot, `iw dev wlan0 get power_save` should say `off`.
13. **`vcgencmd` access.** `/status` and `healthcheck.sh` should show a temperature (the user must be in the `video` group, which is the default).
14. **Real Telegram traffic.** Send a compressed photo, an iPhone HEIC as a file, a 10-photo album, a PDF, a video, a duplicate, and a message from a non-allowed account, then try `/undo`, `/recent`, `/status`, `/pause` and `/resume`. Large file downloads over slow Wi-Fi use a 60 s read timeout.
15. **Power supply.** `vcgencmd get_throttled` should be `0x0` after a day with the panel powered from USB.
16. **Tailscale key expiry** is disabled for the node in the admin console.
17. **The case fan (verify on Pi).** The wiring (red to pin 4, black to pin 6, blue to pin 8 / GPIO 14) and the overlay name and parameters come from my training knowledge of the official fan and Raspberry Pi's overlay README, not from a device. After `install.sh` and a reboot:
    - `grep gpio-fan /boot/firmware/config.txt` shows the block.
    - `cat /sys/class/thermal/cooling_device*/type` lists a fan device. If it doesn't, the driver didn't load, so check `dmesg | grep -i fan`.
    - With `FAN_TEMP=40` and a reboot, the fan spins and `/status` says "Fan: spinning".
    - The fan stops again once the Pi has cooled. I believe the overlay's default hysteresis is 10°C, which is why the example file only says "cooled a little".
    - GPIO 14 is also the serial port's transmit pin. Leave the serial console off (the default), or the fan may flicker.
