"""Photo pipeline tests. All fixtures are generated in code."""

import io
import json
import multiprocessing
import os
from datetime import timedelta

import pillow_heif
import pytest
from PIL import Image

from frame import images
from frame.images import ImageError, Library, TooLarge, UnsupportedImage, process_image
from imgutil import (BLUE, GREEN, RED, jpeg_with_orientation, near, png_bomb, px, solid,
                     to_bytes, unique_jpeg, upright)


def decode(processed):
    im = Image.open(io.BytesIO(processed.jpeg))
    assert im.format == "JPEG"
    return im


# ---------------------------------------------------------------- process_image

@pytest.mark.parametrize("orientation", range(1, 9))
def test_all_exif_orientations_come_out_upright(orientation):
    out = process_image(jpeg_with_orientation(orientation))
    im = decode(out)
    assert im.size == (300, 200), "landscape again after applying the orientation"
    assert near(px(im, 30, 30), RED), "red quadrant ends up top-left"
    assert near(px(im, 270, 30), GREEN), "green quadrant ends up top-right"
    assert near(px(im, 150, 180), BLUE)
    assert out.taken == "2019-07-04"
    assert "exif" not in im.info or b"\x01\x12" not in im.info.get("exif", b""), "no stale orientation"


def test_output_is_progressive_jpeg():
    im = decode(process_image(jpeg_with_orientation(1)))
    assert im.info.get("progressive") or im.info.get("progression")


def test_heic_is_accepted():
    pillow_heif.register_heif_opener()
    data = to_bytes(upright(), "HEIF", quality=90)
    out = process_image(data)
    im = decode(out)
    assert im.size == (300, 200)
    assert near(px(im, 30, 30), RED, tol=50)


def test_png_transparency_goes_on_black():
    im = Image.new("RGBA", (100, 100), (255, 255, 255, 0))  # fully transparent white
    for x in range(30, 70):
        for y in range(30, 70):
            im.putpixel((x, y), (*RED, 255))
    out = decode(process_image(to_bytes(im, "PNG")))
    assert out.mode == "RGB"
    assert near(px(out, 5, 5), (0, 0, 0), tol=10), "transparent corner is black, not white"
    assert near(px(out, 50, 50), RED)


def test_palette_png_with_transparency():
    im = Image.new("P", (40, 40), 0)
    im.putpalette([255, 255, 255] + [0, 200, 0] * 255)
    im.info["transparency"] = 0
    out = decode(process_image(to_bytes(im, "PNG", transparency=0)))
    assert near(px(out, 1, 1), (0, 0, 0), tol=10)


def test_gif_uses_first_frame():
    frames = [Image.new("RGB", (50, 50), RED), Image.new("RGB", (50, 50), BLUE)]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=100)
    out = decode(process_image(buf.getvalue()))
    assert near(px(out, 25, 25), RED)


def test_webp_is_accepted():
    out = decode(process_image(solid(GREEN, fmt="WEBP")))
    assert near(px(out, 10, 10), GREEN)


def test_huge_image_is_resized_to_max_edge():
    big = Image.new("RGB", (9000, 6000), BLUE)
    data = to_bytes(big, "JPEG", quality=70)
    del big
    out = process_image(data, max_edge=1600)
    assert (out.width, out.height) == (1600, 1067)
    assert decode(out).size == (1600, 1067)


def test_large_rotated_jpeg_uses_draft_and_orientation():
    """A 4000x3000 camera JPEG with orientation 6 (decoded at reduced scale)."""
    from imgutil import INVERSE
    im = upright(4000, 3000).transpose(INVERSE[6])  # stored sideways: 3000x4000
    exif = Image.Exif()
    exif[0x0112] = 6
    out = process_image(to_bytes(im, "JPEG", exif=exif.tobytes(), quality=85), max_edge=1600)
    assert (out.width, out.height) == (1600, 1200)
    shown = decode(out)
    assert near(px(shown, 200, 150), RED) and near(px(shown, 1400, 150), GREEN)


