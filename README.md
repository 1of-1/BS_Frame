# BS_Frame

A Christmas gift for my parents: a 7-inch digital photo frame. Family members send photos to a private Telegram bot, and a Raspberry Pi shows them in a full-screen slideshow. It is built to run for months without anyone touching it, maintained over SSH through Tailscale.

```
Telegram ──► bot (frame-bot.service) ──► www/photos/*.jpg + www/photos.json
                                                      │
Chromium kiosk (labwc autostart) ◄── http://127.0.0.1:8080 (frame-web.service)
Night mode: frame-display.timer ──► scripts/display.sh (wlopm | uhubctl | overlay)
```

Nothing listens on the network: the bot uses long polling, and the web server binds to 127.0.0.1 only. See [PLAN.md](PLAN.md) for the layout, [DECISIONS.md](DECISIONS.md) for the judgment calls and what still needs checking on the real Pi, and [FAMILY.md](FAMILY.md) for the card to leave with the frame.

## Contents

1. [What you need](#1-what-you-need)
2. [Flash the SD card](#2-flash-the-sd-card)
3. [First boot and cloning the repo](#3-first-boot-and-cloning-the-repo)
4. [Create the Telegram bot](#4-create-the-telegram-bot)
5. [Fill in the settings and install](#5-fill-in-the-settings-and-install)
6. [Collect the family's Telegram IDs](#6-collect-the-familys-telegram-ids)
7. [Choose a night mode](#7-choose-a-night-mode)
8. [Rotation](#8-rotation)
9. [The case fan](#9-the-case-fan)
10. [Tailscale for remote access](#10-tailscale-for-remote-access)
11. [Day-to-day maintenance](#11-day-to-day-maintenance)
12. [Backing up and restoring](#12-backing-up-and-restoring)
13. [Troubleshooting](#13-troubleshooting)
14. [Boot screen and watermark](#14-boot-screen-and-watermark)
15. [Development and tests](#15-development-and-tests)

## 1. What you need

You need a Raspberry Pi 4 Model B (3 GB is plenty), its official 5.1 V 3 A USB-C power supply, a 16 GB or larger microSD card (an "endurance" card is worth it for a device that runs all year), and the 7-inch 800×480 HDMI panel, connected to the Pi's HDMI 0 port (`HDMI-A-1`, the one nearest the USB-C socket) and powered from one of the Pi's USB-A ports. For cooling, the official Raspberry Pi 4 Case Fan, wired to the GPIO header (section 9).

The official power supply matters. Under-voltage is the most common cause of a Pi that freezes after a few weeks, and the panel draws its power through the Pi. `scripts/healthcheck.sh` reports it.

## 2. Flash the SD card

In [Raspberry Pi Imager](https://www.raspberrypi.com/software/):

1. **Device:** Raspberry Pi 4.
2. **OS:** Raspberry Pi OS (64-bit), the desktop image based on Debian 13 "Trixie". Use the desktop image, not Lite: the kiosk needs the labwc desktop session.
3. **Storage:** the microSD card.
4. When asked to apply OS customisation, choose **Edit settings**:
    - **General:** hostname `frame`. Set a username and a strong password (any username works, because the scripts detect it). Configure wireless LAN with your parents' Wi-Fi name, password and **Wireless LAN country**. Set the locale to their time zone and keyboard layout.
    - **Services:** enable SSH, preferably with **Allow public-key authentication only**, and paste your public key (`~/.ssh/id_ed25519.pub`).
5. Write the card, put it in the Pi and power on. The first boot takes a few minutes and reboots once.

Desktop auto-login is on by default in the desktop image. If you turned it off, turn it back on with `sudo raspi-config` → System Options → Boot / Auto Login → Desktop Autologin.

## 3. First boot and cloning the repo

From a computer on the same network:

```bash
ssh <user>@frame.local
```

Bring the system up to date, then reboot:

```bash
sudo apt update && sudo apt full-upgrade -y && sudo reboot
```

Clone the repository into `~/frame` (the docs assume that path; the scripts work from any path):

```bash
git clone https://github.com/1of-1/BS_Frame.git ~/frame
```

## 4. Create the Telegram bot

In Telegram, open a chat with [@BotFather](https://t.me/BotFather):

1. Send `/newbot`. Give it a display name (for example *Family Frame*) and a username ending in `bot` (for example `baumann_frame_bot`). BotFather replies with a **token** like `123456789:AA...`. Treat it like a password.
2. Send `/setjoingroups`, pick the bot, and choose **Disable**, so nobody can add it to a group.
3. Optionally, use `/setuserpic` and `/setdescription`, and `/setcommands` with:

    ```
    help - What I can do
    count - How many photos are on the frame
    recent - The last 5 photos added
    undo - Remove the last photo you sent
    ```

The bot ignores group chats and channels anyway, and it only accepts photos from IDs in `ALLOWED_IDS`.

## 5. Fill in the settings and install

Create the settings file from the example (the installer also does this if it's missing) and edit it:

```bash
cp ~/frame/bot/.env.example ~/frame/bot/.env
```

```bash
nano ~/frame/bot/.env
```

At minimum, set `BOT_TOKEN`, and put your own Telegram ID in `ADMIN_IDS` once you know it (section 6). Each setting is explained in the file. `bot/.env` is gitignored and lives outside the web root, so it is never served or committed.

Run the installer as your normal user (it uses `sudo` itself):

```bash
~/frame/scripts/install.sh
```

It installs the packages (`python3-venv`, `wlopm`, `wlr-randr`, `uhubctl`, `curl`), creates `~/frame/.venv` with the pinned requirements, creates the photo folders, renders and starts the systemd units, writes `www/config.json`, adds the kiosk to `~/.config/labwc/autostart`, turns off screen blanking and Wi-Fi power saving, caps the journal at 50 MB, enables the hardware watchdog, sets up the case fan in `config.txt`, sets the time zone from `TZ`, and finishes with a checklist of anything left to do. It is idempotent, so run it again whenever you change `bot/.env`. Add `--dry-run` to see every action without changing anything.

Then reboot once so the desktop session starts the kiosk:

```bash
sudo reboot
```

The screen should show "Send a photo to the frame's Telegram bot" until the first photo arrives.

## 6. Collect the family's Telegram IDs

Telegram doesn't let a bot look people up by name, so the bot tells each person their numeric ID:

1. Each family member opens the bot (search for its username, or send them `https://t.me/<bot_username>`) and taps **Start**.
2. Because they aren't on the list yet, the bot replies *"This is a private photo frame. Your Telegram ID is 123456789 — send it to Grant."*
3. They send you that number. Add it to `ALLOWED_IDS`, and add a caption name to `NAMES`:

    ```
    ALLOWED_IDS=111111111,222222222,333333333
    ADMIN_IDS=333333333
    NAMES=111111111=Mom,222222222=Dad,333333333=Grant
    ```

4. Apply the change (this restarts the bot):

    ```bash
    ~/frame/scripts/install.sh
    ```

Do the same for yourself to find your own ID for `ADMIN_IDS`. Admins can always add photos and can also use `/status`, `/pause` and `/resume`.

## 7. Choose a night mode

During `QUIET_HOURS` (default `23:00-07:00`) the frame turns the screen off. A systemd timer fires at both ends of the period and 90 seconds after boot, and runs `scripts/display.sh auto`, which works out whether the screen should be on right now. The page also covers itself with black during quiet hours, whatever the mode, as a fallback.

| `DISPLAY_POWER` | What happens at night | When to use it |
|---|---|---|
| `wlopm` (default) | The compositor powers the HDMI output down. | Most panels go to standby and dim their backlight when the signal stops. Try this first. |
| `uhubctl` | USB power is cut, so a USB-powered panel switches fully off. | If the panel stays lit or shows a "No signal" box with `wlopm`. On a Pi 4 **all four USB ports switch together**, so nothing else should depend on them overnight (Wi-Fi and Ethernet are not on USB on a Pi 4). |
| `overlay` | Only the black overlay; the backlight stays on. | If neither of the above works with your panel. |

Test them over SSH:

```bash
~/frame/scripts/display.sh off
```

```bash
~/frame/scripts/display.sh on
```

After changing `DISPLAY_POWER` or `QUIET_HOURS` in `bot/.env`, run `~/frame/scripts/install.sh` again, which re-renders the timer. Check the schedule with `systemctl list-timers frame-display.timer`.

## 8. Rotation

If the frame is mounted upside down, set `ROTATE=180` in `bot/.env` (90 and 270 work too, and the page lays itself out for portrait). Then apply it and restart the session:

```bash
~/frame/scripts/install.sh && sudo reboot
```

`system/kiosk.sh` applies the rotation with `wlr-randr` each time the desktop session starts.

## 9. The case fan

The frame uses the official **Raspberry Pi 4 Case Fan** instead of a heatsink. The fan only runs when the Pi gets warm. The kernel's `gpio-fan` driver switches it through one GPIO pin, using the processor's own temperature sensor, so no extra program is running for it.

**Wiring.** Plug the fan's three wires onto the GPIO header:

| Fan wire | GPIO header pin | Signal |
|---|---|---|
| Red | pin 4 | 5 V |
| Black | pin 6 | Ground |
| Blue | pin 8 | GPIO 14 (switches the fan) |

The installer adds this block to the end of `/boot/firmware/config.txt`, keeping a one-time backup in `config.txt.frame-backup`:

```
# BEGIN photo frame fan (managed by ~/frame/scripts/install.sh from bot/.env)
[all]
dtoverlay=gpio-fan,gpiopin=14,temp=65000
# END photo frame fan
```

If raspi-config had already set up a fan, the installer comments out that line so there's only one fan setting. The fan setting takes effect **after a reboot**, and the installer's checklist reminds you.

**Tuning.** `FAN_TEMP` in `bot/.env` sets the switch-on temperature (default 65°C, allowed 40–85). The Pi 4 starts slowing itself down at 80°C, so 65°C keeps a margin while the fan stays quiet most of the time. Inside a closed frame, try 60°C. Set `FAN_GPIO=off` if there's no switchable fan; the installer then removes its block and restores any earlier fan line. After changing either setting, run `~/frame/scripts/install.sh` and reboot.

**Checking it.** `/status` in the bot and `scripts/healthcheck.sh` both show whether the fan is spinning, along with the temperature. To check the wiring, set `FAN_TEMP=40` for one reboot. The fan should start within a minute of the desktop appearing.

## 10. Tailscale for remote access

On the Pi:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
```

```bash
sudo tailscale up --ssh
```

Open the login link it prints and add the Pi to your tailnet. From then on you can reach it from anywhere with `ssh <user>@frame` (with MagicDNS) or by its `100.x.y.z` address.

Two settings matter for a device you can't touch for months. In the Tailscale admin console, open the machine's menu and choose **Disable key expiry**; otherwise the node drops off after the default expiry (180 days). The installer has already turned off Wi-Fi power saving, which otherwise makes idle Pis fall off the network.

## 11. Day-to-day maintenance

Update to the latest code (keeps photos and settings):

```bash
~/frame/scripts/update.sh
```

Check health (services, page, browser, temperature, `vcgencmd get_throttled`, disk, photo count, the bot's last error):

```bash
~/frame/scripts/healthcheck.sh
```

Follow the bot's log:

```bash
journalctl -u frame-bot -f
```

The kiosk logs to `~/frame/state/kiosk.log`. To import a folder of photos (for example ones copied over with `scp`), use `ingest`, which runs them through the same pipeline as the bot and skips duplicates:

```bash
~/frame/scripts/ingest --dry-run --from Grant ~/incoming
```

```bash
~/frame/scripts/ingest --from Grant ~/incoming
```

Past `MAX_PHOTOS` (default 2000), the oldest photos move to `www/archive/` (never deleted), listed in `www/archive/index.json`. To pause the slideshow (black screen), an admin sends `/pause` to the bot, and `/resume` to bring it back.

To remove everything except the photos and settings, run `~/frame/scripts/uninstall.sh`.

## 12. Backing up and restoring

### The photos and settings (do this regularly)

Everything that matters is in `~/frame/www/photos/`, `~/frame/www/archive/`, `~/frame/www/photos.json` and `~/frame/bot/.env`. From your own computer, over Tailscale:

```bash
mkdir -p ~/frame-backup/www ~/frame-backup/bot
```

```bash
rsync -av <user>@frame:frame/www/photos <user>@frame:frame/www/archive <user>@frame:frame/www/photos.json ~/frame-backup/www/
```

```bash
rsync -av <user>@frame:frame/bot/.env ~/frame-backup/bot/
```

Running it again only copies what's new.

### The whole SD card (once it's set up)

Shut the Pi down (`sudo poweroff`), take the card out and image it on a computer. On Linux, find the card with `lsblk`, then:

```bash
sudo dd if=/dev/sdX of=frame-sd.img bs=4M status=progress conv=fsync
```

On macOS, use `/dev/rdiskN` after `diskutil unmountDisk /dev/diskN`. On Windows, use Win32 Disk Imager's **Read** button. To restore, write the image to a card of the same size or larger with Raspberry Pi Imager (**Use custom**) or `dd` in the other direction.

### Restoring onto a fresh card

1. Follow sections 2–3 (flash, boot, clone).
2. Copy the backup back:

    ```bash
    rsync -av ~/frame-backup/ <user>@frame:frame/
    ```

3. Run `~/frame/scripts/install.sh` and reboot.

If `photos.json` is lost but the photos survive, the bot rebuilds the list from `www/photos/` on its next write. Names and capture dates are lost that way, but the photos are not.

## 13. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Screen is black during the day | Quiet hours, paused, or Chromium not running | Run `scripts/healthcheck.sh`. If paused, send `/resume`. Check `date` and `TZ` in `bot/.env`. Check `state/kiosk.log`. |
| "Send a photo…" screen even though photos were sent | The bot isn't running or can't reach Telegram | `systemctl status frame-bot` and `journalctl -u frame-bot -n 50`. A missing token shows as exit code 78. |
| The bot doesn't answer at all | Bad `BOT_TOKEN`, no internet, or the bot is stopped | `journalctl -u frame-bot -n 50`, then fix `bot/.env` and run `scripts/install.sh`. |
| Someone gets "This is a private photo frame" | Their ID isn't in `ALLOWED_IDS` | Add the ID it told them, then run `scripts/install.sh`. |
| "That file is over 20 MB" | Telegram's bot download limit | Send it as a photo (compressed) instead of as a file, or copy it over and use `scripts/ingest`. |
| Picture is upside down | Mounting orientation | `ROTATE=180` in `bot/.env`, `scripts/install.sh`, reboot. |
| Screen stays lit at night | The panel ignores DPMS (`wlopm`) | Try `DISPLAY_POWER=uhubctl` (section 7). The page's black overlay still covers it meanwhile. |
| Screen doesn't come back in the morning with `uhubctl` | The panel didn't re-detect HDMI after power-up | Run `scripts/display.sh on`. If it recurs, add `video=HDMI-A-1:800x480@60D` to `/boot/firmware/cmdline.txt` to force the output on, and reboot. |
| Raspberry Pi logo or a black gap at startup, or a visible mouse pointer | The boot screen isn't fully installed | `scripts/boot-screen.sh --check` shows which part is missing. Run `scripts/boot-screen.sh` again (section 14). |
| Rotation lost after the night | The output was re-created when the panel lost power | `display.sh on` re-applies it. Reboot if it persists. |
| Screen goes blank after 10 minutes | Screen blanking still on | `sudo raspi-config` → Display Options → Screen Blanking → No, and check for `swayidle` in `~/.config/labwc/autostart`. |
| Kiosk shows a Chromium error page | The server was down when Chromium loaded | `sudo systemctl restart frame-web`. The page recovers on its own once loaded; reboot to reset the kiosk. |
| Fan never spins | Not wired to pin 8, no reboot since install, or the Pi isn't warm yet | `scripts/healthcheck.sh` shows the fan. Check the blue wire is on pin 8 (GPIO 14), reboot, or test with `FAN_TEMP=40`. |
| Fan runs all the time | `FAN_TEMP` too low for the room, or the case is poorly ventilated | Raise `FAN_TEMP`, re-run `install.sh` and reboot. Check `vcgencmd measure_temp`. |
| Rainbow square or lightning bolt, random freezes | Under-voltage | `vcgencmd get_throttled` (see healthcheck). Use the official 3 A supply. |
| Pi drops off Tailscale after days | Wi-Fi power saving or Tailscale key expiry | `iw dev wlan0 get power_save` should say off. Disable key expiry in the Tailscale console. |
| SD card filling up | Too many photos or logs | `df -h`, lower `MAX_PHOTOS`, and move `www/archive/` off the Pi. The journal is capped at 50 MB. |
| A photo looks wrong (sideways, colours) | Unusual EXIF or colour profile | Send the photo again as a file, or `/undo` and resend. |
| Frozen completely | Hardware hang | The watchdog should reboot it within a minute. If not, unplug for 10 seconds. |

## 14. Boot screen and watermark

**The boot screen** is optional. It shows the Baumann Solutions logo at startup and shutdown, keeps it up in place of the desktop until the slideshow opens, and hides the mouse pointer. Run it once the slideshow already starts by itself after a reboot:

```bash
~/frame/scripts/boot-screen.sh
```

It ends with a checklist. If every line says `[ ok ]`, reboot. If any says `[FAIL]`, fix that first; the output is also in `state/boot-screen.log`. The first few seconds after power-on stay black, because nothing that can draw has loaded yet.

Run it again after changing `ROTATE` (after `install.sh`). `--check` only reports, and `--undo` restores the original boot screen and desktop.

**The watermark** is part of `www/index.html`, so it needs no setup. It sits above the photos and below the black night-time overlay. To remove it, delete the block between the two `bs-watermark` comments.

To change the design, edit and run `branding/draw.py`, which redraws the boot pictures. The watermark is a separate vector copy.

## 15. Development and tests

```bash
make test
```

This creates `.venv` with the dev tools (pytest, Playwright, shellcheck), then runs everything: the photo pipeline with fixtures generated in code (8 EXIF orientations, HEIC, transparent PNG, 9000×6000, corrupt and non-image files, duplicates, atomic writes, two processes writing at once, the archive cap); the bot handlers driven with fakes (it never contacts Telegram); the page in Chrome at 800×480 (screenshots land in `tests/artifacts/`); and the scripts (shellcheck, `install.sh --dry-run`, `systemd-analyze verify` on the rendered units, `display.sh` and `kiosk.sh` against fakes). The browser tests use `$CHROME_PATH` if set, otherwise Playwright's own Chromium.

`make test-fast` skips the browser tests. You can try the page by hand by running `python -m frame.web --root www --port 8080` from `bot/`, then opening `http://127.0.0.1:8080/?fast=1&test=1`. The page's test hooks are `?now=2026-12-25T23:30` (fake clock), `?fast=1` (short timings) and `?test=1` (state as JSON in `#state`).

Layout: `bot/frame/` holds the Python package (`images.py` pipeline and library, `bot.py`, `ingest.py`, `config.py`, `web.py`). The page is `www/index.html`, systemd templates and `kiosk.sh` live in `system/`, the maintenance scripts are in `scripts/`, and the logo artwork is in `branding/`.
