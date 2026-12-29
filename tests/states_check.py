#!/usr/bin/env python3
"""Headless state-matrix check for the HUD.

Read-only: fakes the SSE/state stream in the page so every HUD state renders
deterministically, then checks text, the Open-in-Tern button, layout bounds at
wide/narrow viewports, and screenshots each state.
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
  window.__rafCount = 0;
  const __raf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => __raf((t) => { window.__rafCount += 1; return cb(t); });
  class FakeEvents {
    constructor(url) { this.url = url; this.onopen = null; this.onmessage = null; this.onerror = null; window.__es = this; }
    close() {}
    emit(data) { if (this.onmessage) this.onmessage({ data: JSON.stringify(data) }); }
  }
  window.EventSource = FakeEvents;
  window.__focusCalls = 0;
  window.__cancelCalls = 0;
  window.__commandCalls = [];
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = String((input && input.url) || input);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), {
      status: 200, headers: { "Content-Type": "application/json" },
    }));
    if (url === "/api/state") return json(window.__fakeState);
    if (url === "/api/focus") { window.__focusCalls += 1; return json({ ok: true }); }
    if (url === "/api/agents") return json({ ok: true, agents: [] });
    if (url === "/api/target") return json({ ok: true });
    if (url === "/api/cancel") { window.__cancelCalls += 1; return json({ ok: true }); }
    if (url === "/api/command") {
      let body = {};
      try { body = JSON.parse((init && init.body) || "{}"); } catch {}
      window.__commandCalls.push(body);
      return json({ ok: true });
    }
    return realFetch(input, init);
  };
})();
"""


def api_state() -> dict:
    with urlopen(f"{BACKEND}/api/state", timeout=3) as resp:
        return json.loads(resp.read().decode())


