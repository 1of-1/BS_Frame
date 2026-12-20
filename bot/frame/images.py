"""Photo pipeline and photo library, shared by the bot and the ingest tool.

process_image() turns uploaded bytes into a display-ready JPEG (no disk I/O).
Library manages www/photos/, www/archive/ and www/photos.json: duplicate
detection, atomic writes, an fcntl lock (the bot and ingest may run at the
same time), the MAX_PHOTOS archive cap, /undo and /recent.

photos.json schema (version 1):
    {"version": 1, "updated": "<iso8601>", "count": N,
     "photos": [{"file": "20261224-153012-ab12cd34.jpg",
                 "added": "2026-12-24T15:30:12-05:00",
                 "from": "Mom", "from_id": 123456789,
                 "taken": "2026-12-24", "sha256": "...",
                 "width": 1600, "height": 1200}, ...]}
The page also accepts a bare list of objects or a bare list of filenames.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps, UnidentifiedImageError

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:  # pragma: no cover - the venv always has it
    HEIF_AVAILABLE = False

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 20 * 1024 * 1024  # also the Bot API download limit
# Pixel caps, checked from the header before anything is decoded. JPEG gets a
# higher cap because draft() lets libjpeg decode it at 1/2, 1/4 or 1/8 scale,
# so even a 200 MP phone photo needs little memory. Other formats decode at
# full size (3-4 bytes per pixel, plus copies while converting), so they are
# capped lower for a 3 GB Pi. 64 MP still covers 48 MP iPhone HEICs.
MAX_PIXELS_JPEG = 250_000_000
MAX_PIXELS_OTHER = 64_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS_JPEG  # Pillow's own bomb check, as a backstop

# Decoders Pillow may use. Multi-picture JPEGs (MPO) open through the JPEG
# decoder and report format "MPO", so both names are accepted afterwards.
OPEN_FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "HEIF")
JPEG_QUALITY = 88
SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}


class ImageError(Exception):
    """A photo could not be used. str(exc) is safe to show to the sender."""


class UnsupportedImage(ImageError):
    pass


class TooLarge(ImageError):
    pass


@dataclass
class Processed:
    jpeg: bytes
    sha256: str
    width: int
    height: int
    taken: str | None  # 'YYYY-MM-DD' from EXIF, if present


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _exif_date(im: Image.Image) -> str | None:
    try:
        exif = im.getexif()
        raw = exif.get_ifd(0x8769).get(36867) or exif.get(36867) or exif.get(306)
    except Exception:  # malformed EXIF is common; never fail a photo for it
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "ignore")
    m = re.match(r"^\s*(\d{4})[:\-](\d{2})[:\-](\d{2})", str(raw or ""))
    if not m:
        return None
    year, month, day = map(int, m.groups())
    if not (1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _to_rgb_on_black(im: Image.Image) -> Image.Image:
    has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    if has_alpha:
        rgba = im.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (0, 0, 0))
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def process_image(data: bytes, max_edge: int = 1600) -> Processed:
    """Validate, orient, flatten, resize and re-encode one image."""
    if len(data) > MAX_FILE_BYTES:
        raise TooLarge("That file is over 20 MB, which is too big for the frame.")
    if not data:
        raise UnsupportedImage("That file is empty.")
    sha = sha256_hex(data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            im = Image.open(io.BytesIO(data), formats=OPEN_FORMATS)
            fmt = im.format
            w, h = im.size
            limit = MAX_PIXELS_JPEG if fmt in ("JPEG", "MPO") else MAX_PIXELS_OTHER
            if w * h > limit or w <= 0 or h <= 0:
                raise TooLarge(f"That image is {w}×{h} pixels, which is too big to open safely.")
            if fmt in ("JPEG", "MPO"):
                # Decode at reduced scale when the photo is far bigger than needed.
                im.draft("RGB", (max_edge, max_edge))
            if getattr(im, "n_frames", 1) > 1:
                im.seek(0)  # GIF / animated WebP: first frame only
            taken = _exif_date(im)
            icc = im.info.get("icc_profile")
            im.load()
            im = ImageOps.exif_transpose(im)
            im = _to_rgb_on_black(im)
            im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            save_kwargs = dict(quality=JPEG_QUALITY, progressive=True, optimize=True)
            if icc:
                save_kwargs["icc_profile"] = icc  # keep colour (e.g. iPhone Display P3)
            im.save(out, "JPEG", **save_kwargs)
    except ImageError:
        raise
    except UnidentifiedImageError as exc:
        raise UnsupportedImage(
            "Sorry, that isn't a photo the frame can show (JPEG, PNG, WebP, GIF or HEIC)."
        ) from exc
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise TooLarge("That image is too big to open safely.") from exc
    except (OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ImageError("Sorry, that photo looks damaged and couldn't be opened.") from exc
    except Exception as exc:  # any other decoder bug must not escape as a crash
        log.exception("unexpected error while decoding an image")
        raise ImageError("Sorry, that photo couldn't be opened.") from exc
    return Processed(out.getvalue(), sha, im.width, im.height, taken)


# ---------------------------------------------------------------- file helpers

def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via a temp file in the same directory, fsync, then os.replace."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        dfd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


@contextlib.contextmanager
def file_lock(lock_path: Path):
    """Exclusive advisory lock. Lock a separate file: photos.json itself is
    replaced on every write, so a lock on it would not be shared."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


