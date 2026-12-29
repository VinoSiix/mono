#!/usr/bin/env python3
"""Headless check for the HUD target chip and agent picker.

Read-only by default. Pass --cycle to pin the current agent and then restore
automatic routing (returns to the same agent for the current site).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.request import urlopen

BACKEND = os.environ.get("MONO_BACKEND", "http://127.0.0.1:4182").rstrip("/")

from playwright.sync_api import sync_playwright

from panel_probe import check_panel_opaque

def api_state() -> dict:
    with urlopen(f"{BACKEND}/api/state", timeout=3) as resp:
        return json.loads(resp.read().decode())


def wait_state(predicate, timeout: float = 10.0) -> dict | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            s = api_state()
            if predicate(s):
                return s
        except Exception:
            pass
        time.sleep(0.2)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"{BACKEND}/")
    ap.add_argument("--out", default="tests/shots/picker")
    ap.add_argument("--cycle", action="store_true", help="pin the current agent then restore auto routing")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    failures: list[str] = []

    initial = api_state()
    if initial.get("hud_active"):
        print("SKIP: HUD is owned by the Omarchy shell overlay (hud_active=true)")
        return 0
    if not (initial.get("site") or {}).get("url") or not initial.get("target"):
        print("SKIP: no site/target is active")
        return 0

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/brave", headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_function("() => document.getElementById('hud').dataset.ready === '1'", timeout=15000)
        page.wait_for_timeout(900)

        chip = page.locator("#targetChip")
        try:
            chip.wait_for(state="visible", timeout=20000)
        except Exception:
            pass  # let the assertion below report a genuinely hidden chip
        if not chip.is_visible():
            failures.append("target chip is not visible in idle mode")
        page.screenshot(path=str(out / "01-target-chip.png"))
        print("chip:", chip.inner_text().strip())

        chip.click()
        page.wait_for_selector("#picker:not([hidden])", timeout=3000)
        try:
            page.wait_for_selector("#pickerList .picker-item", timeout=20000)
        except Exception:
            pass  # let the count assertions below report the empty list
        page.wait_for_timeout(350)
        if chip.get_attribute("aria-expanded") != "true":
            failures.append("aria-expanded not true while picker open")
        items = page.locator("#pickerList .picker-item")
        count = items.count()
        print("agents listed:", count)
        if count < 1:
            failures.append("picker listed no agents")
        if page.locator("#pickerList .picker-item.current").count() != 1:
            failures.append("picker should mark exactly one current agent")
        page.screenshot(path=str(out / "02-picker.png"))
        probe_err = check_panel_opaque(page, "#picker", "target picker")
        if probe_err:
            failures.append(probe_err)

        # Keyboard: Esc closes and restores focus; Enter on the chip reopens it.
        page.keyboard.press("Escape")
        page.wait_for_selector("#picker", state="hidden", timeout=2000)
        if chip.get_attribute("aria-expanded") != "false":
            failures.append("aria-expanded not reset after Esc")
        focus_id = page.evaluate("() => document.activeElement && document.activeElement.id")
        if focus_id != "targetChip":
            failures.append(f"focus not returned to chip after Esc (got {focus_id!r})")

        chip.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("#picker:not([hidden])", timeout=2000)
        page.wait_for_selector("#pickerList .picker-item", timeout=20000)
        page.wait_for_timeout(250)
        box = page.evaluate("() => { const r = document.getElementById('picker').getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; }")
        if box["x"] < -1 or box["x"] + box["w"] > 1441 or box["y"] < -1:
            failures.append(f"picker out of viewport at 1440: {box}")

        # List semantics, option ids, and arrow/Home/End navigation.
        list_role = page.evaluate("() => document.getElementById('pickerList').getAttribute('role')")
        if list_role != "listbox":
            failures.append(f"picker list role {list_role!r} != 'listbox'")
        panes = page.evaluate("""() => Array.from(document.querySelectorAll('#pickerList .picker-item')).map((b) => ({
            pane: b.dataset.pane,
            id: b.id,
            focused: document.activeElement === b,
        }))""")
        if any(not p["id"].startswith("picker-opt-") for p in panes):
            failures.append("picker options missing stable ids")
        start = next((i for i, p in enumerate(panes) if p["focused"]), -1)
        if start == -1:
            failures.append("picker did not focus the current option on open")
        elif len(panes) > 1:
            def focused_pane() -> str:
                return page.evaluate(
                    "() => (document.activeElement && document.activeElement.dataset && document.activeElement.dataset.pane) || ''"
                )

            page.keyboard.press("ArrowDown")
            if focused_pane() != panes[(start + 1) % len(panes)]["pane"]:
                failures.append("ArrowDown did not move to the next agent")
            page.keyboard.press("ArrowUp")
            if focused_pane() != panes[start]["pane"]:
                failures.append("ArrowUp did not move back to the previous agent")
            page.keyboard.press("End")
            if focused_pane() != panes[-1]["pane"]:
                failures.append("End did not focus the last agent")
            page.keyboard.press("Home")
            if focused_pane() != panes[0]["pane"]:
                failures.append("Home did not focus the first agent")
            print("picker keyboard nav ok:", len(panes), "agents")

        if args.cycle:
            before = initial["target"].get("pane")
            page.locator("#pickerList .picker-item.current").click()
            pinned = wait_state(
                lambda s: (s.get("target") or {}).get("pane") == before and (s.get("target") or {}).get("pinned") is True
            )
            if not pinned:
                failures.append("pinning the current agent did not update backend state")
            else:
                page.wait_for_function(
                    "() => document.getElementById('targetChip').classList.contains('pinned')", timeout=5000
                )
                page.screenshot(path=str(out / "03-pinned-chip.png"))
                chip.click()
                page.wait_for_selector("#pickerList .picker-item", timeout=20000)
                auto = page.locator("#pickerAuto")
                if not auto.is_visible():
                    failures.append("auto routing button hidden while pinned")
                else:
                    auto.click()
                    auto_state = wait_state(
                        lambda s: (s.get("target") or {}).get("pane") == before
                        and (s.get("target") or {}).get("pinned") is False
                        and (s.get("target") or {}).get("sticky") is True
                    )
                    if not auto_state:
                        failures.append("automatic routing did not restore the unpinned, remembered target")
                    page.wait_for_timeout(250)
                    page.screenshot(path=str(out / "04-auto-target.png"))

        # Narrow viewport with the picker open.
        if not page.locator("#picker").is_visible():
            chip.click()
        page.wait_for_selector("#pickerList .picker-item", timeout=20000)
        page.wait_for_timeout(200)
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(350)
        page.screenshot(path=str(out / "05-picker-390.png"))
        box = page.evaluate("() => { const r = document.getElementById('picker').getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; }")
        if box["x"] < -1 or box["x"] + box["w"] > 391 or box["y"] < -1:
            failures.append(f"picker out of viewport at 390: {box}")
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        if overflow > 0:
            failures.append(f"horizontal overflow at 390 with picker open: {overflow}")
        pbox = page.evaluate("() => { const r = document.getElementById('picker').getBoundingClientRect(); return r.y + r.height; }")
        if pbox > 845:
            failures.append(f"picker extends past viewport bottom at 390: {pbox}")
        page.keyboard.press("Escape")
        page.wait_for_selector("#picker", state="hidden", timeout=2000)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(250)
        page.screenshot(path=str(out / "06-hud-after.png"))
        browser.close()

    print("console/page errors:", errors)
    if errors:
        failures.append(f"console errors: {errors[:3]}")
    if failures:
        print("FAILURES:", failures)
        return 1
    print("PICKER CHECK OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
