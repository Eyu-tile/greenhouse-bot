"""Is an uploaded picture a telebirr / CBE payment screenshot? A light check, no OCR.

Both apps, and the USSD menus, end a payment on a screen with a fixed look, and that look is what we test:
  telebirr  white screen, a lime-green circle with a tick at the top centre ("Successful" under it)
  CBE       a purple band across the top, a purple circle with a tick at the top centre, in a white ring;
            or the bank's web receipt (mbreciept.cbe.com.et, often sent as a PDF or a screenshot of one): a white
            page with a table, the round violet bank stamp printed over its middle, and CBE's purple in the
            heading band or the "Download PDF" button
  Dashen    a dark navy screen, a bright green circle with a white tick at the top centre ("Money Successfully
            Sent!"), the details in white
  Awash     a white receipt card between deep indigo bars: the app bar above, a band across the card
            ("Transaction Successful") and the indigo footer below, with the bank's round stamp over the details
  USSD      the bank's answer to *889# / *127# in the phone's own pop-up (Android: a grey panel of text on a
            darkened screen; iPhone: grey screen, text in the middle, white and black buttons at the bottom)
It stops selfies, food photos, memes and chat screenshots. It does not prove the money arrived (an edited
screenshot passes, and a USSD pop-up is told apart by its shape, not its words, so a dark-mode dialog with
several lines of text can pass for one): the cashier still checks every receipt before accepting.

Fast on purpose (about 1-2 ms of one core): the JPEG is decoded straight at 1/4 or 1/8 of its size, once;
colour rules run as lookup tables over the whole image inside Pillow (C), and are counted with histograms;
patches of the brand colour are found a row's run at a time, not a pixel at a time. `look` also returns a
tiny grey thumbnail (the fingerprint); `Album` keeps the kept receipts' fingerprints in memory and checks a
new one against 2000 of them in about 2 ms, so the same screenshot sent again for another order (even
shrunk or saved again) can be pointed out to the cashier.
"""
from __future__ import annotations

import io
import re
import threading
from typing import NamedTuple

from PIL import Image, ImageChops

W = 120                      # width the picture is checked at
FP = (48, 96)                # fingerprint: a 48x96 grey thumbnail in 16 shades
FP_CHANGED, FP_SAME = 5, 4   # same screenshot: at most 4 of its cells changed by more than 5 shades
ALBUM = 2000                 # fingerprints kept in memory for the duplicate check
COARSE = 4                   # the duplicate pre-check looks at 4x4 blocks of the fingerprint (12x24)
# Untrusted pictures: a tiny PNG or WebP can unpack to gigabytes (a "decompression bomb"), so the size is read
# from the header and checked before a single pixel is decoded. A phone screenshot is at most ~5 million pixels.
FORMATS = ("JPEG", "PNG", "WEBP")
MAX_PIXELS = 12_000_000
MAX_TALL = 6                 # height at most 6x the width (a long scrolled screenshot still fits)
_AT_ONCE = threading.BoundedSemaphore(2)   # pictures decoded at the same time: memory stays bounded
TOP = 0.40                   # the tick circle sits in the top 40% of the screen


class Look(NamedTuple):
    kind: str | None         # "telebirr", "cbe", "dashen", "awash", "ussd", or None: not a payment screen
    fp: str                  # the fingerprint ("" when the picture can't be read)


# ---- lookup tables: 0 / 255 per value, applied to a whole band at once ----
def _lut(test) -> list[int]:
    return [255 if test(v) else 0 for v in range(256)]


_TB = (_lut(lambda v: 100 <= v <= 190), _lut(lambda v: 165 <= v <= 230), _lut(lambda v: v <= 120),
       _lut(lambda v: v >= 35), _lut(lambda v: v >= 85))           # r, g, b, g-r, g-b  ~ (141, 199, 63)
_CB = (_lut(lambda v: 80 <= v <= 175), _lut(lambda v: v <= 90), _lut(lambda v: 120 <= v <= 215),
       _lut(lambda v: v >= 70), _lut(lambda v: v >= 40))           # r, g, b, b-g, r-g  ~ (123, 30, 161)
# Dashen: a bright green tick circle on dark navy
_DG = (_lut(lambda v: v >= 140), _lut(lambda v: v >= 50), _lut(lambda v: v >= 40))   # g, g-r, g-b
_NAVY = (_lut(lambda v: v <= 75), _lut(lambda v: v >= 8))                            # r and g dark, b-r
# Awash: deep indigo, e.g. (60, 55, 140)
_INDIGO = (_lut(lambda v: 20 <= v <= 115), _lut(lambda v: 20 <= v <= 115), _lut(lambda v: 95 <= v <= 215),
           _lut(lambda v: v >= 40), _lut(lambda v: v >= 40))                         # r, g, b, b-r, b-g
