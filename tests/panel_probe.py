"""Pixel probe for floating HUD panels (picker/history).

Renders a high-contrast checkerboard behind the HUD, hides the panel's own
content, and asserts the panel surface stays one flat dark color. Catches
translucent panel backgrounds that let site content bleed through and look
like stray blobs or texture behind the text.
"""
from __future__ import annotations

import io

CHECKER = "repeating-linear-gradient(90deg, #ffffff 0 16px, #000000 16px 32px)"


def check_panel_opaque(page, selector: str, name: str) -> str | None:
    page.wait_for_timeout(250)
    page.evaluate(
        """({selector, checker}) => {
            const stage = document.getElementById('stage');
            if (stage) {
                stage.dataset.probeVis = stage.style.visibility;
                stage.style.visibility = 'hidden';
            }
            document.body.dataset.probeBg = document.body.style.background;
            document.body.style.background = checker;
            const panel = document.querySelector(selector);
            window.__probeFocus = document.activeElement;
            for (const child of panel.children) {
                child.dataset.probeVis = child.style.visibility;
                child.style.visibility = 'hidden';
            }
        }""",
        {"selector": selector, "checker": CHECKER},
    )
    page.wait_for_timeout(120)
    try:
        box = page.locator(selector).bounding_box()
        if not box or box["width"] < 40 or box["height"] < 40:
            return f"{name}: panel too small to probe ({box})"
        inset = 12
        clip = {
            "x": box["x"] + inset,
            "y": box["y"] + inset,
            "width": box["width"] - inset * 2,
            "height": box["height"] - inset * 2,
        }
        png = page.screenshot(clip=clip)
        from PIL import Image

        im = Image.open(io.BytesIO(png)).convert("RGB")
        extrema = im.getextrema()
        worst = max(hi - lo for lo, hi in extrema)
        lo_mean = sum(lo for lo, _ in extrema) / 3
        hi_mean = sum(hi for _, hi in extrema) / 3
        if worst > 2:
            return (
                f"{name}: background is translucent — backdrop leaks through "
                f"(channel range {worst}, extrema {extrema})"
            )
        if hi_mean > 90 or lo_mean < 4:
            return f"{name}: panel surface brightness out of range ({extrema})"
        return None
    finally:
        page.evaluate(
            """(selector) => {
                const stage = document.getElementById('stage');
                if (stage) stage.style.visibility = stage.dataset.probeVis || '';
                document.body.style.background = document.body.dataset.probeBg || '';
                const panel = document.querySelector(selector);
                for (const child of panel.children) {
                    child.style.visibility = child.dataset.probeVis || '';
                }
                const prev = window.__probeFocus;
                if (prev && typeof prev.focus === 'function' && document.contains(prev)) prev.focus();
            }""",
            selector,
        )
