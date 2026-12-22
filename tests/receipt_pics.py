"""Pictures for the receipt tests, drawn here: real receipts carry names and phone numbers."""
from __future__ import annotations

import base64
import io
import random

from PIL import Image, ImageDraw, ImageFilter

LIME, PURPLE = (141, 199, 63), (123, 30, 161)


def _jpeg(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def _tick(d: ImageDraw.ImageDraw, cx: int, cy: int, r: int, colour) -> None:
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)
    d.line((cx - r // 2, cy, cx - r // 8, cy + r // 3, cx + r // 2, cy - r // 3), fill="white", width=max(3, r // 6))


def _lines(d: ImageDraw.ImageDraw, w: int, y: int, rows: int, seed: int) -> None:
    rnd = random.Random(seed)
    for i in range(rows):
        d.rectangle((40, y + i * 50, 40 + rnd.randint(120, 200), y + i * 50 + 14), fill=(120, 120, 120))
        d.rectangle((w - 40 - rnd.randint(100, 220), y + i * 50, w - 40, y + i * 50 + 14), fill=(20, 20, 20))


def telebirr(seed: int = 1) -> bytes:
    """The telebirr "Successful" screen: white, a lime circle with a tick at the top, then the details."""
    w, h = 591, 1280
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    _tick(d, w // 2, 90, 38, LIME)
    d.rectangle((w // 2 - 50, 145, w // 2 + 50, 160), fill=LIME)            # "Successful"
    d.rectangle((180, 310, 410, 350), fill=(10, 10, 10))                       # the amount
    _lines(d, w, 460, 6, seed)
    d.rounded_rectangle((300, 1095, 465, 1155), 12, fill=LIME)                 # OK
    return _jpeg(img)


def cbe(seed: int = 1) -> bytes:
    """The CBE success screen: a purple band, a purple circle with a tick in a white ring, a grey summary."""
    w, h = 591, 1280
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w, 230), fill=PURPLE)
    d.ellipse((w // 2 - 80, 145, w // 2 + 80, 305), fill="white")
    _tick(d, w // 2, 225, 66, PURPLE)
    d.rounded_rectangle((30, 360, w - 30, 1060), 18, fill=(242, 242, 242))
    _lines(d, w, 440, 8, seed)
    return _jpeg(img)


def photo(seed: int = 1) -> bytes:
    """A camera picture: noise and colour everywhere, no flat screen."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (60, 100))
    img.putdata([(rnd.randint(60, 200), rnd.randint(40, 180), rnd.randint(20, 160)) for _ in range(60 * 100)])
    return _jpeg(img.resize((360, 600), Image.BICUBIC).filter(ImageFilter.GaussianBlur(3)))


def data_url(raw: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()