# the web receipt's round stamp: a blue-violet ink, bluer than CBE's purple, e.g. (96, 64, 128)
_STAMP = (_lut(lambda v: v >= 12), _lut(lambda v: v >= 30), _lut(lambda v: v >= 5), _lut(lambda v: v >= 85))  # b-r, b-g, r-g, b
# its heading band and "Download PDF" button: a red purple, e.g. (128, 32, 112)
_WEB = (_lut(lambda v: 85 <= v <= 160), _lut(lambda v: v <= 75), _lut(lambda v: 75 <= v <= 160), _lut(lambda v: v >= 45))
STAMP_W = 240                # the stamp is checked at this width: a small one is thin lines at 120
_WHITE = _lut(lambda v: v >= 232)
_DARK = bytes(1 if v < 22 else 0 for v in range(256))
_Q6 = bytes(v // 6 for v in range(256))


def _and(*imgs: Image.Image) -> Image.Image:
    out = imgs[0]
    for img in imgs[1:]:
        out = ImageChops.darker(out, img)
    return out


def _decode(data: bytes) -> Image.Image | None:
    try:
        img = Image.open(io.BytesIO(data), formats=FORMATS)   # the header only: nothing decoded yet
        w, h = img.size
        if w < 200 or h < 300 or w * h > MAX_PIXELS or h > MAX_TALL * w:
            return None   # too small to be a phone screenshot, or too big / too tall to be one
        img.draft("RGB", (W, W))   # a JPEG decodes at 1/2, 1/4 or 1/8 of its size: most of the saving
        return img.convert("RGB")
    except Exception:   # noqa: BLE001 - not a picture we can read
        return None


def _fingerprint(grey: Image.Image) -> str:
    """A 48x96 grey thumbnail (16 shades) without the phone's status bar and bottom edge, one hex digit a cell."""
    w, h = grey.size
    small = grey.crop((0, int(h * 0.05), w, int(h * 0.95))).resize(FP, Image.BOX).point(lambda v: v >> 4)
    return small.tobytes().hex()[1::2]


_RUN = re.compile(rb"\xff+")


def _tick_circle(mask: Image.Image, w: int, h: int) -> tuple[float, float] | None:
    """Centre (fractions of width and height) of a filled circle in the mask, near the top centre.
    The patches of colour are found a run at a time (a row's stretch of coloured pixels, found in C), joined
    to the runs they touch in the row above: a few hundred steps, not one per pixel."""
    rows = int(h * TOP)
    bits = mask.crop((0, 0, w, rows)).tobytes()
    if bits.count(255) < 20:
        return None
    parent: list[int] = []
    box: list[list[int]] = []      # per patch: x1, x2, y1, y2, pixels, where it starts
    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    above: list[tuple[int, int, int]] = []
    for y in range(rows):
        here, start = [], y * w
        for run in _RUN.finditer(bits, start, start + w):
            x1, x2 = run.start() - start, run.end() - 1 - start
            patch = None
            for a1, a2, a_patch in above:
                if a1 <= x2 and a2 >= x1:             # touches it: the same patch
                    r = root(a_patch)
                    if patch is None:
                        patch = r
                    elif r != patch:                  # two patches meet: one now
                        p, q = box[patch], box[r]
                        box[patch] = [min(p[0], q[0]), max(p[1], q[1]), min(p[2], q[2]), max(p[3], q[3]),
                                      p[4] + q[4], min(p[5], q[5])]
                        parent[r] = patch
            if patch is None:
                patch = len(parent)
                parent.append(patch)
                box.append([x1, x2, y, y, 0, start + x1])
            b = box[patch]
            b[0], b[1], b[3], b[4] = min(b[0], x1), max(b[1], x2), y, b[4] + x2 - x1 + 1
            here.append((x1, x2, patch))
        above = here
    patches = sorted((box[i] for i in range(len(parent)) if parent[i] == i), key=lambda b: b[5])
    for x1, x2, y1, y2, n, _ in patches:
        bw, bh = x2 - x1 + 1, y2 - y1 + 1
        cx = (x1 + x2) / 2 / w
        # a circle a tenth to a third of the screen wide, round, in the middle, mostly filled (white tick)
        if (0.08 * w <= bw <= 0.36 * w and 0.75 <= bw / bh <= 1.33 and 0.38 <= cx <= 0.62
                and 0.45 <= n / (bw * bh) <= 0.9):
            return cx, (y1 + y2) / 2 / h
    return None


def _count(mask: Image.Image) -> int:
    return mask.histogram()[255]


# ---- USSD answers (*889# CBE, *127# telebirr): the phone shows the bank's text in a plain pop-up ----
def _text_rows(rows: list[bytes], w: int, bg: int, wide: bool) -> int:
    """Rows crossed by light text on a darker background (`wide`: lines of a paragraph)."""
    lit = bytes(1 if v >= bg + 50 else 0 for v in range(256))
    n = 0
    for row in rows:
        r = row.translate(lit)
        if r.count(1) >= w * 0.05 and (not wide or (r.find(1) <= w * 0.3 and r.rfind(1) >= w * 0.6)):
            n += 1
    return n


def _ussd(grey: Image.Image) -> bool:
    w, h = grey.size
    data = grey.tobytes()
    rows = [data[y * w:(y + 1) * w] for y in range(h)]
    # Android: the screen behind the pop-up is dimmed, so the band just under the status bar is dark
    band = range(int(h * 0.08), int(h * 0.10))
    if sum(1 for y in band if rows[y].translate(_DARK).count(1) * 2 > w) >= 0.7 * len(band):
        # the panel: the tallest run of rows whose commonest shade is one flat grey (text, and up to three
        # odd rows such as the reply box's line, are fine). A keyboard below has keys and gaps in turn,
        # so it never makes one run with the panel.
        shade = []
        for row in rows:
            q = row.translate(_Q6)
            shade.append(max(set(q), key=q.count) * 6 + 3)
        best, start, gap = (0, 0), None, 0
        for y in range(h + 1):
            if y < h and start is not None and abs(shade[y] - shade[start]) <= 6:
                gap = 0
                continue
            if start is not None and y < h and gap < 3:
                gap += 1
                continue
            if start is not None and y - gap - start > best[1] - best[0]:
                best = (start, y - gap)
            start, gap = (y if y < h and 22 <= shade[y] <= 90 else None), 0
        top, bottom = best
        if 0.15 * h <= bottom - top <= 0.5 * h and top >= 0.1 * h:
            above = range(int(h * 0.08), top)
            dark = sum(1 for y in above if rows[y].translate(_DARK).count(1) * 2 > w)
            if dark >= 0.7 * len(above) and _text_rows(rows[top:bottom], w, shade[top], wide=True) >= 8:
                return True
        return False
    # iPhone: flat grey everywhere, the white | black buttons at the bottom, text in the middle
    hist = grey.histogram()
    total, acc, bg = w * h, 0, 0
    for v, c in enumerate(hist):
        acc += c
        if acc * 2 >= total:
            bg = v
            break
    if not 60 <= bg <= 140 or sum(hist[max(0, bg - 12):bg + 13]) < 0.6 * total:
        return False
    x1, x2, x3, x4 = int(w * 0.07), int(w * 0.45), int(w * 0.57), int(w * 0.93)
    white = bytes(1 if v >= 215 else 0 for v in range(256))
    black = bytes(1 if v <= 40 else 0 for v in range(256))
    buttons = sum(1 for y in range(int(h * 0.8), int(h * 0.985))
                  if rows[y][x1:x2].translate(white).count(1) >= 0.8 * (x2 - x1)
                  and rows[y][x3:x4].translate(black).count(1) >= 0.8 * (x4 - x3))
    return buttons >= 3 and _text_rows(rows[int(h * 0.25):int(h * 0.8)], w, bg, wide=False) >= 6


def _dashen(r: Image.Image, g: Image.Image, b: Image.Image, w: int, h: int) -> bool:
    """Most of the screen dark navy, a green tick circle in the top third."""
    navy = _and(r.point(_NAVY[0]), g.point(_NAVY[0]), ImageChops.subtract(b, r).point(_NAVY[1]))
    if _count(navy) < 0.45 * w * h:
        return False
    green = _and(g.point(_DG[0]), ImageChops.subtract(g, r).point(_DG[1]), ImageChops.subtract(g, b).point(_DG[2]))
    c = _tick_circle(green, w, h)
    return bool(c and c[1] <= 0.3)


def _awash(r: Image.Image, g: Image.Image, b: Image.Image, w: int, h: int, white: int) -> bool:
    """A white card (a third to three quarters of the screen) with a full-width indigo band across it in the
    upper half, white just above and below the band, and indigo filling the bottom of the screen."""
    if not 0.3 * w * h <= white <= 0.8 * w * h:
        return False
    ind = _and(r.point(_INDIGO[0]), g.point(_INDIGO[1]), b.point(_INDIGO[2]),
               ImageChops.subtract(b, r).point(_INDIGO[3]), ImageChops.subtract(b, g).point(_INDIGO[4]))
    if not 0.12 * w * h <= _count(ind) <= 0.5 * w * h:
        return False
    bits = ind.tobytes()
    wbits = _and(r.point(_WHITE), g.point(_WHITE), b.point(_WHITE)).tobytes()
    wide = [bits.count(255, y * w, (y + 1) * w) >= 0.75 * w for y in range(h)]
    whitish = [wbits.count(255, y * w, (y + 1) * w) >= 0.5 * w for y in range(h)]
    runs, start, last = [], None, -9            # blocks of indigo rows (the band's words leave short gaps)
    gap = max(4, round(h * 0.025))
    for y in range(h):
        if wide[y]:
            if y - last > gap:
                if start is not None:
                    runs.append((start, last))
                start = y
            last = y
    if start is not None:
        runs.append((start, last))
    band = any(0.1 * h <= y1 <= 0.55 * h and y2 - y1 + 1 <= 0.06 * h          # a band, not the app bar
               and any(whitish[max(0, y1 - 6):y1]) and any(whitish[y2 + 1:y2 + 7]) for y1, y2 in runs)
    bottom = sum(wide[int(h * 0.75):]) >= 0.04 * h
    return band and bottom


def _stamp(img: Image.Image) -> bool:
    """The CBE web receipt's round stamp: a ring of violet ink a tenth to a half of the screen wide, round,
    mostly empty (ring and letters), in the middle across. The ink is found by rows: runs of rows with ink
    (small gaps allowed) are the candidates, and each one's width is read from its columns."""
    w, h = img.size
    img = img.resize((STAMP_W, max(1, round(STAMP_W * h / w))), Image.BILINEAR)
    w, h = img.size
    r, g, b = img.split()
    ink = _and(ImageChops.subtract(b, r).point(_STAMP[0]), ImageChops.subtract(b, g).point(_STAMP[1]),
               ImageChops.subtract(r, g).point(_STAMP[2]), b.point(_STAMP[3]))
    x1, x2 = int(w * 0.15), int(w * 0.85)
    bits = ink.crop((x1, 0, x2, h)).tobytes()
    cw = x2 - x1
    rows = [bits.count(255, y * cw, (y + 1) * cw) for y in range(h)]
    runs, start, last, gap = [], None, -1, int(w * 0.04)
    for y, n in enumerate(rows):
        if n >= 2:
            if start is None or y - last > gap:
                if start is not None:
                    runs.append((start, last))
                start = y
            last = y
    if start is not None:
        runs.append((start, last))
    for y1, y2 in runs:
        n = sum(rows[y1:y2 + 1])
        if n < 0.002 * w * w:
            continue
        cols = ink.crop((x1, y1, x2, y2 + 1)).transpose(Image.Transpose.ROTATE_90).tobytes()
        rh = y2 - y1 + 1
        per = [cols.count(255, i * rh, (i + 1) * rh) for i in range(cw)][::-1]   # left to right
        acc, lo, hi = 0, None, None
        for x, c in enumerate(per):
            acc += c
            if lo is None and acc >= 0.03 * n:
                lo = x
            if acc >= 0.97 * n:
                hi = x
                break
        if lo is None or hi is None:
            continue
        bw = hi - lo + 1
        cx, cy = (x1 + (lo + hi) / 2) / w, (y1 + y2) / 2 / h
        if (0.1 * w <= bw <= 0.5 * w and 0.65 <= bw / rh <= 1.4 and 0.1 <= n / (bw * rh) <= 0.45
                and 0.35 <= cx <= 0.65 and 0.12 <= cy <= 0.92):
            return True
    return False


def look(data: bytes) -> Look:
    """What the picture is, and its fingerprint: one decode for both."""
    with _AT_ONCE:
        return _look(data)


def _look(data: bytes) -> Look:
    img = _decode(data)
    if img is None:
        return Look(None, "")
    grey = img.convert("L")
    fp = _fingerprint(grey)
    w, h = img.size
    if h < w * 1.2:              # a phone screen is tall; a landscape photo is not
        return Look(None, fp)
    full = img
    img = img.resize((W, max(1, round(W * h / w))), Image.BILINEAR)
    grey = img.convert("L")
    w, h = img.size
    r, g, b = img.split()
    green = _and(r.point(_TB[0]), g.point(_TB[1]), b.point(_TB[2]),
                 ImageChops.subtract(g, r).point(_TB[3]), ImageChops.subtract(g, b).point(_TB[4]))
    if _tick_circle(green, w, h):
        white = _and(r.point(_WHITE), g.point(_WHITE), b.point(_WHITE))
        if _count(white) >= 0.45 * w * h:
            return Look("telebirr", fp)
    purple = _and(r.point(_CB[0]), g.point(_CB[1]), b.point(_CB[2]),
                  ImageChops.subtract(b, g).point(_CB[3]), ImageChops.subtract(r, g).point(_CB[4]))
    c = _tick_circle(purple, w, h)
    if c and c[1] <= 0.32:
        y1, y2 = int(h * 0.04), int(h * 0.10)
        if _count(purple.crop((0, y1, w, y2))) >= 0.5 * w * (y2 - y1):
            return Look("cbe", fp)
    if _dashen(r, g, b, w, h):
        return Look("dashen", fp)
    white = _count(_and(r.point(_WHITE), g.point(_WHITE), b.point(_WHITE)))
    if _awash(r, g, b, w, h, white):
        return Look("awash", fp)
    if (white >= 0.45 * w * h
            and _count(_and(r.point(_WEB[0]), g.point(_WEB[1]), b.point(_WEB[2]),
                            ImageChops.subtract(r, g).point(_WEB[3]))) >= 0.005 * w * h
            and _stamp(full)):
        return Look("cbe", fp)
    return Look("ussd" if _ussd(grey) else None, fp)


def kind(data: bytes) -> str | None:
    """'telebirr', 'cbe', 'dashen', 'awash', 'ussd', or None when the picture doesn't look like a payment screen."""
    return look(data).kind


def fingerprint(data: bytes) -> str:
    return look(data).fp


_HEX = bytes.maketrans(b"0123456789abcdef", bytes(range(16)))


def _thumb(fp: str) -> Image.Image | None:
    if len(fp) != FP[0] * FP[1] or fp.strip("0123456789abcdef"):   # empty, or made by an older version
        return None
    return Image.frombytes("L", FP, fp.encode().translate(_HEX))


def _same(x: Image.Image, y: Image.Image) -> bool:
    """Saving again blurs everything a little; another receipt (same app, same layout) changes a few places
    a lot: its amount, time and ID. So count the cells that changed a lot (measured on real receipts, shrunk
    and re-saved: a copy changes at most 2, two different receipts at least 8)."""
    return sum(ImageChops.difference(x, y).histogram()[FP_CHANGED + 1:]) <= FP_SAME


def same_picture(a: str, b: str) -> bool:
    """True when two fingerprints are the same screenshot, even shrunk or saved again at another quality."""
    x, y = _thumb(a), _thumb(b)
    return x is not None and y is not None and _same(x, y)


_OFF = _lut(lambda v: v > 1)


class Album:
    """The fingerprints of the kept receipts, newest first, kept in memory so a new receipt is compared
    without asking the database. First all of them at once on 12x24 blocks (one pass in C: a copy differs
    in no block, another receipt in several), then in full only the few that pass."""

    def __init__(self, rows: list[tuple[int, str]]) -> None:
        self._seen: list[tuple[int, Image.Image, bytes]] = []   # order, fingerprint, its 12x24 blocks
        for order_id, fp in rows[:ALBUM]:
            self._put(len(self._seen), order_id, fp)
        self._all: bytes | None = None

    def _put(self, at: int, order_id: int, fp: str) -> None:
        thumb = _thumb(fp)
        if thumb is not None:
            self._seen.insert(at, (order_id, thumb, thumb.reduce(COARSE).tobytes()))

    def find(self, fp: str, other_than: int) -> int | None:
        """The order that already sent this screenshot, if one did."""
        thumb = _thumb(fp)
        if thumb is None or not self._seen:
            return None
        small = thumb.reduce(COARSE)
        size, n = len(small.tobytes()), len(self._seen)
        if self._all is None:
            self._all = b"".join(blocks for _, _, blocks in self._seen)
        tall = (small.width, small.height * n)
        off = ImageChops.difference(Image.frombytes("L", tall, self._all),
                                    Image.frombytes("L", tall, small.tobytes() * n)).point(_OFF).tobytes()
        for i, (order_id, seen, _) in enumerate(self._seen):
            if off.count(255, i * size, (i + 1) * size) <= 3 and order_id != other_than and _same(thumb, seen):
                return order_id
        return None

    def drop(self, order_id: int) -> None:
        self._seen = [e for e in self._seen if e[0] != order_id]
        self._all = None

    def add(self, order_id: int, fp: str) -> None:
        self._seen = [e for e in self._seen if e[0] != order_id][:ALBUM - 1]
        self._put(0, order_id, fp)
        self._all = None
