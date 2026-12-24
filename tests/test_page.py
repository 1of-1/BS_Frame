"""Browser tests for www/index.html at 800x480, using Playwright with the
preinstalled Chrome ($CHROME_PATH). Screenshots go to tests/artifacts/."""

import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from frame.web import make_server

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "tests" / "artifacts"

playwright_sync = pytest.importorskip("playwright.sync_api")


# ---------------------------------------------------------------- fixtures

def make_photo(path, text, size, c1, c2):
    """A gradient photo with a big label, so screenshots are easy to read."""
    w, h = size
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(c1, c2)))
    d.ellipse([w * 0.62, h * 0.12, w * 0.9, h * 0.12 + w * 0.28], fill=(255, 220, 120))
    d.rectangle([0, h * 0.78, w, h], fill=(40, 90, 50))
    try:
        font = ImageFont.load_default(size=int(min(w, h) * 0.22))
    except TypeError:  # very old Pillow
        font = ImageFont.load_default()
    d.text((w * 0.08, h * 0.30), text, fill=(255, 255, 255), font=font, stroke_width=4, stroke_fill=(0, 0, 0))
    im.save(path, "JPEG", quality=90)


PHOTOS = {
    "a-landscape.jpg": ((1600, 1200), (30, 80, 160), (200, 120, 60)),
    "b-portrait.jpg": ((900, 1600), (120, 30, 90), (250, 180, 80)),
    "c-panorama.jpg": ((1600, 500), (10, 120, 120), (230, 230, 180)),
    "d-square.jpg": ((1200, 1200), (60, 60, 60), (160, 200, 240)),
    "e-wide.jpg": ((1600, 900), (90, 20, 20), (240, 160, 160)),
    "f-tall.jpg": ((700, 1400), (20, 90, 40), (200, 240, 120)),
}


@pytest.fixture(scope="session")
def browser():
    with playwright_sync.sync_playwright() as p:
        kwargs = {}
        if os.environ.get("CHROME_PATH"):
            kwargs["executable_path"] = os.environ["CHROME_PATH"]
        b = p.chromium.launch(**kwargs)
        yield b
        b.close()


class Site:
    def __init__(self, root: Path, port: int):
        self.root, self.port = root, port
        self.base = f"http://127.0.0.1:{port}/"

    def photos(self, entries):
        """entries: list (written as {"photos": [...]}) or raw str."""
        data = entries if isinstance(entries, str) else json.dumps({"version": 1, "photos": entries})
        tmp = self.root / ".photos.json.tmp"
        tmp.write_text(data)
        os.replace(tmp, self.root / "photos.json")

    def config(self, **kw):
        base = {"slide_seconds": 30, "fade_seconds": 2, "quiet_hours": "23:00-07:00",
                "captions": False, "tz": "", "paused": False}
        base.update(kw)
        (self.root / "config.json").write_text(json.dumps(base))

    def url(self, query="fast=1&test=1&now=2026-12-25T12:00"):
        return self.base + "?" + query


@pytest.fixture(scope="session")
def photo_bank(tmp_path_factory):
    bank = tmp_path_factory.mktemp("bank")
    for i, (name, (size, c1, c2)) in enumerate(PHOTOS.items(), 1):
        make_photo(bank / name, str(i), size, c1, c2)
    make_photo(bank / "new-photo.jpg", "NEW", (1600, 1067), (200, 30, 30), (250, 220, 60))
    return bank


@pytest.fixture
def site(tmp_path, photo_bank):
    root = tmp_path / "www"
    (root / "photos").mkdir(parents=True)
    shutil.copy(ROOT / "www" / "index.html", root / "index.html")
    for p in photo_bank.iterdir():
        shutil.copy(p, root / "photos" / p.name)
    (root / "photos" / "corrupt.jpg").write_bytes(b"\xff\xd8\xff\xe0 definitely not a jpeg" * 20)
    server = make_server(root, "127.0.0.1", 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    s = Site(root, server.server_address[1])
    s.config()
    yield s
    server.shutdown()
    server.server_close()


@pytest.fixture
def page(browser):
    ctx = browser.new_context(viewport={"width": 800, "height": 480})
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg
    ctx.close()
    assert not errors, f"JavaScript errors: {errors}"


def state(page):
    text = page.locator("#state").text_content()
    return json.loads(text) if text else {}


def wait_for(page, pred, timeout=15, what="condition"):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = state(page)
        if last and pred(last):
            return last
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}; last state: {last}")


