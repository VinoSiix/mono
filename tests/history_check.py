#!/usr/bin/env python3
"""Headless check for the HUD recent-changes panel (history + retry + clear).

Read-only against the backend: fakes the state/SSE/history transport in the
page so entries and outcomes are deterministic, then exercises the panel at
wide and narrow viewports and saves screenshots.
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

from panel_probe import check_panel_opaque

FAKE_TRANSPORT = r"""
(() => {
  class FakeEvents {
    constructor(url) { this.url = url; this.onopen = null; this.onmessage = null; this.onerror = null; window.__es = this; }
    close() {}
    emit(data) { if (this.onmessage) this.onmessage({ data: JSON.stringify(data) }); }
  }
  window.EventSource = FakeEvents;
  window.__commandCalls = [];
  window.__clearCalls = 0;
  window.__commandReply = { ok: true };
  window.__undoCalls = [];
  window.__undoReply = { ok: true };
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = String((input && input.url) || input);
    const json = (obj, status) => Promise.resolve(new Response(JSON.stringify(obj), {
      status: status || 200, headers: { "Content-Type": "application/json" },
    }));
    if (url === "/api/state") return json(window.__fakeState);
    if (url === "/api/history") return json(window.__history);
    if (url === "/api/history/clear") {
      window.__clearCalls += 1;
      window.__history = { seq: (window.__history.seq || 0) + 1, entries: [] };
      return json({ ok: true });
    }
    if (url === "/api/command") {
      let body = {};
      try { body = JSON.parse((init && init.body) || "{}"); } catch {}
      window.__commandCalls.push(body);
      const reply = window.__commandReply || { ok: true };
      return json(reply, reply.ok ? 200 : 409);
    }
    if (url === "/api/undo") {
      let body = {};
      try { body = JSON.parse((init && init.body) || "{}"); } catch {}
      window.__undoCalls.push(body);
      const reply = window.__undoReply || { ok: true };
      return json(reply, reply.ok ? 200 : 409);
    }
    if (url === "/api/agents") return json({ ok: true, agents: window.__agents || [] });
    if (url === "/api/target") return json({ ok: true });
    if (url === "/api/focus" || url === "/api/listen" || url === "/api/cancel") return json({ ok: true });
    return realFetch(input, init);
  };
})();
"""

SITE = "http://127.0.0.1:4181/sky.html"


def api_state() -> dict:
    with urlopen(f"{BACKEND}/api/state", timeout=3) as resp:
        return json.loads(resp.read().decode())


def base_state() -> dict:
    s = copy.deepcopy(api_state())
    # deterministic fixture: the panel check does not test the live site
    # iframe (which may block framing via CSP) or the live target label.
    site = {"url": "about:blank", "title": "Test site", "project": "demo-site",
            "reachable": True, "cwd": ""}
    target = {
        "pane": 1, "title": "FDE", "label": "FDE", "project": "demo-site",
        "cwd": "", "state": "idle", "pinned": False, "sticky": True, "window": "",
    }
    s.update(
        mode="idle", activity="",
        command="", reply="", error="", status="", elapsed=0,
        started_at=None, site=site, target=target,
        history_seq=4, ui_version="check", reload_seq=0, hud_active=False,
    )
    return s


def entries() -> list[dict]:
    return [
        {
            "id": "e1", "ts": "2026-12-25T13:40:00+00:00",
            "command": "Make the Selected work links underlined",
            "source": "typed", "status": "done", "site": SITE, "target": "FDE",
            "elapsed": 42, "reply": "Made the links underlined.", "error": "",
            "changed": ["sky.css"],
        },
        {
            "id": "e2", "ts": "2026-12-25T13:35:00+00:00",
            "command": "Make the hero heading much bigger and add more padding around the cards",
            "source": "typed", "status": "error", "site": SITE, "target": "FDE",
            "elapsed": 3, "reply": "",
            "error": "Can't reach http://127.0.0.1:4181/sky.html — is its dev server running?",
        },
        {
            "id": "e3", "ts": "2026-12-25T13:36:00+00:00",
            "command": "Change the footer background to soft cream",
            "source": "typed", "status": "running", "site": SITE, "target": "FDE",
            "elapsed": 0, "reply": "", "error": "",
        },
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"{BACKEND}/")
    ap.add_argument("--out", default="tests/shots/history")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    failures: list[str] = []

    state = base_state()
    hist = {"seq": 4, "entries": entries()}
    agents = [{
        "pane": 1, "title": "FDE: test", "label": "FDE", "cwd": "/home",
        "state": "idle", "score": 120, "routable": True, "current": True,
        "pinned": False, "sticky": True,
    }]

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/brave", headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(
            "window.__fakeState = " + json.dumps(state, ensure_ascii=False) + ";\n"
            + "window.__history = " + json.dumps(hist, ensure_ascii=False) + ";\n"
            + "window.__agents = " + json.dumps(agents, ensure_ascii=False) + ";\n"
            + FAKE_TRANSPORT
        )
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_function("() => document.getElementById('hud').dataset.ready === '1'", timeout=15000)
        page.wait_for_timeout(400)

        btn = page.locator("#historyBtn")
        if not btn.is_visible():
            failures.append("history button is not visible")
        if btn.get_attribute("aria-expanded") != "false":
            failures.append("history aria-expanded not false initially")
        if btn.get_attribute("aria-haspopup") != "dialog":
            failures.append("history button missing aria-haspopup=dialog")
        if btn.get_attribute("aria-controls") != "history":
            failures.append("history button missing aria-controls=history")
        page.screenshot(path=str(out / "01-idle-1440.png"))

        def panel_box() -> dict:
            return page.evaluate("""() => {
                const r = document.getElementById('history').getBoundingClientRect();
                return {
                    x: r.x, y: r.y, w: r.width, h: r.height, bottom: r.y + r.height,
                    hidden: document.getElementById('history').hidden,
                    overflow: document.documentElement.scrollWidth - window.innerWidth,
                };
            }""")

        # Open the panel: entries, statuses, error text, retry buttons, bounds.
        btn.click()
        page.wait_for_selector("#history:not([hidden])", timeout=3000)
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.wait_for_timeout(200)
        if btn.get_attribute("aria-expanded") != "true":
            failures.append("aria-expanded not true while history open")
        items = page.evaluate("""() => Array.from(document.querySelectorAll('#historyList .history-item')).map((li) => ({
            id: li.dataset.historyId,
            status: (li.querySelector('.history-status') || {}).textContent || '',
            command: (li.querySelector('.history-command') || {}).textContent || '',
            changed: (li.querySelector('.history-changed') || {}).textContent || '',
            error: (li.querySelector('.history-error') || {}).textContent || '',
            retry: !!li.querySelector('.history-retry'),
            retryAria: li.querySelector('.history-retry') ? li.querySelector('.history-retry').getAttribute('aria-label') : '',
            target: (li.querySelector('.history-target') || {}).textContent || '',
            hasTime: /^\\d{2}:\\d{2}$/.test((li.querySelector('.history-time') || {}).textContent || ''),
        }))""")
        if [i["id"] for i in items] != ["e1", "e2", "e3"]:
            failures.append(f"history order/ids wrong: {[i['id'] for i in items]}")
        if [i["status"] for i in items] != ["Done", "Failed", "Working"]:
            failures.append(f"history statuses wrong: {[i['status'] for i in items]}")
        if [i["retry"] for i in items] != [True, True, False]:
            failures.append(f"retry buttons wrong: {[i['retry'] for i in items]}")
        if "underlined" not in items[0]["command"]:
            failures.append("done entry command missing")
        if items[0]["changed"] != "Changed sky.css":
            failures.append(f"changed files summary wrong: {items[0]['changed']!r}")
        if any(i["changed"] for i in items[1:]):
            failures.append(f"changed summary shown on non-done entry: {[i['changed'] for i in items[1:]]}")
        if "Can't reach" not in items[1]["error"]:
            failures.append(f"error text missing: {items[1]['error']!r}")
        if not all(i["hasTime"] for i in items):
            failures.append("history time missing on an entry")
        if any(i["target"] != "FDE" for i in items):
            failures.append("history target label missing")
        if not items[0]["retryAria"].startswith("Retry: Make the Selected work links"):
            failures.append(f"retry aria-label wrong: {items[0]['retryAria']!r}")
        box = panel_box()
        if box["hidden"] or box["x"] < -1 or box["x"] + box["w"] > 1441 or box["y"] < -1:
            failures.append(f"history panel out of viewport at 1440: {box}")
        if box["overflow"] > 0:
            failures.append(f"overflow with history open: {box['overflow']}")
        focused = page.evaluate("() => ({cls: document.activeElement && document.activeElement.className, id: document.activeElement && document.activeElement.id})")
        if "history-retry" not in str(focused.get("cls")):
            failures.append(f"initial focus not on first retry button: {focused}")
        page.screenshot(path=str(out / "02-history-1440.png"))
        probe_err = check_panel_opaque(page, "#history", "history panel")
        if probe_err:
            failures.append(probe_err)
        print("open:", len(items), "entries, statuses", [i["status"] for i in items])

        # Retry on the failed entry resends the exact command, closes the panel, restores focus.
        page.locator('.history-item[data-history-id="e2"] .history-retry').click()
        page.wait_for_function("() => (window.__commandCalls || []).length === 1", timeout=3000)
        sent = page.evaluate("() => window.__commandCalls[0]")
        if sent.get("text") != hist["entries"][1]["command"]:
            failures.append(f"retry sent wrong command: {sent!r}")
        page.wait_for_selector("#history", state="hidden", timeout=2000)
        if btn.get_attribute("aria-expanded") != "false":
            failures.append("aria-expanded not reset after retry")
        focus_after = page.evaluate("() => document.activeElement && document.activeElement.id")
        if focus_after != "historyBtn":
            failures.append(f"focus not returned to history button after retry ({focus_after!r})")
        page.screenshot(path=str(out / "03-after-retry-1440.png"))

        # Retry while busy: toast explains, panel stays open.
        page.evaluate("() => { window.__commandReply = { ok: false, error: 'busy' }; }")
        btn.click()
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.wait_for_timeout(150)
        page.locator('.history-item[data-history-id="e1"] .history-retry').click()
        page.wait_for_function(
            "() => !document.getElementById('toast').hidden && document.getElementById('toast').textContent.includes('Already working')",
            timeout=3000,
        )
        if not page.locator("#history").is_visible():
            failures.append("history panel closed after a busy retry")
        page.evaluate("() => { window.__commandReply = { ok: true }; }")
        page.keyboard.press("Escape")
        page.wait_for_selector("#history", state="hidden", timeout=2000)
        if page.evaluate("() => document.activeElement && document.activeElement.id") != "historyBtn":
            failures.append("Esc did not return focus to the history button")

        # Undo: newest done entry can be undone; already-undone entry shows badge.
        undo_entries = copy.deepcopy(hist["entries"])
        undo_entries[0]["can_undo"] = True
        undo_entries[1]["undone"] = True
        undo_state = copy.deepcopy(state)
        undo_state["history_seq"] = 5
        page.evaluate("""({s, h}) => {
            window.__fakeState = s;
            window.__history = h;
            window.__es.emit(s);
        }""", {"s": undo_state, "h": {"seq": 5, "entries": undo_entries}})
        page.wait_for_timeout(150)
        btn.click()
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.wait_for_timeout(200)
        undo_info = page.evaluate("""() => {
            const e1 = document.querySelector('.history-item[data-history-id="e1"]');
            const e2 = document.querySelector('.history-item[data-history-id="e2"]');
            const e3 = document.querySelector('.history-item[data-history-id="e3"]');
            const u1 = e1 && e1.querySelector('.history-undo');
            const undone = e2 && e2.querySelector('.history-undone');
            return {
                e1Undo: !!u1,
                e2Undo: !!(e2 && e2.querySelector('.history-undo')),
                e3Undo: !!(e3 && e3.querySelector('.history-undo')),
                undoAria: u1 ? u1.getAttribute('aria-label') : '',
                undone: undone ? undone.textContent : '',
                firstFocus: document.activeElement && document.activeElement.className,
            };
        }""")
        if not undo_info["e1Undo"]:
            failures.append("undo button missing on undoable entry")
        if undo_info["e2Undo"] or undo_info["e3Undo"]:
            failures.append(f"undo shown on wrong entries: {undo_info}")
        if not undo_info["undoAria"].startswith("Undo: Make the Selected work links"):
            failures.append(f"undo aria-label wrong: {undo_info['undoAria']!r}")
        if undo_info["undone"] != "Undone":
            failures.append(f"undone badge missing: {undo_info!r}")
        if "history-undo" not in str(undo_info["firstFocus"]):
            failures.append(f"initial focus not on undo action: {undo_info['firstFocus']!r}")
        box = panel_box()
        if box["overflow"] > 0:
            failures.append(f"overflow with undo button: {box['overflow']}")
        page.screenshot(path=str(out / "02b-undo-1440.png"))
        # Busy undo keeps the panel open with a toast.
        page.evaluate("() => { window.__undoReply = { ok: false, error: 'busy' }; }")
        page.locator('.history-item[data-history-id="e1"] .history-undo').click()
        page.wait_for_function("() => (window.__undoCalls || []).length === 1", timeout=3000)
        page.wait_for_function(
            "() => !document.getElementById('toast').hidden && document.getElementById('toast').textContent.includes('Already working')",
            timeout=3000,
        )
        if not page.locator("#history").is_visible():
            failures.append("history panel closed after busy undo")
        # Successful undo posts the entry id, closes, and returns focus.
        page.evaluate("() => { window.__undoReply = { ok: true }; }")
        page.locator('.history-item[data-history-id="e1"] .history-undo').click()
        page.wait_for_function("() => (window.__undoCalls || []).length === 2", timeout=3000)
        undo_sent = page.evaluate("() => window.__undoCalls[1]")
        if undo_sent.get("id") != "e1":
            failures.append(f"undo posted wrong id: {undo_sent!r}")
        page.wait_for_selector("#history", state="hidden", timeout=2000)
        if btn.get_attribute("aria-expanded") != "false":
            failures.append("aria-expanded not reset after undo")
        if page.evaluate("() => document.activeElement && document.activeElement.id") != "historyBtn":
            failures.append("focus not returned to history button after undo")
        print("undo ok")

        # Outside click on the site (backdrop) dismisses the panel.
        btn.click()
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.mouse.click(720, 780)
        page.wait_for_selector("#history", state="hidden", timeout=2000)
        backdrop_hidden = page.evaluate("() => document.getElementById('panelBackdrop').hidden")
        if not backdrop_hidden:
            failures.append("backdrop left visible after outside click")

        # Mutual exclusion: opening the picker closes history and vice versa.
        btn.click()
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.locator("#targetChip").click()
        page.wait_for_selector("#picker:not([hidden])", timeout=3000)
        if page.locator("#history").is_visible():
            failures.append("history stayed open when target picker opened")
        page.locator("#historyBtn").click()
        page.wait_for_selector("#history:not([hidden])", timeout=3000)
        if page.locator("#picker").is_visible():
            failures.append("picker stayed open when history opened")
        page.keyboard.press("Escape")
        page.wait_for_selector("#history", state="hidden", timeout=2000)

        # Live refresh while the panel is open when history_seq advances.
        live_state = copy.deepcopy(state)
        live_state["history_seq"] = 6
        updated = copy.deepcopy(hist["entries"])
        updated[2]["status"] = "done"
        updated[2]["reply"] = "Changed the footer background."
        updated[2]["elapsed"] = 11
        updated[2]["changed"] = ["styles/footer.css", "index.html"]
        page.evaluate("""({s, h}) => {
            window.__fakeState = s;
            window.__history = h;
            window.__es.emit(s);
        }""", {"s": live_state, "h": {"seq": 6, "entries": updated}})
        page.wait_for_timeout(200)
        btn.click()
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.wait_for_timeout(150)
        page.locator('.history-item[data-history-id="e3"] .history-retry').wait_for(timeout=3000)
        status3 = page.locator('.history-item[data-history-id="e3"] .history-status').text_content()
        if status3 != "Done":
            failures.append(f"running entry did not update to Done: {status3!r}")
        changed3 = page.locator('.history-item[data-history-id="e3"] .history-changed').text_content()
        if changed3 != "Changed 2 files (footer.css, index.html)":
            failures.append(f"live changed summary wrong: {changed3!r}")
        page.evaluate("""({h}) => {
            window.__history = h;
            window.__fakeState = Object.assign({}, window.__fakeState, { history_seq: 7 });
            window.__es.emit(window.__fakeState);
        }""", {"h": {"seq": 7, "entries": updated[:1] + updated[2:]}})
        live_state["history_seq"] = 7
        page.wait_for_timeout(400)
        if page.locator("#historyList .history-item").count() != 2:
            failures.append("open history panel did not refresh on history_seq change")
        print("live refresh ok")

        # Clear history: empties the list and shows the empty hint.
        page.locator("#historyClear").click()
        page.wait_for_function("() => window.__clearCalls === 1", timeout=3000)
        page.wait_for_selector("#historyList .history-empty", timeout=3000)
        if page.locator("#historyClear").is_visible():
            failures.append("clear button visible with empty history")
        page.screenshot(path=str(out / "04-empty-1440.png"))

        # Narrow viewport with many long entries: fits, scrolls, no overflow.
        many = []
        for i in range(9):
            many.append({
                "id": f"m{i}", "ts": f"2026-12-25T13:{10 + i}:00+00:00",
                "command": ("Make the Selected work cards a little larger with more breathing room "
                            "and keep every heading readable on a narrow phone screen") + f" #{i}",
                "source": "typed",
                "status": "cancelled" if i == 8 else ("error" if i % 3 == 1 else "done"),
                "site": SITE, "target": "FDE", "elapsed": 20 + i,
                "reply": "Updated." if i % 3 != 1 else "",
                "error": "The agent is still waiting for your answer first." if i % 3 == 1 else "",
                "changed": ["sky.css", "extra.js"] if i in (0, 3) else [],
                "can_undo": i == 0,
                "undone": i == 2,
            })
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(200)
        page.evaluate("""({s, h}) => {
            window.__fakeState = s;
            window.__history = h;
            window.__es.emit(s);
        }""", {"s": dict(live_state, history_seq=8), "h": {"seq": 8, "entries": many}})
        page.wait_for_timeout(150)
        page.locator("#historyClose").click()
        page.wait_for_selector("#history", state="hidden", timeout=2000)
        btn.click()
        page.wait_for_selector("#historyList .history-item", timeout=3000)
        page.wait_for_timeout(250)
        box = panel_box()
        if box["x"] < -1 or box["x"] + box["w"] > 391 or box["y"] < -1:
            failures.append(f"history panel out of viewport at 390: {box}")
        if box["bottom"] > 845:
            failures.append(f"history panel past viewport bottom at 390: {box}")
        if box["overflow"] > 0:
            failures.append(f"horizontal overflow at 390 with history open: {box['overflow']}")
        hud = page.evaluate("() => { const r = document.getElementById('hud').getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height,bottom:r.y+r.height}; }")
        if hud["x"] < -1 or hud["x"] + hud["w"] > 391 or hud["bottom"] > 845:
            failures.append(f"HUD out of bounds at 390 with history open: {hud}")
        scrollable = page.evaluate("() => { const l = document.getElementById('historyList'); return {sh: l.scrollHeight, ch: l.clientHeight}; }")
        if scrollable["sh"] <= scrollable["ch"]:
            failures.append(f"history list is not scrollable with many entries: {scrollable}")
        if not page.locator('.history-item[data-history-id="m0"] .history-undo').is_visible():
            failures.append("undo button not visible on newest entry at 390")
        if page.locator('.history-item[data-history-id="m2"] .history-undone').count() != 1:
            failures.append("undone badge missing at 390")
        if page.locator('.history-item[data-history-id="m0"] .history-changed').text_content() != "Changed 2 files (sky.css, extra.js)":
            failures.append("changed summary missing at 390")
        if page.locator('.history-item[data-history-id="m1"] .history-changed').count() != 0:
            failures.append("changed summary shown on failed entry at 390")
        if page.locator('.history-item[data-history-id="m8"] .history-status').text_content() != "Cancelled":
            failures.append("cancelled entry badge missing at 390")
        if page.locator('.history-item[data-history-id="m8"] .history-error').count() != 0:
            failures.append("cancelled entry showed an error line")
        if not page.locator('.history-item[data-history-id="m8"] .history-retry').is_visible():
            failures.append("cancelled entry missing Retry at 390")
        page.screenshot(path=str(out / "05-history-many-390.png"))
        print("390 bounds ok:", box)

        # Empty state at 390.
        page.locator("#historyClear").click()
        page.wait_for_selector("#historyList .history-empty", timeout=3000)
        page.wait_for_timeout(200)
        box = panel_box()
        if box["x"] < -1 or box["x"] + box["w"] > 391 or box["bottom"] > 845:
            failures.append(f"empty history panel out of bounds at 390: {box}")
        page.screenshot(path=str(out / "06-empty-390.png"))
        page.keyboard.press("Escape")
        page.wait_for_selector("#history", state="hidden", timeout=2000)

        browser.close()

    print("console/page errors:", errors)
    if errors:
        failures.append(f"console errors: {errors[:3]}")
    if failures:
        print("FAILURES:", failures)
        return 1
    print("HISTORY CHECK OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
