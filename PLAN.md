# Plan

A Raspberry Pi 4 photo frame fed by a private Telegram bot. This file is the
build plan; DECISIONS.md records the judgment calls made along the way.

## Layout

```
bot/
  .env.example          commented settings template (real .env is gitignored)
  frame/
    config.py           .env parsing, Settings, config.json + shell env rendering
    images.py           photo pipeline + photos.json library (lock, atomic, archive)
    bot.py              Telegram bot (python-telegram-bot, long polling)
    ingest.py           bulk import CLI using the same pipeline
    web.py              tiny static server bound to 127.0.0.1 (stdlib only)
www/
  index.html            self-contained slideshow (no CDN, no build)
  photos/  archive/     runtime data (gitignored)
  photos.json config.json   runtime data (gitignored)
system/
  kiosk.sh              Chromium restart loop, launched from labwc autostart
  *.service.in *.timer.in   systemd unit templates rendered by install.sh
scripts/
  install.sh uninstall.sh update.sh healthcheck.sh display.sh ingest
  boot-screen.sh        optional logo at startup and shutdown
branding/               logo artwork for the boot screen, and the script that draws it
state/                  runtime state: last error, rendered shell env (gitignored)
tests/                  pytest: pipeline, bot (fakes), page (Playwright), scripts
```

## Runtime picture

- `frame-web.service` serves `www/` on 127.0.0.1:8080 (stdlib `http.server`
  subclass: quiet logs, no dotfiles, no-cache JSON).
- `frame-bot.service` runs the bot. Photos go through `images.py`, which
  writes `www/photos/<YYYYMMDD-HHMMSS-hash>.jpg` and rewrites `www/photos.json`
  atomically under an `fcntl` lock.
- labwc autostart runs `system/kiosk.sh`: apply rotation, wait for the web
  server, then loop Chromium in kiosk mode.
- `frame-display.timer` fires at the start and end of `QUIET_HOURS` and shortly
  after boot, running `display.sh auto`, which turns the panel off or on with
  wlopm or uhubctl. The page always draws a black overlay during quiet hours
  as the fallback.

## Order of work

1. PLAN.md
2. Photo pipeline (`images.py`, `config.py`) and pytest suite
3. Bot (`bot.py`) and fake-driven tests
4. Page (`index.html`) and Playwright tests with screenshots
5. Scripts, systemd templates, installer (`--dry-run`), shellcheck, `systemd-analyze verify`
6. README, DECISIONS, FAMILY
7. Extras: captions, pause, archive (built into the steps above where cheap)

`make test` runs everything.