def overlay_opacity(page):
    return float(page.evaluate("getComputedStyle(document.getElementById('overlay')).opacity"))


def shot(page, name, settle=True):
    """Screenshot once the overlay has finished fading (it starts black) and,
    with settle=True, while no crossfade is in progress."""
    target = 1.0 if state(page).get("overlay") else 0.0
    end = time.time() + 5
    while abs(overlay_opacity(page) - target) > 0.001 and time.time() < end:
        page.wait_for_timeout(100)
    while settle and time.time() < end and page.evaluate(
            "[...document.querySelectorAll('.layer')].some(l => { const o = +getComputedStyle(l).opacity;"
            " return o > 0 && o < 1; })"):
        page.wait_for_timeout(30)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS / f"{name}.png"))


def entries(*names, **extra):
    return [{"file": n, "added": "2026-12-20T10:00:00-05:00", **extra} for n in names]


GOOD = list(PHOTOS)


# ---------------------------------------------------------------- tests

def test_first_photo_appears(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url())
    st = wait_for(page, lambda s: s["current"] and s["shown"] >= 1, what="first photo")
    assert st["current"] in GOOD and not st["empty"] and not st["overlay"]
    page.wait_for_timeout(400)  # let the fade finish
    vis = page.evaluate("""() => [...document.querySelectorAll('.layer')].map(l => ({
        op: getComputedStyle(l).opacity, src: l.querySelector('img').getAttribute('src'),
        nw: l.querySelector('img').naturalWidth }))""")
    shown = [v for v in vis if v["op"] == "1"]
    assert len(shown) == 1 and shown[0]["nw"] > 0 and shown[0]["src"].startswith("photos/")
    overflow = page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
    assert overflow == [800, 480], "no scrollbars / overflow"
    assert page.evaluate("getComputedStyle(document.body).cursor") == "none"
    shot(page, "01-first-photo")


def test_backdrop_fills_screen_around_portrait(site, page):
    site.photos(entries("b-portrait.jpg"))
    page.goto(site.url())
    wait_for(page, lambda s: s["current"] == "b-portrait.jpg")
    shot(page, "02-portrait-with-blurred-backdrop")
    # The left edge is the blurred backdrop: not black, but darker than the photo.
    from io import BytesIO
    im = Image.open(BytesIO(page.screenshot())).convert("RGB")
    edge = im.getpixel((20, 240))
    centre = im.getpixel((400, 240))
    assert sum(edge) > 30, f"backdrop should not be black: {edge}"
    assert sum(edge) < 0.75 * sum(centre), f"backdrop is darkened: {edge} vs {centre}"
    assert sum(centre) > 200, f"the photo itself is shown at full brightness: {centre}"


def test_crossfades_advance_without_repeats(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url())
    st = wait_for(page, lambda s: s["shown"] >= 7, timeout=25, what="7 slides")
    first_round = st["history"][:6]
    assert sorted(first_round) == sorted(GOOD), f"each photo once per round: {st['history']}"
    assert all(a != b for a, b in zip(st["history"], st["history"][1:])), "no back-to-back repeat"


def test_crossfade_midpoint(site, page):
    """Real timings (4 s slides, 2 s fade): mid-fade, the incoming photo is
    partly transparent over the outgoing one, which stays fully opaque."""
    site.photos(entries("a-landscape.jpg", "e-wide.jpg"))
    site.config(slide_seconds=4, fade_seconds=2)
    page.goto(site.base + "?test=1&now=2026-12-25T12:00")
    st = wait_for(page, lambda s: s["shown"] >= 1)
    assert st["slideMs"] == 4000 and st["fadeMs"] == 2000
    wait_for(page, lambda s: s["shown"] >= 2, timeout=8, what="second slide")
    page.wait_for_timeout(800)
    ops = page.evaluate("""() => [...document.querySelectorAll('.layer')]
        .map(l => [+getComputedStyle(l).zIndex, +getComputedStyle(l).opacity])
        .sort((a, b) => b[0] - a[0])""")
    (top_z, top_op), (_, under_op) = ops
    assert 0.05 < top_op < 0.95, f"incoming layer mid-fade: {ops}"
    assert under_op == 1, "outgoing layer stays opaque underneath (no dip to black)"
    shot(page, "10-mid-crossfade", settle=False)


