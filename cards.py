"""Designed dish cards: the cut-out dish floating on the GREEN HOUSE template, the name in giant type and
the live price from the website menu.

Cards are drawn with Pillow when a dish is first opened and cached on disk. The cache key includes
the name, prices and photo, so a price change on the website makes a fresh card automatically.
A dish without a cut-out (e.g. newly added on the website) returns "" and the bot shows its photo.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from menu import Item, Menu

log = logging.getLogger(__name__)

VERSION = "1"
INK = (15, 42, 31)
GREEN = (30, 122, 76)
MUTED = (65, 89, 76)
SOFT = (138, 160, 146)
DISH_BOX = (500, 120, 1020, 560)  # where the dish floats (left, top, right, bottom)


def photo_key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


class CardMaker:
    def __init__(self, assets: Path, cache: Path) -> None:
        self.assets = assets
        self.cache = cache
        self.template_path = assets / "card_template.png"
        self.cutouts = assets / "cutouts"
        self.fonts = assets / "fonts"
        self._template: Image.Image | None = None

    @property
    def available(self) -> bool:
        return self.template_path.exists() and (self.fonts / "Orbitron.ttf").exists()

    # ---- fonts --------------------------------------------------------------------
    def _font(self, name: str, size: int, weight: int, opsz: int | None = None) -> ImageFont.FreeTypeFont:
        f = ImageFont.truetype(str(self.fonts / name), size)
        try:
            f.set_variation_by_axes([opsz, weight] if opsz else [weight])
        except (OSError, ValueError):
            pass
        return f

    def display(self, size: int) -> ImageFont.FreeTypeFont:
        return self._font("Orbitron.ttf", size, 900)

    def text(self, size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
        return self._font("DMSans.ttf", size, weight, opsz=14)

    # ---- public -------------------------------------------------------------------
    def card_for(self, menu: Menu, item: Item) -> str:
        """Path to the card JPEG for this dish, drawing it if needed; "" if no card can be made."""
        if not self.available or not item.photo:
            return ""
        cut = self.cutouts / f"{photo_key(item.photo)}.webp"
        if not cut.exists():
            return ""
        prices = [(v.id, v.price) for v in item.variants] or [("", item.price)]
        sig = "|".join(map(str, (VERSION, item.name, item.category_id, prices, item.best_seller,
                                 item.chef_special, item.photo, menu.restaurant.currency)))
        out = self.cache / f"{item.id}-{hashlib.sha1(sig.encode()).hexdigest()[:12]}.jpg"
        if out.exists():
            return str(out)
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            self.draw(menu, item, cut).save(out, "JPEG", quality=90, optimize=True)
        except Exception:  # never let a drawing problem break ordering
            log.exception("could not draw card for %s", item.id)
            return ""
        return str(out)

    # ---- drawing ------------------------------------------------------------------
    def draw(self, menu: Menu, item: Item, cut_path: Path) -> Image.Image:
        if self._template is None:
            self._template = Image.open(self.template_path).convert("RGBA")
        img = self._template.copy()
        d = ImageDraw.Draw(img)
        cat = menu.category(item.category_id)

        # category label + position in category, top left
        pos = next((n for n, i in enumerate(cat.items, 1) if i.id == item.id), 1) if cat else 1
        total = len(cat.items) if cat else 1
        self._spaced(d, (78, 128), (cat.name if cat else "").upper(), self.text(14, 600), MUTED, 3)
        d.text((78, 150), f"{pos:02d}", font=self.display(54), fill=INK)
        w = d.textlength(f"{pos:02d}", font=self.display(54))
        d.text((78 + w + 8, 172), f"/ {total:02d}", font=self.display(24), fill=SOFT)

        # badges
        y = 230
        x = 78
        for label, on in (("BEST SELLER", item.best_seller), ("CHEF SPECIAL", item.chef_special)):
            if on:
                x = self._chip(img, (x, y), label) + 10

        # price block, left
        y = 280 if (item.best_seller or item.chef_special) else 250
        if item.variants:
            d.text((78, y), "From", font=self.text(16), fill=MUTED)
            d.text((76, y + 20), menu.money(min(v.price for v in item.variants)), font=self.display(46), fill=GREEN)
            yy = y + 84
            for v in item.variants:
                d.text((78, yy), f"{v.name}", font=self.text(16), fill=MUTED)
                d.text((170, yy - 2), menu.money(v.price), font=self.display(20), fill=INK)
                yy += 28
        else:
            d.text((78, y), "Price", font=self.text(16), fill=MUTED)
            d.text((76, y + 20), menu.money(item.price), font=self.display(46), fill=GREEN)
            d.text((78, y + 84), "Made fresh to order", font=self.text(16), fill=MUTED)
        d.line((78, y + 150, 330, y + 150), fill=(184, 198, 188), width=1)

        # giant name, bottom left (drawn before the dish so the dish overlaps it, as in the reference)
        lines, font = self._fit_name(d, item.name.upper())
        lh = font.size * 0.92
        for n, line in enumerate(lines):  # baselines, last line sits 40px above the card's bottom edge
            d.text((74, 722 - (len(lines) - 1 - n) * lh), line, font=font, fill=INK, anchor="ls")

        # the dish, with a soft shadow
        dish = Image.open(cut_path).convert("RGBA")
        bw, bh = DISH_BOX[2] - DISH_BOX[0], DISH_BOX[3] - DISH_BOX[1]
        scale = min(bw / dish.width, bh / dish.height)
        dish = dish.resize((max(1, int(dish.width * scale)), max(1, int(dish.height * scale))), Image.LANCZOS)
        dx = DISH_BOX[0] + (bw - dish.width) // 2
        dy = DISH_BOX[1] + (bh - dish.height) // 2
        shadow = self._shadow(dish)
        img.alpha_composite(shadow, (dx - 40, dy - 40))
        img.alpha_composite(dish, (dx, dy))

        # hotspot dots on the dish
        for fx, fy in ((0.22, 0.62), (0.8, 0.3)):
            cx, cy = dx + int(dish.width * fx), dy + int(dish.height * fy)
            d2 = ImageDraw.Draw(img)
            d2.ellipse((cx - 10, cy - 10, cx + 10, cy + 10), fill=(255, 255, 255, 120), outline=(255, 255, 255, 230))
            d2.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=(255, 255, 255, 255))

        # index, right
        d.text((1118, 470), f"[ {pos:02d} / {total:02d} ]", font=self.text(15), fill=MUTED, anchor="ma")
        return img.convert("RGB")

    def _fit_name(self, d: ImageDraw.ImageDraw, name: str):
        max_w = 1120
        for size in range(124, 40, -4):
            font = self.display(size)
            lines = self._wrap(d, name, font, max_w)
            if len(lines) <= 2 and all(d.textlength(l, font=font) <= max_w for l in lines):
                if len(lines) == 1 or size <= 96:
                    return lines, font
        font = self.display(44)
        return self._wrap(d, name, font, max_w)[:2], font

    @staticmethod
    def _wrap(d, text, font, max_w):
        words, lines, cur = text.split(), [], ""
        for w in words:
            t = f"{cur} {w}".strip()
            if d.textlength(t, font=font) <= max_w or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) == 2 and d.textlength(lines[0], font=font) > 1.6 * d.textlength(lines[1], font=font) \
                and len(words) > 2:  # balance the two lines
            half = len(words) // 2
            lines = [" ".join(words[:half]), " ".join(words[half:])]
        return lines

    @staticmethod
    def _shadow(dish: Image.Image) -> Image.Image:
        """Soft contact shadow, 40px of padding on every side so the blur never hits an edge."""
        pad, k = 40, 4
        w, h = dish.width + 2 * pad, dish.height + 2 * pad
        small = Image.new("L", (w // k, h // k), 0)
        a = dish.split()[3].resize((max(1, dish.width // k), max(1, dish.height // k)))
        small.paste(a.point(lambda v: int(v * 0.42)), (pad // k, (pad + 30) // k))
        alpha = small.filter(ImageFilter.GaussianBlur(6)).resize((w, h), Image.BILINEAR)
        out = Image.new("RGBA", (w, h), (16, 41, 30, 0))
        out.putalpha(alpha)
        return out

    def _chip(self, img: Image.Image, xy, label: str) -> int:
        d = ImageDraw.Draw(img)
        f = self.text(13, 700)
        w = int(self._spaced_len(d, label, f, 1.5)) + 40
        x, y = xy
        d.rounded_rectangle((x, y, x + w, y + 32), radius=16, fill=(255, 255, 255, 220), outline=(255, 255, 255))
        d.ellipse((x + 14, y + 13, x + 20, y + 19), fill=GREEN)
        self._spaced(d, (x + 28, y + 8), label, f, INK, 1.5)
        return x + w

    @staticmethod
    def _spaced(d, xy, text, font, fill, spacing):
        x, y = xy
        for ch in text:
            d.text((x, y), ch, font=font, fill=fill)
            x += d.textlength(ch, font=font) + spacing

    @staticmethod
    def _spaced_len(d, text, font, spacing):
        return sum(d.textlength(ch, font=font) + spacing for ch in text)
