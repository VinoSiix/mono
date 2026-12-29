#!/usr/bin/env python3
"""Headless check: an open viewer reloads itself when ui_version changes.

Fakes the SSE/state transport so version changes are deterministic, then
verifies the reload waits for safe moments (no typed draft, picker closed,
no agent turn in progress).
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path
from urllib.request import urlopen

BACKEND = os.environ.get("MONO_BACKEND", "http://127.0.0.1:4182").rstrip("/")

from playwright.sync_api import sync_playwright

FAKE_TRANSPORT = r"""
(() => {
  class FakeEvents {
    constructor(url) { this.url = url; this.onopen = null; this.onmessage = null; this.onerror = null; window.__es = this; }
    close() {}
    emit(data) { if (this.onmessage) this.onmessage({ data: JSON.stringify(data) }); }
  }
  window.EventSource = FakeEvents;
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = String((input && input.url) || input);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), {
      status: 200, headers: { "Content-Type": "application/json" },
    }));
    if (url === "/api/state") return json(window.__fakeState);
    if (url === "/api/agents") {
      const t = (window.__fakeState && window.__fakeState.target) || null;
      const agents = t ? [Object.assign({ routable: true, score: 90, current: true }, t)] : [];
      return json({ ok: true, agents });
    }
    if (url === "/api/target" || url === "/api/cancel" || url === "/api/focus") {
      return json({ ok: true });
    }
    if (url === "/api/command") return json({ ok: true });
    return realFetch(input, init);
  };
})();
"""


def api_state() -> dict:
    with urlopen(f"{BACKEND}/api/state", timeout=3) as resp:
        return json.loads(resp.read().decode())


def build_base(base: dict) -> dict:
    s = copy.deepcopy(base)
    # deterministic fixture: don't embed the live site (CSP frame-ancestors)
    # or depend on whatever agent happens to be targeted right now.
    site = {"url": "about:blank", "title": "Test site", "project": "demo-site",
            "reachable": True, "cwd": ""}
    target = {
        "pane": 1, "title": "FDE", "label": "FDE", "project": "demo-site",
        "cwd": "", "state": "idle", "pinned": False, "sticky": True, "window": "",
    }
    s.update(site=site, target=target, mode="idle", started_at=None, command="",
             reply="", error="", status="", activity="", elapsed=0, ui_version="test-v1",
             hud_active=False)
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"{BACKEND}/")
    ap.add_argument("--out", default="tests/shots/ui-reload")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    errors: list[str] = []
    base = build_base(api_state())

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/brave", headless=True, args=["--no-sandbox"])

        def new_page(tag: str):
            page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            page.on("console", lambda m: errors.append(f"{tag}: {m.text}") if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(f"{tag}: {e}"))
            navs: list[str] = []
            page.on("framenavigated", lambda f: navs.append(f.url) if f == page.main_frame else None)
            page.add_init_script(
                "window.__fakeState = " + json.dumps(base, ensure_ascii=False) + ";\n" + FAKE_TRANSPORT
            )
            page.goto(args.url, wait_until="domcontentloaded")
            page.wait_for_function("() => document.getElementById('hud').dataset.ready === '1'", timeout=15000)
            page.wait_for_timeout(250)
            page.evaluate("window.__marker = 'kept'")
            return page, navs

        def emit(page, **kw) -> None:
            page.evaluate(
                "(s) => { window.__fakeState = s; if (window.__es && window.__es.onopen) window.__es.onopen({}); "
                "if (window.__es) window.__es.emit(s); }",
                dict(base, **kw),
            )

        def reloaded(page, timeout: int = 3500) -> bool:
            try:
                page.wait_for_function("() => !window.__marker", timeout=timeout)
                return True
            except Exception:
                return False

        # 1. same version → never reloads, even across state changes.
        page, navs = new_page("same")
        emit(page, mode="done", reply="Updated")
        page.wait_for_timeout(900)
        if page.evaluate("() => window.__marker") != "kept" or len(navs) != 1:
            failures.append("same ui_version should not reload")
        page.close()

        # 2. new version while idle → reloads promptly.
        page, navs = new_page("idle")
        emit(page, ui_version="test-v2")
        if not reloaded(page):
            failures.append("idle: did not reload after ui_version change")
        elif len(navs) < 2:
            failures.append("idle: reload did not navigate")
        page.close()

        # 3. new version while typing → waits until the typebar closes.
        page, navs = new_page("typing")
        page.click("#typeBtn")
        page.fill("#typeInput", "make the cards bigger")
        emit(page, ui_version="test-v2")
        page.wait_for_timeout(900)
        if page.evaluate("() => window.__marker") != "kept":
            failures.append("typing: reloaded and lost the typed draft")
        page.keyboard.press("Escape")
        if not reloaded(page):
            failures.append("typing: did not reload after closing the typebar")
        page.close()

        # 4. new version while the agent is working → waits until done.
        page, navs = new_page("working")
        emit(page, ui_version="test-v2", mode="working", command="make it blue", elapsed=3)
        page.wait_for_timeout(900)
        if page.evaluate("() => window.__marker") != "kept":
            failures.append("working: reloaded mid-turn")
        emit(page, ui_version="test-v2", mode="done", command="make it blue", elapsed=9,
             reply="Made it blue.")
        if not reloaded(page):
            failures.append("working: did not reload after the turn finished")
        page.close()

        # 5. new version while the target picker is open → waits until closed.
        page, navs = new_page("picker")
        page.click("#targetChip")
        page.wait_for_selector(".picker-item", timeout=5000)
        emit(page, ui_version="test-v2")
        page.wait_for_timeout(900)
        if page.evaluate("() => window.__marker") != "kept":
            failures.append("picker: reloaded while the picker was open")
        page.keyboard.press("Escape")
        if not reloaded(page):
            failures.append("picker: did not reload after closing the picker")
        page.screenshot(path=str(out / "reloaded.png"))
        page.close()

        browser.close()

    for e in errors[:10]:
        failures.append(f"console error: {e}")
    if failures:
        for f in failures:
            print("FAIL:", f)
        print("UI RELOAD CHECK FAILED")
        return 1
    print("UI RELOAD CHECK OK (5 scenarios: stable, idle, typing, working, picker)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