def test_new_photo_shows_next(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url())
    wait_for(page, lambda s: s["shown"] >= 2, what="slideshow running")
    site.photos(entries(*GOOD) + entries("new-photo.jpg"))
    st = wait_for(page, lambda s: s["listSize"] == 7, what="new list")
    seen_at = st["shown"]
    st = wait_for(page, lambda s: "new-photo.jpg" in s["history"], timeout=10, what="new photo shown")
    position = st["shown"] - (len(st["history"]) - st["history"].index("new-photo.jpg")) + 1
    assert position <= seen_at + 2, f"new photo should come next (shown {position}, list seen at {seen_at})"
    page.wait_for_timeout(400)
    if state(page)["current"] == "new-photo.jpg":
        shot(page, "03-new-photo")


def test_empty_list_shows_friendly_screen_then_first_photo(site, page):
    site.photos([])
    page.goto(site.url())
    wait_for(page, lambda s: s["empty"], what="empty screen")
    assert page.locator("#empty").is_visible()
    assert "Send a photo to the frame's Telegram bot" in page.locator("#empty").inner_text()
    shot(page, "04-empty")
    site.photos(entries("d-square.jpg"))
    wait_for(page, lambda s: s["current"] == "d-square.jpg" and not s["empty"], what="first photo after empty")
    assert not page.locator("#empty").is_visible()


def test_missing_photos_json_counts_as_empty(site, page):
    page.goto(site.url())
    wait_for(page, lambda s: s["empty"] and s["loaded"], what="empty screen")


def test_broken_images_are_skipped(site, page):
    site.photos(entries("missing.jpg", "a-landscape.jpg", "corrupt.jpg", "c-panorama.jpg"))
    page.goto(site.url())
    st = wait_for(page, lambda s: s["shown"] >= 5 and s["failed"] >= 2, timeout=25, what="skips")
    assert set(st["history"]) <= {"a-landscape.jpg", "c-panorama.jpg"}
    shot(page, "05-after-skipping-broken")


def test_all_broken_does_not_hang(site, page):
    site.photos(entries("missing.jpg", "corrupt.jpg"))
    page.goto(site.url())
    st = wait_for(page, lambda s: s["failed"] >= 4, what="repeated failures")
    assert st["current"] is None and st["shown"] == 0


def test_malformed_json_keeps_last_good_list(site, page):
    site.photos(entries(*GOOD[:3]))
    page.goto(site.url())
    wait_for(page, lambda s: s["shown"] >= 1)
    site.photos("{ this is not json")
    st = wait_for(page, lambda s: s["lastFetchError"], what="fetch error noticed")
    assert st["listSize"] == 3
    before = st["shown"]
    st = wait_for(page, lambda s: s["shown"] >= before + 2, what="still advancing")
    assert st["current"] in GOOD[:3]
    site.photos('{"photos": "nope"}')  # valid JSON, wrong shape
    wait_for(page, lambda s: "unexpected format" in s["lastFetchError"], what="shape error")
    assert state(page)["listSize"] == 3


def test_plain_list_of_filenames(site, page):
    site.photos(json.dumps(["c-panorama.jpg", "e-wide.jpg"]))
    page.goto(site.url())
    st = wait_for(page, lambda s: s["shown"] >= 2)
    assert set(st["history"]) <= {"c-panorama.jpg", "e-wide.jpg"} and st["listSize"] == 2


def test_quiet_hours_overlay(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url("fast=1&test=1&now=2026-12-25T23:30"))
    st = wait_for(page, lambda s: s["loaded"], what="load")
    assert st["overlay"] and st["quiet"]
    page.wait_for_timeout(2000)
    assert state(page)["shown"] == 0, "slideshow rests under the overlay"
    assert page.evaluate("getComputedStyle(document.getElementById('overlay')).opacity") == "1"
    shot(page, "06-quiet-hours-overlay")


@pytest.mark.parametrize("now,quiet", [("06:59", True), ("07:00", False), ("22:59", False),
                                       ("23:00", True), ("00:00", True), ("12:00", False)])
def test_quiet_hours_boundaries(site, page, now, quiet):
    site.photos(entries("a-landscape.jpg"))
    page.goto(site.url(f"fast=1&test=1&now=2026-12-25T{now}"))
    st = wait_for(page, lambda s: s["loaded"])
    assert st["quiet"] is quiet


def test_overlay_lifts_when_quiet_hours_end(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url("fast=1&test=1&now=2026-12-25T06:59:58"))
    wait_for(page, lambda s: s["loaded"] and s["overlay"])
    st = wait_for(page, lambda s: not s["overlay"] and s["shown"] >= 1, timeout=10, what="morning")
    page.wait_for_timeout(1800)
    assert page.evaluate("getComputedStyle(document.getElementById('overlay')).opacity") == "0"


