"""Render the icon source without cropping a previously exported bitmap.
Install Pillow and Playwright, then run python -m playwright install chromium.
Run this script from any directory; assets are written to static/.
Optional: set CHROMIUM_PATH to an installed Chromium executable.
"""
from pathlib import Path
from io import BytesIO
import os
from PIL import Image
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parent
out = root.parent.parent / "static"
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
    imgs = {}
    for n in (16, 32, 48, 96, 192, 512, 180):
        page = browser.new_page(viewport={"width": n, "height": n}, device_scale_factor=1)
        page.set_content((root / "icon.html").read_text(encoding="utf-8"))
        if n == 180:
            page.evaluate("document.body.classList.add('apple')")
        image = Image.open(BytesIO(page.screenshot(omit_background=n != 180))).convert("RGBA")
        imgs[n] = image
        if n == 180:
            image.convert("RGB").save(out / "apple-touch-icon.png", optimize=True)
        elif n >= 48:
            image.save(out / f"icon-{n}.png", optimize=True)
        page.close()
    imgs[512].save(out / "icon.webp", lossless=True, method=6)
    imgs[48].save(out / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=[imgs[16], imgs[32]])
    browser.close()
