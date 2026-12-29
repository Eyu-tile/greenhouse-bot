"""Pictures for the receipt tests, drawn here: real receipts carry names and phone numbers."""
from __future__ import annotations

import base64
import io
import math
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

LIME, PURPLE = (141, 199, 63), (123, 30, 161)
WEB_PURPLE, STAMP = (128, 32, 112), (92, 62, 150)
INDIGO = (52, 50, 132)                               # Awash    # the CBE web receipt's heading band and its stamp's ink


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


def cbe_web(seed: int = 1, heading: bool = True) -> bytes:
    """The CBE web receipt (mbreciept.cbe.com.et): a white page with a table, the round blue-violet bank stamp
    over its middle, and CBE's purple in the heading band (or, scrolled down, only the Download PDF button)."""
    w, h = 576, 1280
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    if heading:
        d.rectangle((40, 190, w - 40, 260), fill=WEB_PURPLE)
    for i in range(16):                                                          # the table
        y = 300 + i * 52
        d.line((40, y, w - 40, y), fill=(60, 60, 60), width=1)
    _lines(d, w, 318, 16, seed)
    cx, cy, r = w // 2 - 10, 760, 118                                             # the stamp: two rings, letters, the emblem
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=STAMP, width=5)
    d.ellipse((cx - r + 46, cy - r + 46, cx + r - 46, cy + r - 46), outline=STAMP, width=4)
    font = ImageFont.load_default(size=26)
    for k, ch in enumerate("Commercial Bank of Ethiopia"):
        a = math.radians(200 + k * 11)
        d.text((cx + math.cos(a) * (r - 24) - 7, cy + math.sin(a) * (r - 24) - 12), ch, fill=STAMP, font=font)
    for k in range(9):
        d.arc((cx - 50 + k * 4, cy - 46 + k * 3, cx + 46 - k * 4, cy + 46 - k * 3), 200, 520, fill=STAMP, width=2)
    if not heading:
        d.rounded_rectangle((190, 1100, 385, 1160), 12, fill=WEB_PURPLE)        # Download PDF
    return _jpeg(img)


def dashen(seed: int = 1) -> bytes:
    """Dashen's "Money Successfully Sent!": dark navy, a green circle with a white tick at the top, white
    details, a blue Back To Home button."""
    w, h = 596, 1280
    img = Image.new("RGB", (w, h), (4, 14, 40))
    d = ImageDraw.Draw(img)
    for y in range(300, 700):                                                   # the lighter navy glow
        d.line((0, y, w, y), fill=(0, 22 + (y - 300) // 40, 60 + (y - 300) // 20))
    _tick(d, w // 2, 140, 52, (52, 199, 89))
    d.rectangle((150, 230, 446, 260), fill="white")                             # Money Successfully Sent!
    d.rectangle((210, 370, 390, 410), fill="white")                             # the amount
    rnd = random.Random(seed)
    for i in range(12):
        y = 470 + i * 42
        d.rectangle((40, y, 40 + rnd.randint(90, 150), y + 12), fill=(220, 220, 230))
        d.rectangle((w - 40 - rnd.randint(120, 220), y, w - 40, y + 12), fill="white")
    d.rounded_rectangle((30, 1100, w - 30, 1170), 30, fill=(28, 84, 210))      # Back To Home
    return _jpeg(img)


def awash(seed: int = 1) -> bytes:
    """Awash's receipt: an indigo app bar, a white card with an indigo "Transaction Successful" band, the
    details and the bank's round stamp, then the indigo footer."""
    w, h = 591, 1280
    img = Image.new("RGB", (w, h), (241, 241, 241))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w, 120), fill=INDIGO)                                     # the app bar
    d.rounded_rectangle((60, 120, w - 20, 175), 20, fill=(244, 140, 40))        # the orange swoosh
    d.rounded_rectangle((30, 190, w - 30, 1100), 18, fill="white")              # the card
    d.rounded_rectangle((40, 418, w - 40, 462), 18, fill=INDIGO)                # Transaction Successful
    d.rectangle((210, 432, 380, 446), fill="white")
    _lines(d, w, 490, 11, seed)
    cx, cy, r = w // 2 - 20, 800, 92                                            # the stamp
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(80, 110, 200), width=4)
    d.ellipse((cx - 55, cy - 55, cx + 55, cy + 55), outline=(80, 110, 200), width=3)
    d.rectangle((0, 1010, w, h), fill=INDIGO)                                   # the footer
    d.rectangle((150, 1120, 440, 1135), fill="white")
    return _jpeg(img)


def _say(d: ImageDraw.ImageDraw, x: int, y: int, lines: int, colour, centre: int = 0) -> None:
    font = ImageFont.load_default(size=30)
    text = "Completed ETB830.61 transfer From Abebe Kebede to Green House on 21/12/2026 FT26355H0BYK"
    for k in range(lines):
        line = text[k * 34:(k + 1) * 34] or "Service Charge"
        at = centre - int(d.textlength(line, font=font)) // 2 if centre else x
        d.text((at, y + k * 40), line, fill=colour, font=font)


def ussd_android() -> bytes:
    """The USSD answer on Android: a grey panel of text on the darkened screen, then the keyboard."""
    w, h = 591, 1280
    img = Image.new("RGB", (w, h), (8, 8, 8))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((15, 330, w - 15, 715), 40, fill=(40, 40, 40))
    _say(d, 50, 370, 5, (235, 235, 235))
    d.line((60, 600, w - 60, 600), fill=(230, 230, 230), width=3)                  # the reply box
    d.text((130, 640), "Cancel", fill="white", font=ImageFont.load_default(size=30))
    d.text((380, 640), "Send", fill="white", font=ImageFont.load_default(size=30))
    for r in range(5):                                                              # the keyboard
        for c in range(10):
            d.rounded_rectangle((12 + c * 57, 820 + r * 80, 60 + c * 57, 880 + r * 80), 10, fill=(60, 60, 60))
    return _jpeg(img)


def ussd_iphone() -> bytes:
    """The USSD answer on an iPhone: flat grey, the text in the middle, Dismiss (white) | Reply (black)."""
    w, h = 591, 1280
    img = Image.new("RGB", (w, h), (92, 92, 92))
    d = ImageDraw.Draw(img)
    _say(d, 0, 530, 4, (240, 240, 240), centre=w // 2)
    d.rounded_rectangle((22, 1132, 288, 1222), 8, fill="white")
    d.rounded_rectangle((302, 1132, 568, 1222), 8, fill="black")
    return _jpeg(img)


def photo(seed: int = 1) -> bytes:
    """A camera picture: noise and colour everywhere, no flat screen."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (60, 100))
    img.putdata([(rnd.randint(60, 200), rnd.randint(40, 180), rnd.randint(20, 160)) for _ in range(60 * 100)])
    return _jpeg(img.resize((360, 600), Image.BICUBIC).filter(ImageFilter.GaussianBlur(3)))


def data_url(raw: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()