def test_paused_shows_black(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url())
    wait_for(page, lambda s: s["shown"] >= 1)
    site.config(paused=True)
    st = wait_for(page, lambda s: s["paused"] and s["overlay"], what="pause")
    page.wait_for_timeout(1700)
    assert page.evaluate("getComputedStyle(document.getElementById('overlay')).opacity") == "1"
    shown = state(page)["shown"]
    page.wait_for_timeout(2000)
    assert state(page)["shown"] == shown, "no advancing while paused"
    site.config(paused=False)
    wait_for(page, lambda s: not s["overlay"] and s["shown"] > shown, what="resume")


def test_captions(site, page):
    site.config(captions=True)
    site.photos([{"file": "a-landscape.jpg", "from": "Mom", "taken": "2026-12-24",
                  "added": "2026-12-25T09:00:00-05:00"}])
    page.goto(site.url())
    st = wait_for(page, lambda s: s["caption"], what="caption")
    assert st["caption"] == "from Mom · Dec 24"
    page.wait_for_timeout(400)
    shot(page, "07-caption")
    site.photos([{"file": "e-wide.jpg", "from": "Dad", "taken": "2019-07-04"}])
    st = wait_for(page, lambda s: s["current"] == "e-wide.jpg", what="second photo")
    assert st["caption"] == "from Dad · Jul 4, 2019"


def test_captions_off_by_default(site, page):
    site.photos([{"file": "a-landscape.jpg", "from": "Mom", "taken": "2026-12-24"}])
    page.goto(site.url())
    st = wait_for(page, lambda s: s["shown"] >= 1)
    assert st["caption"] == ""


def test_dom_does_not_grow(site, page):
    site.photos(entries(*GOOD))
    page.goto(site.url())
    wait_for(page, lambda s: s["shown"] >= 1)
    count = lambda: page.evaluate("document.getElementsByTagName('*').length")
    before = count()
    st = wait_for(page, lambda s: s["shown"] >= 12, timeout=30, what="12 slides")
    assert count() == before
    assert len(st["history"]) <= 12


def test_other_resolution_and_rotation(site, browser):
    """Portrait panel (ROTATE=90/270) and a full-HD screen both lay out."""
    site.photos(entries("a-landscape.jpg"))
    for w, h, name in ((480, 800, "08-rotated-480x800"), (1920, 1080, "09-1920x1080")):
        ctx = browser.new_context(viewport={"width": w, "height": h})
        pg = ctx.new_page()
        pg.goto(site.url())
        wait_for(pg, lambda s: s["shown"] >= 1)
        pg.wait_for_timeout(400)
        assert pg.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]") == [w, h]
        shot(pg, name)
        ctx.close()


def test_web_server_hides_dotfiles_and_listings(site):
    import urllib.error
    import urllib.request
    (site.root / ".secret").write_text("x")
    for path in (".secret", "photos/", "photos/.lock"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(site.base + path)
        assert exc.value.code == 404
    with urllib.request.urlopen(site.base + "config.json") as r:
        assert r.headers["Cache-Control"] == "no-store"


def test_watermark_stays_above_the_photos(site, page):
    site.photos([{"file": f} for f in PHOTOS])
    page.goto(site.url())
    wait_for(page, lambda s: s["shown"] >= 1, what="first photo")
    box = page.locator("#watermark").bounding_box()
    assert 0 <= 800 - (box["x"] + box["width"]) < 24 and 0 <= 480 - (box["y"] + box["height"]) < 24
    for _ in range(30):  # across several slides and fades
        assert page.evaluate("""() => {
            const z = (e) => +getComputedStyle(e).zIndex, mark = document.getElementById('watermark');
            return [...document.querySelectorAll('.layer')].every((l) => z(l) < z(mark));
        }""")
        page.wait_for_timeout(100)
    assert page.locator("#watermark").bounding_box() == box
    page.screenshot(path=ARTIFACTS / "watermark.png")


def test_long_caption_stops_before_the_watermark(site, page):
    site.config(captions=True)
    site.photos([{"file": "a-landscape.jpg", "from": "Somebody with a very long name " * 6, "taken": "2024-07-04"}])
    page.goto(site.url())
    s = wait_for(page, lambda s: s["shown"] >= 1 and s["caption"], what="caption")
    assert s["caption"]
    right = page.evaluate("""() => Math.max(...[...document.querySelectorAll('.caption')]
        .filter((c) => c.textContent).map((c) => c.getBoundingClientRect().right))""")
    assert right < page.locator("#watermark").bounding_box()["x"]