# ---------------------------------------------------------------- library

@dataclass
class AddResult:
    status: str  # 'added' | 'duplicate'
    entry: dict
    count: int  # photos on the frame afterwards


def added_ts(entry: dict) -> float:
    """Sort key: the 'added' time as a timestamp (ISO strings with different
    UTC offsets, e.g. across a DST change, do not sort correctly as text)."""
    try:
        return datetime.fromisoformat(entry.get("added") or "").timestamp()
    except (TypeError, ValueError):
        return 0.0


_NAME_RE = re.compile(r"^(\d{8})-(\d{6})-[0-9a-f]+\.jpg$")


class Library:
    def __init__(self, www_dir: Path, max_photos: int = 2000, tz: str | None = None,
                 max_edge: int = 1600):
        self.www = Path(www_dir)
        self.photos_dir = self.www / "photos"
        self.archive_dir = self.www / "archive"
        self.json_path = self.www / "photos.json"
        self.lock_path = self.photos_dir / ".lock"
        self.max_photos = max_photos
        self.max_edge = max_edge
        try:
            self.tz = ZoneInfo(tz) if tz else None
        except Exception:
            log.warning("unknown time zone %r; using the system time zone", tz)
            self.tz = None

    # -- basics

    def ensure_dirs(self) -> None:
        self.photos_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)

    def now(self) -> datetime:
        return datetime.now(self.tz) if self.tz else datetime.now().astimezone()

    @contextlib.contextmanager
    def locked(self):
        self.ensure_dirs()
        with file_lock(self.lock_path):
            yield

    def _read(self) -> list[dict]:
        """Read photos.json (caller holds the lock). Self-heals from disk."""
        try:
            raw = json.loads(self.json_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._rebuild_from_disk() if any(self.photos_dir.glob("*.jpg")) else []
        except (OSError, ValueError) as exc:
            log.error("photos.json is unreadable (%s); rebuilding it from www/photos/", exc)
            return self._rebuild_from_disk()
        items = raw.get("photos", []) if isinstance(raw, dict) else raw
        photos = []
        for item in items if isinstance(items, list) else []:
            if isinstance(item, str):
                item = {"file": item}
            if isinstance(item, dict) and isinstance(item.get("file"), str):
                photos.append(item)
        return photos

    def _rebuild_from_disk(self) -> list[dict]:
        photos = []
        for p in sorted(self.photos_dir.glob("*.jpg")):
            entry = {"file": p.name}
            m = _NAME_RE.match(p.name)
            if m:
                dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
                entry["added"] = dt.replace(tzinfo=self.now().tzinfo).isoformat()
            photos.append(entry)
        return photos

    def _write(self, photos: list[dict]) -> None:
        doc = {"version": 1, "updated": self.now().isoformat(timespec="seconds"),
               "count": len(photos), "photos": photos}
        atomic_write_bytes(self.json_path, (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode())

    def photos(self) -> list[dict]:
        with self.locked():
            return self._read()

    def count(self) -> int:
        return len(self.photos())

    # -- adding

    def has_sha(self, sha: str) -> dict | None:
        for p in self.photos():
            if p.get("sha256") == sha:
                return p
        return None

    def add(self, data: bytes, sender: str | None = None, sender_id: int | None = None,
            dry_run: bool = False) -> AddResult:
        """Process and store one image. Raises ImageError for unusable files."""
        sha = sha256_hex(data)
        existing = self.has_sha(sha)  # cheap check before the expensive decode
        if existing:
            return AddResult("duplicate", existing, self.count())
        processed = process_image(data, self.max_edge)
        now = self.now()
        entry = {
            "file": f"{now:%Y%m%d-%H%M%S}-{sha[:8]}.jpg",
            "added": now.isoformat(timespec="seconds"),
            "from": sender or None,
            "from_id": sender_id,
            "taken": processed.taken,
            "sha256": sha,
            "width": processed.width,
            "height": processed.height,
        }
        if dry_run:
            return AddResult("added", entry, self.count() + 1)
        with self.locked():
            photos = self._read()
            for p in photos:  # re-check under the lock: another process may have won
                if p.get("sha256") == sha:
                    return AddResult("duplicate", p, len(photos))
            atomic_write_bytes(self.photos_dir / entry["file"], processed.jpeg)
            photos.append(entry)
            photos = self._archive_overflow(photos)
            self._write(photos)
            return AddResult("added", entry, len(photos))

    def _archive_overflow(self, photos: list[dict]) -> list[dict]:
        """Past max_photos, move the oldest to www/archive/. Never deletes."""
        excess = len(photos) - self.max_photos
        if excess <= 0:
            return photos
        order = sorted(range(len(photos)), key=lambda i: (added_ts(photos[i]), i))
        drop = set(order[:excess])
        moved = []
        for i in sorted(drop):
            entry = photos[i]
            src = self.photos_dir / entry["file"]
            try:
                os.replace(src, self.archive_dir / entry["file"])
            except FileNotFoundError:
                log.warning("archive: %s was already missing", src.name)
            moved.append({**entry, "archived": self.now().isoformat(timespec="seconds")})
        index = self.archive_dir / "index.json"
        try:
            archived = json.loads(index.read_text(encoding="utf-8"))
            if not isinstance(archived, list):
                archived = []
        except (OSError, ValueError):
            archived = []
        atomic_write_bytes(index, (json.dumps(archived + moved, indent=1, ensure_ascii=False) + "\n").encode())
        log.info("archived %d old photo(s) to keep the frame at %d", len(moved), self.max_photos)
        return [p for i, p in enumerate(photos) if i not in drop]

    # -- removing / listing

    def undo_last(self, sender_id: int, within: timedelta = timedelta(hours=24)) -> dict | None:
        """Remove the newest photo this sender added within `within`."""
        with self.locked():
            photos = self._read()
            cutoff = self.now() - within
            for i in range(len(photos) - 1, -1, -1):
                p = photos[i]
                if p.get("from_id") != sender_id:
                    continue
                try:
                    added = datetime.fromisoformat(p.get("added", ""))
                except ValueError:
                    continue
                if added.tzinfo is None:
                    added = added.replace(tzinfo=cutoff.tzinfo)
                if added < cutoff:
                    return None  # list is in add order, so nothing newer remains
                with contextlib.suppress(FileNotFoundError):
                    (self.photos_dir / p["file"]).unlink()
                del photos[i]
                self._write(photos)
                return p
            return None

    def recent(self, n: int = 5) -> list[dict]:
        photos = self.photos()
        order = sorted(range(len(photos)), key=lambda i: (added_ts(photos[i]), i), reverse=True)
        return [photos[i] for i in order[:n]]
