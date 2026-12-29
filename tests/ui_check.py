#!/usr/bin/env python3
"""UI verification for Mono: screenshots, console errors, state transitions.

Run with a Python that has Playwright (the mise 3.13 interpreter):
  python3 tests/ui_check.py --out tests/shots --watch 45
  python3 tests/ui_check.py --trigger-cmd "paplay --device=tvtest /tmp/tts.wav" --watch 45
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

BACKEND = os.environ.get("MONO_BACKEND", "http://127.0.0.1:4182").rstrip("/")

from playwright.sync_api import sync_playwright


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"{BACKEND}/")
    ap.add_argument("--out", default="tests/shots")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--watch", type=float, default=0)
    ap.add_argument("--trigger-cmd", default="")
    ap.add_argument("--trigger-delay", type=float, default=1.5)
    ap.add_argument("--sizes", action="store_true", help="also check narrow/wide viewports")
    args = ap.parse_args()

    # When the Mono overlay plugin is connected it owns the on-screen HUD and
    # the viewer intentionally hides its own one; this check targets the viewer
    # HUD, so skip rather than wait for a HUD that is hidden by design.
    try:
        with urlopen(args.url.rstrip("/") + "/api/state", timeout=3) as resp:
            if json.loads(resp.read().decode()).get("hud_active"):
                print("SKIP: HUD is owned by the Omarchy shell overlay (hud_active=true)")
                return 0
    except Exception:
        pass

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    failures: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/brave", headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": args.width, "height": args.height}, device_scale_factor=1)
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_function("() => document.getElementById('hud').dataset.ready === '1'", timeout=15000)
        page.wait_for_timeout(1200)

        trigger = None
        if args.trigger_cmd:
            time.sleep(args.trigger_delay)
            trigger = subprocess.Popen(shlex.split(args.trigger_cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        seen: list[str] = []
        def snap(tag: str) -> dict:
            info = page.evaluate("""async () => {
                const s = await (await fetch('/api/state')).json();
                return {
                    state: s,
                    mode: document.getElementById('hud').dataset.mode,
                    eyebrow: document.getElementById('eyebrow').textContent,
                    primary: document.getElementById('primary').textContent,
                    secondary: document.getElementById('secondary').textContent,
                    overflow: document.documentElement.scrollWidth - window.innerWidth,
                    iframeReady: document.getElementById('site').classList.contains('ready'),
                    typebarHidden: document.getElementById('typebar').hidden,
                };
            }""")
            page.screenshot(path=str(out / f"{tag}.png"))
            print(json.dumps({
                "tag": tag, "mode": info["mode"], "eyebrow": info["eyebrow"],
                "primary": info["primary"][:120], "secondary": info["secondary"][:120],
                "overflow": info["overflow"], "iframeReady": info["iframeReady"],
                "backend_mode": info["state"].get("mode"),
                "elapsed": info["state"].get("elapsed"),
            }, ensure_ascii=False))
            return info

        info = snap("00-initial")
        seen.append(info["mode"])
        if info["overflow"] > 0:
            failures.append(f"initial horizontal overflow: {info['overflow']}")
        if not info["iframeReady"]:
            failures.append("site iframe did not load")

        if args.watch > 0:
            deadline = time.time() + args.watch
            n = len(seen)
            last_mode = info["mode"]
            while time.time() < deadline:
                page.wait_for_timeout(120)
                try:
                    st = page.evaluate("() => fetch('/api/state').then(r => r.json())")
                except Exception:
                    continue
                mode = st.get("mode", "")
                if mode != last_mode:
                    last_mode = mode
                    n += 1
                    page.wait_for_timeout(180)
                    inf = snap(f"{n:02d}-{mode}")
                    seen.append(inf["mode"])
                    if inf["overflow"] > 0:
                        failures.append(f"overflow in {mode}: {inf['overflow']}")
                    if mode in ("done", "error"):
                        page.wait_for_timeout(1400)
                        n += 1
                        snap(f"{n:02d}-{mode}-settled")
                        break
            if "done" not in [m for m in seen] and "error" not in [m for m in seen]:
                failures.append(f"watch timed out; states seen: {seen}")
            if trigger is not None:
                try:
                    trigger.wait(timeout=2)
                except Exception:
                    trigger.kill()

        if args.sizes:
            for w, h in [(1280, 800), (1024, 700), (390, 844)]:
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(350)
                inf = snap(f"size-{w}x{h}")
                if inf["overflow"] > 0:
                    failures.append(f"overflow at {w}x{h}: {inf['overflow']}")
                box = page.evaluate("() => { const r = document.getElementById('hud').getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; }")
                if box["x"] < -1 or box["y"] < -1 or box["x"] + box["w"] > w + 1:
                    failures.append(f"hud out of viewport at {w}x{h}: {box}")
            page.set_viewport_size({"width": args.width, "height": args.height})

        browser.close()

    print("console/page errors:", errors)
    if errors:
        failures.append(f"console errors: {errors[:3]}")
    if failures:
        print("FAILURES:", failures)
        return 1
    print("UI CHECK OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