def test_portrait_resize_limits_long_edge():
    out = process_image(to_bytes(Image.new("RGB", (2000, 4000), RED), "PNG"), max_edge=1000)
    assert (out.width, out.height) == (500, 1000)


def test_small_image_is_not_upscaled():
    out = process_image(solid(RED, size=(320, 240)))
    assert (out.width, out.height) == (320, 240)


def test_decompression_bomb_is_rejected():
    with pytest.raises(TooLarge):
        process_image(png_bomb())


def test_file_over_20mb_is_rejected():
    with pytest.raises(TooLarge):
        process_image(b"\xff\xd8" + b"\0" * (images.MAX_FILE_BYTES + 1))


def test_corrupt_jpeg_is_rejected():
    data = jpeg_with_orientation(1)
    with pytest.raises(ImageError):
        process_image(data[: len(data) // 3])


def test_garbage_with_jpeg_magic_is_rejected():
    with pytest.raises(ImageError):
        process_image(b"\xff\xd8\xff\xe0" + os.urandom(2000))


def test_non_image_is_rejected_politely():
    with pytest.raises(UnsupportedImage) as exc:
        process_image(b"%PDF-1.4 this is not a photo\n" * 10)
    assert "JPEG" in str(exc.value)


def test_unlisted_format_is_rejected():
    with pytest.raises(UnsupportedImage):
        process_image(solid(RED, fmt="BMP"))


def test_empty_file_is_rejected():
    with pytest.raises(UnsupportedImage):
        process_image(b"")


# ---------------------------------------------------------------- Library

@pytest.fixture
def lib(tmp_path):
    lib = Library(tmp_path / "www", max_photos=2000, tz="America/New_York")
    lib.ensure_dirs()
    return lib


def read_json(lib):
    return json.loads(lib.json_path.read_text())


def test_add_writes_file_and_json(lib):
    res = lib.add(jpeg_with_orientation(6), sender="Mom", sender_id=11)
    assert res.status == "added" and res.count == 1
    doc = read_json(lib)
    assert doc["version"] == 1 and doc["count"] == 1
    entry = doc["photos"][0]
    assert entry["from"] == "Mom" and entry["from_id"] == 11
    assert entry["taken"] == "2019-07-04"
    import re
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}\.jpg", entry["file"])
    assert (lib.photos_dir / entry["file"]).is_file()
    assert entry["added"].endswith(("-05:00", "-04:00"))


def test_duplicates_are_skipped(lib):
    data = unique_jpeg(1)
    assert lib.add(data, "Mom", 1).status == "added"
    res = lib.add(data, "Dad", 2)
    assert res.status == "duplicate" and res.count == 1
    assert res.entry["from"] == "Mom"
    assert len(list(lib.photos_dir.glob("*.jpg"))) == 1


def test_failed_photo_leaves_library_untouched(lib):
    lib.add(unique_jpeg(1))
    before = lib.json_path.read_bytes()
    with pytest.raises(ImageError):
        lib.add(b"not an image at all")
    assert lib.json_path.read_bytes() == before


def test_dry_run_writes_nothing(lib):
    res = lib.add(unique_jpeg(1), dry_run=True)
    assert res.status == "added"
    assert not lib.json_path.exists()
    assert not list(lib.photos_dir.glob("*.jpg"))


def test_atomic_write_keeps_old_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "photos.json"
    target.write_text('{"old": true}')

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(images.os, "replace", boom)
    with pytest.raises(OSError):
        images.atomic_write_bytes(target, b'{"new": true}')
    assert target.read_text() == '{"old": true}'
    assert list(tmp_path.iterdir()) == [target], "temp file cleaned up"


def test_atomic_write_replaces(tmp_path):
    target = tmp_path / "x.json"
    images.atomic_write_bytes(target, b"1")
    images.atomic_write_bytes(target, b"2")
    assert target.read_bytes() == b"2"
    assert oct(target.stat().st_mode & 0o777) == "0o644"


def test_corrupt_json_is_rebuilt_from_disk(lib):
    lib.add(unique_jpeg(1))
    lib.add(unique_jpeg(2))
    lib.json_path.write_text("{ this is not json")
    photos = lib.photos()
    assert len(photos) == 2
    lib.add(unique_jpeg(3))
    assert read_json(lib)["count"] == 3


def test_plain_list_json_is_accepted(lib):
    lib.json_path.write_text('["a.jpg", {"file": "b.jpg"}, 42]')
    assert [p["file"] for p in lib.photos()] == ["a.jpg", "b.jpg"]


def _add_many(www, start, n, queue):
    lib = Library(www, max_photos=1000)
    statuses = [lib.add(unique_jpeg(i), sender=f"p{start}").status for i in range(start, start + n)]
    queue.put(statuses)


def test_two_processes_writing_at_once(lib):
    ctx = multiprocessing.get_context("fork")
    q = ctx.Queue()
    procs = [ctx.Process(target=_add_many, args=(lib.www, s, 15, q)) for s in (0, 100)]
    for p in procs:
        p.start()
    results = [q.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=60)
        assert p.exitcode == 0
    assert all(s == "added" for r in results for s in r)
    doc = read_json(lib)
    assert doc["count"] == 30 and len({p["file"] for p in doc["photos"]}) == 30
    assert len(list(lib.photos_dir.glob("*.jpg"))) == 30
    assert not list(lib.www.rglob("*.tmp"))


def test_same_photo_from_two_processes_is_stored_once(lib):
    ctx = multiprocessing.get_context("fork")
    q = ctx.Queue()

    procs = [ctx.Process(target=_add_many, args=(lib.www, 7, 1, q)) for _ in range(4)]
    for p in procs:
        p.start()
    results = sorted(q.get(timeout=60)[0] for _ in procs)
    for p in procs:
        p.join(timeout=60)
    assert results.count("added") == 1
    assert read_json(lib)["count"] == 1


def test_archive_cap_moves_oldest_and_never_deletes(tmp_path):
    lib = Library(tmp_path / "www", max_photos=10)
    added = [lib.add(unique_jpeg(i)).entry["file"] for i in range(14)]
    doc = read_json(lib)
    assert doc["count"] == 10
    kept = [p["file"] for p in doc["photos"]]
    assert kept == added[4:], "the four oldest were archived"
    for name in added[:4]:
        assert (lib.archive_dir / name).is_file()
        assert not (lib.photos_dir / name).exists()
    index = json.loads((lib.archive_dir / "index.json").read_text())
    assert [p["file"] for p in index] == added[:4]
    assert all("archived" in p for p in index)
    total = len(list(lib.photos_dir.glob("*.jpg"))) + len(list(lib.archive_dir.glob("*.jpg")))
    assert total == 14


def test_undo_removes_senders_last_photo(lib):
    a = lib.add(unique_jpeg(1), "Mom", 1).entry
    b = lib.add(unique_jpeg(2), "Mom", 1).entry
    c = lib.add(unique_jpeg(3), "Dad", 2).entry
    removed = lib.undo_last(1)
    assert removed["file"] == b["file"]
    assert not (lib.photos_dir / b["file"]).exists()
    assert [p["file"] for p in lib.photos()] == [a["file"], c["file"]]
    assert lib.undo_last(1)["file"] == a["file"]
    assert lib.undo_last(1) is None
    assert lib.count() == 1


def test_undo_ignores_photos_older_than_24h(lib):
    lib.add(unique_jpeg(1), "Mom", 1)
    doc = read_json(lib)
    old = (lib.now() - timedelta(hours=25)).isoformat()
    doc["photos"][0]["added"] = old
    lib.json_path.write_text(json.dumps(doc))
    assert lib.undo_last(1) is None
    assert lib.count() == 1


def test_recent_is_newest_first(lib):
    for i in range(7):
        lib.add(unique_jpeg(i), f"sender{i}", i)
    doc = read_json(lib)
    for i, p in enumerate(doc["photos"]):
        p["added"] = f"2026-12-{10 + i:02d}T12:00:00-05:00"
    lib.json_path.write_text(json.dumps(doc))
    assert [p["from"] for p in lib.recent(5)] == [f"sender{i}" for i in (6, 5, 4, 3, 2)]