def build_states(base: dict) -> list[dict]:
    # deterministic fixture: never embed the live site (it can send a
    # frame-ancestors CSP that blocks the viewer iframe and logs an error)
    # or the live agent label, which the assertions below are keyed to.
    site = {"url": "about:blank", "title": "Test site", "project": "demo-site",
            "reachable": True, "cwd": ""}
    target = {
        "pane": 1, "title": "FDE", "label": "FDE", "project": "demo-site",
        "cwd": "", "state": "idle", "pinned": False, "sticky": True, "window": "",
    }
    common = copy.deepcopy(base)
    common.update(site=site, target=target, tern_ok=True, started_at=None,
                  hud_active=False, reload_seq=base.get("reload_seq", 0))

    def state(**kw):
        s = copy.deepcopy(common)
        s.update({"command": "", "reply": "", "error": "", "status": "",
                  "activity": "", "changed": [], "elapsed": 0})
        s.update(kw)
        return s

    cmd = "Make the Selected work links underlined and increase spacing between the cards a bit"
    long_cmd = (
        "Make the Selected work section cards larger with more breathing room, soften the "
        "hover underline, keep the wordmark navy, and make sure the layout still looks good "
        "on a narrow phone screen with all text readable and no horizontal scrolling"
    )
    long_reply = (
        "Updated the Selected work section: cards are larger with more spacing, the hover "
        "underline is softer, the wordmark stays navy (#29425f), and the narrow layout has "
        "no overflow. I also checked the other sections and left them unchanged. Let me know "
        "if you want the card gaps tighter on desktop or if any transition still feels "
        "abrupt — happy to tune the timing further."
    )
    return [
        state(name="idle", mode="idle"),
        state(name="idle-site-down", mode="idle", site=dict(site, reachable=False)),
        state(name="idle-tern-down", mode="idle", tern_ok=False),
        state(name="sending", mode="sending", command=cmd, elapsed=1),
        state(name="sending-waiting", mode="sending", command=cmd, elapsed=24,
              status="Agent is busy — waiting…"),
        state(name="working-activity", mode="working", command=cmd, elapsed=37,
              activity="Verifying smoother hover transition"),
        state(name="working-idle", mode="working", command=cmd, elapsed=45),
        state(name="needs_input", mode="needs_input", command=cmd, elapsed=52,
              reply="Should the Selected work links be underlined on hover or always?"),
        state(name="done", mode="done", command=cmd, elapsed=64,
              reply="Made the Selected work links underlined and slightly increased the spacing between cards."),
        state(name="done-changed", mode="done", command=cmd, elapsed=64,
              reply="Made the Selected work links underlined and slightly increased the spacing between cards.",
              changed=["sky.css", "extra.js"]),
        state(name="done-long", mode="done", command=long_cmd, elapsed=90, reply=long_reply),
        state(name="error", mode="error", command=cmd,
              error="The agent is waiting for your answer first."),
        state(name="error-no-command", mode="error", command="",
              error="Something went wrong."),
        state(name="error-no-target", mode="error", target=None, command=cmd,
              error="No agent seems to be working on demo-site (closest: none)."),
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"{BACKEND}/")
    ap.add_argument("--out", default="tests/shots/states")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    failures: list[str] = []

    base = api_state()
    states = build_states(base)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/brave", headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        initial = states[0]
        page.add_init_script(
            "window.__fakeState = " + json.dumps(initial, ensure_ascii=False) + ";\n" + FAKE_TRANSPORT
        )
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_function("() => document.getElementById('hud').dataset.mode === 'idle'", timeout=15000)
        page.wait_for_timeout(500)

        def emit(st: dict) -> None:
            page.evaluate(
                "(s) => { window.__fakeState = s; if (window.__es && window.__es.onopen) window.__es.onopen({}); "
                "if (window.__es) window.__es.emit(s); }",
                st,
            )
            page.wait_for_timeout(160)

        def snap(name: str, st: dict, width: int) -> dict:
            info = page.evaluate("""() => {
                const $ = (id) => document.getElementById(id);
                const hud = $('hud');
                const r = hud.getBoundingClientRect();
                const tern = $('ternBtn');
                return {
                    mode: hud.dataset.mode,
                    eyebrow: $('eyebrow').textContent,
                    primary: $('primary').textContent,
                    secondary: $('secondaryText').textContent,
                    timerHidden: $('timer').hidden,
                    timer: $('timer').textContent,
                    ternHidden: tern.hidden,
                    ternTitle: tern.title,
                    ternAria: tern.getAttribute('aria-label'),
                    retryHidden: $('retryBtn').hidden,
                    retryAria: $('retryBtn').getAttribute('aria-label'),
                    warnHidden: $('warnLine').hidden,
                    warnTernHidden: $('warnTern').hidden,
                    warnSiteHidden: $('warnSite').hidden,
                    chipHidden: $('targetChip').hidden,
                    chipText: $('targetChipText').textContent,
                    chipAria: $('targetChip').getAttribute('aria-label'),
                    sr: $('srLive').textContent,
                    primaryClamped: (() => {
                        const p = $('primary');
                        return p.scrollHeight > p.clientHeight + 2;
                    })(),
                    overflow: document.documentElement.scrollWidth - window.innerWidth,
                    box: {x: r.x, y: r.y, w: r.width, h: r.height},
                };
            }""")
            page.screenshot(path=str(out / f"state-{st['name']}-{width}.png"))
            print(json.dumps({
                "state": st["name"], "width": width, "mode": info["mode"],
                "primary": info["primary"][:90], "secondary": info["secondary"][:90],
                "ternHidden": info["ternHidden"], "overflow": info["overflow"],
            }, ensure_ascii=False))
            if info["overflow"] > 0:
                failures.append(f"{st['name']}@{width}: horizontal overflow {info['overflow']}")
            b = info["box"]
            if b["x"] < -1 or b["y"] < -1 or b["x"] + b["w"] > width + 1:
                failures.append(f"{st['name']}@{width}: HUD out of viewport {b}")
            vp = page.viewport_size
            if b["y"] + b["h"] > vp["height"] + 1:
                failures.append(f"{st['name']}@{width}: HUD extends past viewport bottom {b}")
            if info["mode"] != st["mode"]:
                failures.append(f"{st['name']}@{width}: mode {info['mode']} != {st['mode']}")
            return info

        for width, height in [(1440, 900), (390, 844)]:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(150)
            for st in states:
                emit(st)
                info = snap(st["name"], st, width)
                name = st["name"]
                sr = info["sr"]
                sr_expect = {
                    "sending": "Sending to",
                    "sending-waiting": "Agent is busy",
                    "working-activity": "making the change",
                    "needs_input": "needs your input",
                    "done": "Updated",
                    "done-changed": "Updated",
                    "done-long": "Updated",
                    "error": "Couldn't do that",
                    "error-no-target": "Couldn't do that",
                }.get(name)
                if sr_expect and sr_expect not in sr:
                    failures.append(f"{name}@{width}: live region missing {sr_expect!r} ({sr!r})")
                if name == "idle-site-down":
                    if info["warnHidden"]:
                        failures.append(f"{name}@{width}: site warning hidden")
                    if info["warnSiteHidden"]:
                        failures.append(f"{name}@{width}: site line hidden")
                    if not info["warnTernHidden"]:
                        failures.append(f"{name}@{width}: Tern line shown for site-only outage")
                elif name == "idle-tern-down":
                    if info["warnHidden"]:
                        failures.append(f"{name}@{width}: Tern warning hidden")
                    if info["warnTernHidden"]:
                        failures.append(f"{name}@{width}: Tern line hidden")
                    if not info["warnSiteHidden"]:
                        failures.append(f"{name}@{width}: site line shown for Tern-only outage")
                elif name == "sending":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden while sending")
                    if info["timerHidden"]:
                        failures.append(f"{name}@{width}: timer hidden while sending")
                    if "Sending to FDE" not in info["primary"]:
                        failures.append(f"{name}@{width}: sending text missing ({info['primary']!r})")
                    if "→ FDE" not in info["secondary"] or "Esc to cancel" not in info["secondary"]:
                        failures.append(f"{name}@{width}: target/cancel hint missing ({info['secondary']!r})")
                    if not info["chipHidden"]:
                        failures.append(f"{name}@{width}: target chip visible while sending")
                elif name == "sending-waiting":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden while waiting")
                    if info["timer"] != "0:24":
                        failures.append(f"{name}@{width}: timer {info['timer']} != 0:24")
                    if "Agent is busy" not in info["primary"]:
                        failures.append(f"{name}@{width}: busy wait status missing ({info['primary']!r})")
                    if "Sending to" in info["primary"]:
                        failures.append(f"{name}@{width}: generic sending text hid wait status")
                    if "Esc to cancel" not in info["secondary"]:
                        failures.append(f"{name}@{width}: cancel hint missing ({info['secondary']!r})")
                elif name == "working-activity":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden while working")
                    if "Verifying smoother hover transition" not in info["secondary"]:
                        failures.append(f"{name}@{width}: activity missing from secondary ({info['secondary']!r})")
                    if info["timer"] != "0:37":
                        failures.append(f"{name}@{width}: timer {info['timer']} != 0:37")
                    if info["ternAria"] != "Open agent window":
                        failures.append(f"{name}@{width}: Tern button missing aria-label")
                    if not info["chipHidden"]:
                        failures.append(f"{name}@{width}: target chip visible while working")
                elif name == "working-idle":
                    if "reloads when done" not in info["secondary"]:
                        failures.append(f"{name}@{width}: continuation hint missing ({info['secondary']!r})")
                    if "Verifying" in info["secondary"]:
                        failures.append(f"{name}@{width}: stale activity leaked ({info['secondary']!r})")
                    if info["timer"] != "0:45":
                        failures.append(f"{name}@{width}: timer {info['timer']} != 0:45")
                elif name == "needs_input":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden while needs_input")
                    if "Should the Selected work links" not in info["primary"]:
                        failures.append(f"{name}@{width}: reply text missing")
                    if info["timer"] != "0:52":
                        failures.append(f"{name}@{width}: timer {info['timer']} != 0:52")
                    if not info["chipHidden"]:
                        failures.append(f"{name}@{width}: target chip visible while waiting for input")
                elif name == "done":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden after done")
                    if "Made the Selected work links" not in info["primary"]:
                        failures.append(f"{name}@{width}: done reply missing")
                    if info["chipHidden"]:
                        failures.append(f"{name}@{width}: target chip hidden after done")
                    if "FDE" not in info["chipText"]:
                        failures.append(f"{name}@{width}: target chip label missing ({info['chipText']!r})")
                    if "Changed" in info["secondary"]:
                        failures.append(f"{name}@{width}: changed files shown for a read-only reply ({info['secondary']!r})")
                elif name == "done-changed":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden after done")
                    if "Changed 2 files (sky.css, extra.js)" not in info["secondary"]:
                        failures.append(f"{name}@{width}: changed summary missing ({info['secondary']!r})")
                    if "Preview refreshed" not in info["secondary"]:
                        failures.append(f"{name}@{width}: refresh note missing ({info['secondary']!r})")
                    if "extra.js" in info["primary"]:
                        failures.append(f"{name}@{width}: changed names leaked into primary reply")
                    if info["chipHidden"]:
                        failures.append(f"{name}@{width}: target chip hidden after changed done")
                elif name == "error":
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden on error")
                    if "waiting for your answer" not in info["primary"]:
                        failures.append(f"{name}@{width}: error text missing")
                    if not info["timerHidden"]:
                        failures.append(f"{name}@{width}: timer visible on error")
                    if info["retryHidden"]:
                        failures.append(f"{name}@{width}: retry hidden on error with command")
                    if info["retryAria"] != "Try again":
                        failures.append(f"{name}@{width}: retry missing aria-label ({info['retryAria']!r})")
                    if not info["warnHidden"]:
                        failures.append(f"{name}@{width}: warning visible on error")
                    if info["chipHidden"]:
                        failures.append(f"{name}@{width}: target chip hidden on error")
                    if "FDE" not in info["chipText"]:
                        failures.append(f"{name}@{width}: error chip label missing ({info['chipText']!r})")
                elif name == "error-no-command":
                    if not info["retryHidden"]:
                        failures.append(f"{name}@{width}: retry visible without a command")
                    if "Something went wrong" not in info["primary"]:
                        failures.append(f"{name}@{width}: error text missing ({info['primary']!r})")
                elif name == "error-no-target":
                    if info["chipHidden"]:
                        failures.append(f"{name}@{width}: fallback target chip hidden on no-agent error")
                    if info["chipText"] != "Choose agent":
                        failures.append(f"{name}@{width}: fallback chip label {info['chipText']!r} != 'Choose agent'")
                    if "choose which agent" not in (info["chipAria"] or "").lower():
                        failures.append(f"{name}@{width}: fallback chip aria-label missing ({info['chipAria']!r})")
                    if info["retryHidden"]:
                        failures.append(f"{name}@{width}: retry hidden on no-agent error")
                    if not info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button visible without target")
                elif name == "done-long":
                    if info["mode"] != "done":
                        failures.append(f"{name}@{width}: mode {info['mode']} != done")
                    if not info["primaryClamped"]:
                        failures.append(f"{name}@{width}: long reply not clamped")
                    if info["ternHidden"]:
                        failures.append(f"{name}@{width}: Tern button hidden after long done")

            # The needs_input state's Tern button must call /api/focus once per click.
            emit(next(s for s in states if s["name"] == "needs_input"))
            before = page.evaluate("() => window.__focusCalls || 0")
            page.locator("#ternBtn").click()
            page.wait_for_function("() => (window.__focusCalls || 0) > 0", timeout=3000)
            after = page.evaluate("() => window.__focusCalls || 0")
            if after != before + 1:
                failures.append(f"needs_input@{width}: /api/focus calls {before} -> {after}")
            page.wait_for_function(
                "() => !document.getElementById('toast').hidden && document.getElementById('toast').textContent.includes('Opened')",
                timeout=3000,
            )

            # With no routed agent, the chip opens the picker so a target can
            # be chosen, then Retry resends to it.
            no_target = next(s for s in states if s["name"] == "error-no-target")
            emit(no_target)
            page.locator("#targetChip").click()
            page.wait_for_selector("#picker:not([hidden])", timeout=2000)
            page.wait_for_function(
                "() => document.getElementById('pickerList').textContent.includes('No agents are reachable')",
                timeout=5000,
            )
            page.keyboard.press("Escape")
            page.wait_for_selector("#picker", state="hidden", timeout=2000)
            focus_id = page.evaluate("() => document.activeElement && document.activeElement.id")
            if focus_id != "targetChip":
                failures.append(f"error-no-target@{width}: focus not returned to chip ({focus_id!r})")

            # Retry on error must resend the failed command.
            error_state = next(s for s in states if s["name"] == "error")
            emit(error_state)
            before_cmds = page.evaluate("() => (window.__commandCalls || []).length")
            page.locator("#retryBtn").click()
            page.wait_for_function(
                "(n) => (window.__commandCalls || []).length > n", arg=before_cmds, timeout=3000,
            )
            sent = page.evaluate("() => { const c = window.__commandCalls; return c[c.length - 1]; }")
            if sent.get("text") != error_state["command"]:
                failures.append(f"error@{width}: retry sent {sent!r}")

            # Escape cancels the pre-send wait.
            for cancel_name in ("sending-waiting",):
                emit(next(s for s in states if s["name"] == cancel_name))
                before_cancels = page.evaluate("() => window.__cancelCalls || 0")
                page.keyboard.press("Escape")
                try:
                    page.wait_for_function(
                        "(n) => (window.__cancelCalls || 0) > n",
                        arg=before_cancels, timeout=3000,
                    )
                except Exception:
                    failures.append(f"{cancel_name}@{width}: Escape did not call /api/cancel")

            # Typebar: keyboard open/close, labels, focus return, submit & empty submit.
            emit(next(s for s in states if s["name"] == "idle"))
            page.locator("#typeBtn").click()
            page.wait_for_selector("#typebar:not([hidden])", timeout=2000)
            tb = page.evaluate("""() => ({
                expanded: document.getElementById('typeBtn').getAttribute('aria-expanded'),
                focus: document.activeElement && document.activeElement.id,
                label: ((document.querySelector('label[for="typeInput"]') || {}).textContent || '').trim(),
            })""")
            if tb["expanded"] != "true":
                failures.append(f"typebar@{width}: aria-expanded not true on open")
            if tb["focus"] != "typeInput":
                failures.append(f"typebar@{width}: input not focused on open ({tb['focus']!r})")
            if tb["label"] != "Change request":
                failures.append(f"typebar@{width}: input label missing ({tb['label']!r})")
            page.locator("#typeInput").fill("make the heading blue")
            page.screenshot(path=str(out / f"state-typebar-open-{width}.png"))
            tbox = page.evaluate("""() => {
                const r = document.getElementById('hud').getBoundingClientRect();
                return {
                    x: r.x, y: r.y, w: r.width, h: r.height,
                    overflow: document.documentElement.scrollWidth - window.innerWidth,
                };
            }""")
            vp = page.viewport_size
            if tbox["overflow"] > 0 or tbox["y"] + tbox["h"] > vp["height"] + 1:
                failures.append(f"typebar@{width}: HUD out of bounds with typebar open {tbox}")
            before_cmds = page.evaluate("() => (window.__commandCalls || []).length")
            page.locator("#typeInput").fill("")
            page.keyboard.press("Enter")
            page.wait_for_timeout(150)
            if page.evaluate("() => (window.__commandCalls || []).length") != before_cmds:
                failures.append(f"typebar@{width}: empty submit sent a command")
            page.locator("#typeInput").fill("make the heading blue")
            page.keyboard.press("Enter")
            page.wait_for_function(
                "(n) => (window.__commandCalls || []).length > n", arg=before_cmds, timeout=3000,
            )
            typed = page.evaluate("() => { const c = window.__commandCalls; return c[c.length - 1]; }")
            if typed.get("text") != "make the heading blue":
                failures.append(f"typebar@{width}: submitted {typed!r}")
            page.wait_for_selector("#typebar", state="hidden", timeout=2000)
            after_send = page.evaluate("""() => ({
                expanded: document.getElementById('typeBtn').getAttribute('aria-expanded'),
                focus: document.activeElement && document.activeElement.id,
                value: document.getElementById('typeInput').value,
            })""")
            if after_send["expanded"] != "false":
                failures.append(f"typebar@{width}: aria-expanded not reset after submit")
            if after_send["focus"] != "typeBtn":
                failures.append(f"typebar@{width}: focus not returned to type button ({after_send['focus']!r})")
            if after_send["value"] != "":
                failures.append(f"typebar@{width}: input not cleared after submit")
            page.locator("#typeBtn").click()
            page.wait_for_selector("#typebar:not([hidden])", timeout=2000)
            page.locator("#typeInput").fill("half typed")
            page.keyboard.press("Escape")
            page.wait_for_selector("#typebar", state="hidden", timeout=2000)
            after_esc = page.evaluate("""() => ({
                expanded: document.getElementById('typeBtn').getAttribute('aria-expanded'),
                focus: document.activeElement && document.activeElement.id,
            })""")
            if after_esc["expanded"] != "false" or after_esc["focus"] != "typeBtn":
                failures.append(f"typebar@{width}: Escape did not close and restore focus ({after_esc!r})")
            print("typebar", width, "ok")

        browser.close()

    print("console/page errors:", errors)
    if errors:
        failures.append(f"console errors: {errors[:3]}")
    if failures:
        print("FAILURES:", failures)
        return 1
    print("STATES CHECK OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
