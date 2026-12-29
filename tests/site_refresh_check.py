#!/usr/bin/env python3
"""Headless check: the viewer refreshes its iframe when the site files change.

Fakes the SSE/state transport so `site_seq` bumps are deterministic, then
verifies the refresh happens at safe moments, waits for busy/typing/panel
states to finish, and never yanks the user away from their own navigation.
"""
from __future__ import annotations

import argparse
import copy
import http.server
import json
import os
import sys
import threading
import time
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


def start_fixture_site() -> tuple[http.server.ThreadingHTTPServer, str]:
    """Tiny framable local page so the check never depends on the live site."""
    class Fixture(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            body = b"<!doctype html><title>Fixture site</title><p>fixture</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    ).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def build_base(base: dict, site_url: str) -> dict:
    s = copy.deepcopy(base)
    site = {"url": site_url + "/sky.html", "title": "Test site",
            "project": "demo-site", "reachable": True, "cwd": ""}
    target = {
        "pane": 1, "title": "FDE", "label": "FDE", "project": "demo-site",
        "cwd": "", "state": "idle", "pinned": False, "sticky": True, "window": "",
    }
    s.update(site=site, target=target, mode="idle", started_at=None, command="",
             reply="", error="", status="", activity="", elapsed=0, ui_version="test-v1",
             reload_seq=0, site_seq=0, hud_active=False)
    return s


def wait_for(page, fn, timeout_ms: int = 4000) -> bool:
    """Poll while pumping Playwright events (listeners only fire during API calls)."""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if fn():
            return True
        page.wait_for_timeout(100)
    return fn()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"{BACKEND}/")
    ap.add_argument("--out", default="tests/shots/site-refresh")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    errors: list[str] = []
    fixture_httpd, site_url = start_fixture_site()
    base = build_base(api_state(), site_url)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/brave", headless=True, args=["--no-sandbox"])

        def new_page(tag: str):
            page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            page.on("console", lambda m: errors.append(f"{tag}: {m.text}") if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(f"{tag}: {e}"))
            frame_navs: list[str] = []
            page.on("framenavigated", lambda f: frame_navs.append(f.url)
                    if f != page.main_frame and f.url.startswith("http") else None)
            page.add_init_script(
                "window.__fakeState = " + json.dumps(base, ensure_ascii=False) + ";\n" + FAKE_TRANSPORT
            )
            page.goto(args.url, wait_until="domcontentloaded")
            page.wait_for_function("() => document.getElementById('hud').dataset.ready === '1'", timeout=15000)
            if not wait_for(page, lambda: len(frame_navs) >= 1, 6000):
                failures.append(f"{tag}: initial site never loaded")
            page.wait_for_timeout(250)
            return page, frame_navs

        def emit(page, **kw) -> None:
            page.evaluate(
                "(s) => { window.__fakeState = s; if (window.__es && window.__es.onopen) window.__es.onopen({}); "
                "if (window.__es) window.__es.emit(s); }",
                dict(base, **kw),
            )

        # 1. idle → a settled site change refreshes the iframe and says so.
        page, navs = new_page("idle")
        before = len(navs)
        emit(page, site_seq=1)
        if not wait_for(page, lambda: len(navs) > before, 4000):
            failures.append("idle: iframe did not refresh after site_seq bump")
        else:
            toast = page.evaluate("() => { const t = document.getElementById('toast'); return t.hidden ? '' : t.textContent; }")
            if "Site changed" not in toast:
                failures.append(f"idle: expected site-changed toast, got {toast!r}")
        page.wait_for_timeout(500)
        if len(navs) > before + 1:
            failures.append(f"idle: expected one refresh, got {len(navs) - before}")
        page.screenshot(path=str(out / "site-refreshed.png"))
        page.close()

        # 2. working → refresh waits until the turn finishes.
        page, navs = new_page("working")
        before = len(navs)
        emit(page, mode="working", command="make it blue", elapsed=2, site_seq=1)
        page.wait_for_timeout(900)
        if len(navs) != before:
            failures.append("working: refreshed mid-turn")
        emit(page, mode="done", command="make it blue", elapsed=6, reply="Made it blue.", site_seq=1)
        if not wait_for(page, lambda: len(navs) > before, 3500):
            failures.append("working: did not refresh after the turn finished")
        page.close()

        # 3. typed draft open → refresh waits until the typebar closes.
        page, navs = new_page("typing")
        before = len(navs)
        page.click("#typeBtn")
        page.fill("#typeInput", "make the cards bigger")
        emit(page, site_seq=1)
        page.wait_for_timeout(900)
        if len(navs) != before:
            failures.append("typing: refreshed and lost the typed draft")
        page.keyboard.press("Escape")
        if not wait_for(page, lambda: len(navs) > before, 3500):
            failures.append("typing: did not refresh after closing the typebar")
        page.close()

        # 4. target picker open → refresh waits until it closes.
        page, navs = new_page("picker")
        before = len(navs)
        page.click("#targetChip")
        page.wait_for_selector(".picker-item", timeout=5000)
        emit(page, site_seq=1)
        page.wait_for_timeout(900)
        if len(navs) != before:
            failures.append("picker: refreshed while the picker was open")
        page.keyboard.press("Escape")
        if not wait_for(page, lambda: len(navs) > before, 3500):
            failures.append("picker: did not refresh after closing the picker")
        page.close()

        # 5. user navigated inside the iframe → auto-refresh leaves them alone
        #    until an explicit reload.
        page, navs = new_page("usernav")
        page.wait_for_timeout(2200)  # let our own load look "old" to the page
        page.evaluate("(u) => { document.getElementById('site').src = u; }", site_url + "/index.html")
        if not wait_for(page, lambda: any("index.html" in u for u in navs), 4000):
            failures.append("usernav: test navigation did not load")
        before = len(navs)
        emit(page, site_seq=1)
        page.wait_for_timeout(1200)
        if len(navs) != before:
            failures.append("usernav: auto-refresh reloaded over the user's navigation")
        page.click("#reloadBtn")
        if not wait_for(page, lambda: len(navs) > before, 3500):
            failures.append("usernav: manual reload did not work")
        page.close()

        browser.close()

    fixture_httpd.shutdown()
    fixture_httpd.server_close()
    for e in errors[:10]:
        failures.append(f"console error: {e}")
    if failures:
        for f in failures:
            print("FAIL:", f)
        print("SITE REFRESH CHECK FAILED")
        return 1
    print("SITE REFRESH CHECK OK (5 scenarios: idle, working, typing, picker, user navigation)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
