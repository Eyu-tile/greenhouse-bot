"""Make floating cut-outs for dishes that don't have one yet (e.g. new dishes added on the website).

    pip install rembg onnxruntime
    python tools/make_cutouts.py

Downloads each new dish photo from the website menu, removes the background and saves it in
assets/cutouts/. The bot then shows that dish as a designed card. Takes ~10 seconds per dish; the first
run also downloads the background-removal model (~220 MB).
"""
from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

import httpx
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cards import photo_key  # noqa: E402
from config import load_config  # noqa: E402
from menu import load_restaurant  # noqa: E402
from menu_source import MenuSource  # noqa: E402


def main() -> None:
    try:
        from rembg import new_session, remove
    except ImportError:
        raise SystemExit("First run:  pip install rembg onnxruntime")
    cfg = load_config()
    source = MenuSource(load_restaurant(cfg.restaurant_path), cfg.menu_snapshot_path)
    asyncio.run(source.refresh())  # latest menu from the website
    out = cfg.banner_path.parent / "cutouts"
    out.mkdir(exist_ok=True)
    todo = [i for i in source.menu.items if i.photo and not (out / f"{photo_key(i.photo)}.webp").exists()]
    if not todo:
        print("Every dish already has a cut-out ✅")
        return
    session = new_session("birefnet-general-lite")
    for item in todo:
        try:
            raw = httpx.get(item.photo, timeout=60, follow_redirects=True).raise_for_status().content
        except httpx.HTTPError as e:
            print(f"⚠️  {item.name}: could not download photo ({e})")
            continue
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        im.thumbnail((1024, 1024))
        cut = remove(im, session=session)
        a = np.array(cut.split()[3])
        a[a < 20] = 0
        cut.putalpha(Image.fromarray(a))
        cut = cut.crop(cut.getbbox())
        cut.thumbnail((720, 720), Image.LANCZOS)
        cut.save(out / f"{photo_key(item.photo)}.webp", "WEBP", quality=88, method=4)
        print(f"✅ {item.name}")
    import make_small_images   # the light copies the Mini App loads
    make_small_images.main()
    print("Done. Restart the bot (or just open the dish again) to see the new cards.")


if __name__ == "__main__":
    main()
