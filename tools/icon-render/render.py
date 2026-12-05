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


def render(browser, size, variant=""):
    page = browser.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
    try:
        page.set_content((root / "icon.html").read_text(encoding="utf-8"))
        if variant:
            page.evaluate("variant => document.body.classList.add(variant)", variant)
        return Image.open(BytesIO(page.screenshot(omit_background=variant != "apple"))).convert("RGBA")
    finally:
        page.close()


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
    flat = {n: render(browser, n, "flat") for n in (16, 32, 48, 96, 512)}
    for n in (48, 96):
        flat[n].save(out / f"icon-{n}.png", optimize=True)
    for n in (192, 512):
        render(browser, n).save(out / f"icon-{n}.png", optimize=True)
    flat[512].save(out / "icon.webp", lossless=True, method=6)
    flat[48].save(out / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=[flat[16], flat[32]])
    render(browser, 180, "apple").convert("RGB").save(out / "apple-touch-icon.png", optimize=True)
    browser.close()
