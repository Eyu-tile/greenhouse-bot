"""Is an uploaded picture a telebirr or CBE payment screenshot? A light check, no OCR.

Both apps end a payment on a screen with a fixed look, and that look is what we test:
  telebirr  white screen, a lime-green circle with a tick at the top centre ("Successful" under it)
  CBE       a purple band across the top, a purple circle with a tick at the top centre, in a white ring
  USSD      the bank's answer to *889# / *127# in the phone's own pop-up (Android: a grey panel of text on a
            darkened screen; iPhone: grey screen, text in the middle, white and black buttons at the bottom)
The picture is shrunk to 120 px wide and scanned once: a few milliseconds, no model, no extra library.
It stops selfies, food photos, memes and chat screenshots (a USSD pop-up is told apart by its shape,
not its words, so a dark-mode dialog with several lines of text can pass for one). It does not prove the money arrived
(an edited screenshot passes): the cashier still checks every receipt before accepting.

`fingerprint` gives a small grey thumbnail of the picture, so the same screenshot sent again for
another order can be pointed out to the cashier.
"""
from __future__ import annotations

import io
from collections import deque

from PIL import Image

W = 120                      # width the picture is scanned at
TOP = 0.40                   # the tick circle sits in the top 40% of the screen


def _telebirr(r: int, g: int, b: int) -> bool:   # lime green, about (141, 199, 63)
    return 100 <= r <= 190 and 165 <= g <= 230 and b <= 120 and g - r >= 35 and g - b >= 85


def _cbe(r: int, g: int, b: int) -> bool:        # purple, about (123, 30, 161)
    return 80 <= r <= 175 and g <= 90 and 120 <= b <= 215 and b - g >= 70 and r - g >= 40


def _white(r: int, g: int, b: int) -> bool:
    return r >= 232 and g >= 232 and b >= 232


def _shrink(data: bytes) -> Image.Image | None:
    try:
        img = Image.open(io.BytesIO(data))
        img.draft("RGB", (W * 2, W * 6))          # a JPEG decodes at a fraction of its size: cheap
        img = img.convert("RGB")
    except Exception:   # noqa: BLE001 - not a picture we can read
        return None
    w, h = img.size
    if w < 200 or h < 300:
        return None
    return img.resize((W, max(1, round(W * h / w))), Image.BILINEAR)


def _tick_circle(px, w: int, h: int, colour) -> tuple[float, float] | None:
    """Centre (as fractions of the width and height) of a filled circle of `colour` near the top centre."""
    rows = int(h * TOP)
    seen = bytearray(w * rows)
    for y0 in range(rows):
        for x0 in range(w):
            i = y0 * w + x0
            if seen[i] or not colour(*px[x0, y0]):
                continue
            # one patch of the colour: flood it, keeping its box and size
            seen[i] = 1
            todo = deque([(x0, y0)])
            n, x1, x2, y1, y2 = 0, x0, x0, y0, y0
            while todo:
                x, y = todo.popleft()
                n += 1
                x1, x2, y1, y2 = min(x1, x), max(x2, x), min(y1, y), max(y2, y)
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if 0 <= nx < w and 0 <= ny < rows:
                        j = ny * w + nx
                        if not seen[j] and colour(*px[nx, ny]):
                            seen[j] = 1
                            todo.append((nx, ny))
            bw, bh = x2 - x1 + 1, y2 - y1 + 1
            cx = (x1 + x2) / 2 / w
            # a circle a tenth to a third of the screen wide, round, in the middle, mostly filled (the tick is white)
            if (0.08 * w <= bw <= 0.36 * w and 0.75 <= bw / bh <= 1.33 and 0.38 <= cx <= 0.62
                    and 0.45 <= n / (bw * bh) <= 0.9):
                return cx, (y1 + y2) / 2 / h
    return None


def _share(px, w: int, y1: int, y2: int, colour) -> float:
    total = hit = 0
    for y in range(max(0, y1), min(y2, 10 ** 6)):
        for x in range(w):
            total += 1
            hit += colour(*px[x, y])
    return hit / total if total else 0.0


# ---- USSD answers (*889# CBE, *127# telebirr): the phone shows the bank's text in a plain pop-up ----
# Android: the screen behind goes dark, and a grey panel nearly as wide as the screen holds several lines of
#          light text, the reply box and "Cancel | Send" (a keyboard may follow: ignored).
# iPhone:  the whole screen turns flat grey, the text sits in the middle, and two buttons sit at the bottom:
#          a white one on the left ("Dismiss") and a black one on the right ("Reply").

