"""Make the light versions the Mini App loads (run after make_cutouts.py; it is quick and safe to re-run).

    python tools/make_small_images.py

- assets/cutouts/s/<key>.webp  320 px: menu tiles and cart lines
- assets/cutouts/m/<key>.webp  480 px: the big dishes on the top slides
- assets/logo-192.webp         the logo at the size the app shows it
- assets/fonts/*.woff2         the two fonts, Latin letters only (Amharic uses the phone's own font)

The full-size cut-outs stay for the dish sheet and for the cards the bot draws in Telegram.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SIZES = {"s": (320, 74), "m": (480, 76)}
LATIN = ("U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+2000-206F,U+2074,U+20AC,"
         "U+2122,U+2190-2199,U+2212,U+2215")


def small(src: Path, out: Path, size: int, quality: int) -> bool:
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return False
    im = Image.open(src)
    im.load()
    im.thumbnail((size, size), Image.LANCZOS)
    out.parent.mkdir(exist_ok=True)
    im.save(out, "WEBP", quality=quality, method=6, alpha_quality=80)
    return True


def fonts() -> int:
    try:
        from fontTools import subset
    except ImportError:
        print("fonts skipped: pip install fonttools brotli")
        return 0
    n = 0
    for ttf in sorted((ASSETS / "fonts").glob("*.ttf")):
        out = ttf.with_suffix(".woff2")
        if out.exists() and out.stat().st_mtime >= ttf.stat().st_mtime:
            continue
        src = ttf
        try:   # the app uses weights 400-900 at text size: drop the rest of a variable font
            from fontTools.ttLib import TTFont
            from fontTools.varLib import instancer
            f = TTFont(ttf)
            if "fvar" in f:
                axes = {a.axisTag: a for a in f["fvar"].axes}
                limits = {}
                if "wght" in axes:
                    limits["wght"] = (max(400, axes["wght"].minValue), min(900, axes["wght"].maxValue))
                if "opsz" in axes:
                    limits["opsz"] = min(max(14, axes["opsz"].minValue), axes["opsz"].maxValue)
                if limits:
                    src = out.with_suffix(".tmp.ttf")
                    instancer.instantiateVariableFont(f, limits).save(src)
        except Exception as e:   # noqa: BLE001 - the plain subset below still works
            print(f"{ttf.name}: kept all weights ({e})")
        subset.main([str(src), f"--unicodes={LATIN}", "--flavor=woff2", f"--output-file={out}",
                     "--layout-features=*", "--no-hinting", "--desubroutinize"])
        if src != ttf:
            src.unlink()
        n += 1
    return n


def main() -> None:
    made = 0
    for src in sorted((ASSETS / "cutouts").glob("*.webp")):
        for name, (size, q) in SIZES.items():
            made += small(src, ASSETS / "cutouts" / name / src.name, size, q)
    logo = ASSETS / "logo.png"
    made += small(logo, ASSETS / "logo-192.webp", 192, 85)
    made += fonts()
    print(f"made {made} file(s)")


if __name__ == "__main__":
    sys.exit(main())
