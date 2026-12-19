"""Fixture images generated in code."""

import io
import struct
import zlib

from PIL import Image, ImageDraw

# The 8 EXIF orientations and the transform that *undoes* each one, i.e. what
# a viewer must apply to the stored pixels to show the photo upright.
UNDO = {
    1: None,
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
# Each of these transforms is its own inverse except the 90/270 pair.
INVERSE = {**UNDO, 6: Image.Transpose.ROTATE_90, 8: Image.Transpose.ROTATE_270}

RED, GREEN, BLUE, WHITE = (230, 20, 20), (20, 200, 20), (20, 20, 230), (255, 255, 255)


def upright(w=300, h=200):
    """Landscape image with a red top-left quadrant and green top-right."""
    im = Image.new("RGB", (w, h), WHITE)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, w // 2 - 1, h // 2 - 1], fill=RED)
    d.rectangle([w // 2, 0, w - 1, h // 2 - 1], fill=GREEN)
    d.rectangle([0, h // 2, w - 1, h - 1], fill=BLUE)
    return im


def to_bytes(im, fmt="JPEG", **kw):
    buf = io.BytesIO()
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def jpeg_with_orientation(orientation, date="2019:07:04 10:11:12"):
    """Store the upright image as a camera would for this orientation."""
    im = upright()
    if INVERSE[orientation] is not None:
        im = im.transpose(INVERSE[orientation])
    exif = Image.Exif()
    exif[0x0112] = orientation
    if date:
        exif.get_ifd(0x8769)[36867] = date
    return to_bytes(im, "JPEG", exif=exif.tobytes(), quality=95)


def solid(color, size=(64, 48), fmt="JPEG", **kw):
    return to_bytes(Image.new("RGB", size, color), fmt, **kw)


def unique_jpeg(i, size=(120, 90)):
    im = Image.new("RGB", size, ((i * 37) % 256, (i * 91) % 256, (i * 53) % 256))
    ImageDraw.Draw(im).text((5, 5), str(i), fill=WHITE)
    return to_bytes(im, "JPEG", quality=90)


def png_bomb(width=40000, height=40000):
    """A tiny PNG whose header claims a huge size."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b"")


def px(im, x, y):
    return im.convert("RGB").getpixel((x, y))


def near(a, b, tol=40):
    return all(abs(p - q) <= tol for p, q in zip(a, b))