def _lum(p) -> int:
    r, g, b = p
    return (299 * r + 587 * g + 114 * b) // 1000


def _grey(p) -> bool:
    return max(p) - min(p) <= 28


def _text_rows(L, w: int, y1: int, y2: int, bg: int, wide: bool) -> int:
    """Rows between y1 and y2 crossed by light text on a darker background (`wide`: lines of a paragraph)."""
    n = 0
    for y in range(y1, y2):
        lit = [x for x in range(w) if L[y][x] >= bg + 50]
        if len(lit) >= w * 0.05 and (not wide or (lit[0] <= w * 0.3 and lit[-1] >= w * 0.6)):
            n += 1
    return n


def _ussd(px, w: int, h: int) -> bool:
    L = [[_lum(px[x, y]) for x in range(w)] for y in range(h)]
    med = [sorted(row)[w // 2] for row in L]
    # Android: the tallest run of rows whose commonest shade is the same flat grey (the panel; text, and
    # up to three odd rows such as the reply box's line, are fine), with the dimmed screen dark above it. A keyboard below has keys
    # and gaps in turn, so it never makes one run with the panel.
    shade = []
    for row in L:
        bins: dict[int, int] = {}
        for v in row:
            bins[v // 6] = bins.get(v // 6, 0) + 1
        shade.append(max(bins, key=bins.get) * 6 + 3)
    best, start, gap = (0, 0), None, 0
    for y in range(h + 1):
        same = y < h and start is not None and abs(shade[y] - shade[start]) <= 6
        if same:
            gap = 0
            continue
        if start is not None and y < h and gap < 3:
            gap += 1
            continue
        if start is not None:
            end = y - gap
            if end - start > best[1] - best[0]:
                best = (start, end)
        start, gap = (y if y < h and 22 <= shade[y] <= 90 else None), 0
    top, bottom = best
    if 0.15 * h <= bottom - top <= 0.5 * h and top >= 0.1 * h:
        above = range(int(h * 0.08), top)
        dark = sum(1 for y in above if med[y] < 22)
        bg = shade[top]
        if dark >= 0.7 * len(above) and _text_rows(L, w, top, bottom, bg, wide=True) >= 8:
            return True
    # iPhone: flat grey everywhere, the white | black buttons at the bottom, text in the middle
    flat = sorted(v for row in L for v in row)
    bg = flat[len(flat) // 2]
    if not 60 <= bg <= 140 or sum(1 for v in flat if abs(v - bg) <= 12) < 0.6 * len(flat):
        return False
    left, right = range(int(w * 0.07), int(w * 0.45)), range(int(w * 0.57), int(w * 0.93))
    buttons = sum(1 for y in range(int(h * 0.8), int(h * 0.985))
                  if sum(L[y][x] >= 215 for x in left) >= 0.8 * len(left)
                  and sum(L[y][x] <= 40 for x in right) >= 0.8 * len(right))
    return buttons >= 3 and _text_rows(L, w, int(h * 0.25), int(h * 0.8), bg, wide=False) >= 6


def kind(data: bytes) -> str | None:
    """'telebirr', 'cbe', 'ussd', or None when the picture doesn't look like a payment screen."""
    img = _shrink(data)
    if img is None:
        return None
    w, h = img.size
    if h < w * 1.2:              # a phone screen is tall; a landscape photo is not
        return None
    px = img.load()
    if _tick_circle(px, w, h, _telebirr) and _share(px, w, 0, h, _white) >= 0.45:
        return "telebirr"
    c = _tick_circle(px, w, h, _cbe)
    if c and c[1] <= 0.32 and _share(px, w, int(h * 0.04), int(h * 0.10), _cbe) >= 0.5:
        return "cbe"
    if _ussd(px, w, h):
        return "ussd"
    return None


def fingerprint(data: bytes) -> str:
    """A 16x32 grey thumbnail (16 shades) of the picture without the phone's status bar, as hex."""
    try:
        img = Image.open(io.BytesIO(data))
        img.draft("L", (128, 256))
        img = img.convert("L")
    except Exception:   # noqa: BLE001
        return ""
    w, h = img.size
    img = img.crop((0, int(h * 0.05), w, int(h * 0.95))).resize((16, 32), Image.BOX)
    return "".join("%x" % (v >> 4) for v in img.tobytes())


def same_picture(a: str, b: str) -> bool:
    """True when two fingerprints are (nearly) the same screenshot."""
    if not a or len(a) != len(b):
        return False
    diff = sum(abs(int(x, 16) - int(y, 16)) for x, y in zip(a, b))
    return diff <= len(a) // 16   # on average less than one shade in 16 apart
