#!/usr/bin/env python3
"""Tests for per-mono concurrent request flows.

Each mono gets its own flow slot (state["monos"][vid]) so one mono's ask
never queues behind a different mono's turn, while a second ask on the same
mono is still refused as busy. The typed flow keeps its single slot.
"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402


class FakeTimer:
    """Captures threading.Timer without firing it (idle holds are explicit)."""

    pending: list = []

    def __init__(self, delay, fn, args=()):
        self.delay, self.fn, self.args = delay, fn, args
        FakeTimer.pending.append(self)

    def start(self):
        pass

    def cancel(self):
        pass


class RecordThread(threading.Thread):
    """Thread stand-in: records target/args, never runs the worker."""

    started: list = []

    def start(self):
        RecordThread.started.append((self._target, self._args))


def make_app() -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.config = {"done_hold_ms": 9000, "error_hold_ms": 7000}
    app.lock = threading.RLock()
    app.clients = []
    app.viewer_beats = {}
    app.clients_lock = threading.Lock()
    app.flow_busy = False
    app.mono_flows = {}
    app._idle_gen = 0
    app._request_gen = 0
    app._history_entry_id = ""
    app.history = None
    app.history_seq = 0
    events: list = []
    app.state = {
        "mode": "idle",
        "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
        "target": None, "mono_id": "", "command": "",
        "reply": "", "error": "", "status": server.IDLE_STATUS, "activity": "",
        "changed": [], "elapsed": 0, "started_at": None, "reload_seq": 0,
        "hud_active": False, "version": "test", "updated_at": "",
    }
    app.log = lambda event, **fields: events.append((event, fields))
    return app, events


class MonoFlowConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.app, self.events = make_app()
        RecordThread.started = []
        FakeTimer.pending = []
        self.patches = [
            mock.patch.object(server.threading, "Thread", RecordThread),
            mock.patch.object(server.threading, "Timer", FakeTimer),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def start(self, vid: str, text: str, session: str = "100"):
        return self.app.start_request(text, source="mono",
                                      mono_session=session, mono_id=vid)

    def test_two_monos_run_at_the_same_time(self):
        self.assertEqual(self.start("aaa", "fix the header"), {"ok": True})
        self.assertEqual(self.start("bbb", "fix the footer"), {"ok": True})
        # the second ask on the SAME mono is still refused as busy
        self.assertEqual(self.start("aaa", "and the nav"),
                         {"ok": False, "error": "busy"})
        snap = self.app.snapshot()
        self.assertEqual(snap["monos"]["aaa"]["mode"], "sending")
        self.assertEqual(snap["monos"]["aaa"]["command"], "fix the header")
        self.assertEqual(snap["monos"]["bbb"]["mode"], "sending")
        self.assertEqual(snap["monos"]["bbb"]["command"], "fix the footer")
        # the shared typed flow is untouched and still free
        self.assertEqual(snap["mode"], "idle")
        self.assertFalse(self.app.flow_busy)
        self.assertEqual(len(RecordThread.started), 2)
        # ... and a typed request can also start meanwhile
        self.assertTrue(self.app.start_request("hello", source="typed")["ok"])
        self.assertEqual(self.app.state["mode"], "sending")

    def test_slot_outcome_stays_with_its_own_mono(self):
        self.start("aaa", "fix the header")
        self.start("bbb", "fix the footer")
        flow = self.app.mono_flows["aaa"]
        flow.state.update(mode="working", status="Applying…")
        run = server._FlowRun(flow, flow.gen)
        run.succeed("Header fixed.", 4, [])
        snap = self.app.snapshot()
        self.assertEqual(snap["monos"]["aaa"]["mode"], "done")
        self.assertEqual(snap["monos"]["aaa"]["reply"], "Header fixed.")
        self.assertEqual(snap["monos"]["bbb"]["mode"], "sending")
        self.assertEqual(snap["monos"]["bbb"].get("reply", ""), "")
        # the typed slot did not pick up the mono reply
        self.assertEqual(snap["mode"], "idle")
        self.assertEqual(snap["reply"], "")
        # after the done hold the slot settles to idle and drops the reply
        app_idle = FakeTimer.pending[-1]
        app_idle.fn(*app_idle.args)
        snap = self.app.snapshot()
        self.assertEqual(snap["monos"]["aaa"]["mode"], "idle")
        self.assertEqual(snap["monos"]["aaa"]["reply"], "")
        self.assertEqual(snap["monos"]["bbb"]["mode"], "sending")

    def test_cancel_only_stops_pre_send_mono_flows(self):
        self.start("aaa", "fix the header")
        self.start("bbb", "fix the footer")
        self.app.mono_flows["bbb"].state.update(mode="working")
        self.app.cancel_pending()
        snap = self.app.snapshot()
        self.assertEqual(snap["monos"]["aaa"]["mode"], "idle")
        self.assertTrue(self.app.mono_flows["aaa"].cancelled)
        self.assertFalse(self.app.mono_flows["aaa"].busy)
        self.assertEqual(snap["monos"]["bbb"]["mode"], "working")
        self.assertFalse(self.app.mono_flows["bbb"].cancelled)
        self.assertTrue(self.app.mono_flows["bbb"].busy)
        # a cancelled worker's late update must not resurrect the slot
        flow = self.app.mono_flows["aaa"]
        run = server._FlowRun(flow, 1)
        run.update(mode="working", status="Thinking…")
        self.assertEqual(self.app.snapshot()["monos"]["aaa"]["mode"], "idle")

    def test_force_now_supersedes_busy_flow_and_cancels_history(self):
        finished = []

        class StubHistory:
            def __init__(self):
                self.n = 0

            def start(self, command, source=""):
                self.n += 1
                return {"id": f"h{self.n}"}

            def finish(self, entry_id, status, **kw):
                finished.append((entry_id, status))
                return {"id": entry_id, "status": status}

        self.app.history = StubHistory()
        self.assertEqual(self.start("aaa", "first ask"), {"ok": True})
        flow = self.app.mono_flows["aaa"]
        old_gen = flow.gen
        old_run = server._FlowRun(flow, old_gen)
        res = self.app.start_request("second ask", source="mono", mono_id="aaa", force=True)
        self.assertEqual(res, {"ok": True})
        # the old worker is stale now, its history row is cancelled, and the
        # slot runs the quick-sent ask with force=True in its worker args
        self.assertTrue(old_run.stale())
        self.assertEqual(finished, [("h1", "cancelled")])
        self.assertEqual(flow.history_id, "h2")
        self.assertEqual(flow.state["command"], "second ask")
        self.assertEqual(flow.state["mode"], "sending")
        self.assertTrue(flow.busy)
        self.assertGreater(flow.gen, old_gen)
        self.assertEqual(RecordThread.started[-1][1][-1], True)
        # without force the same mono is still busy; another mono is free
        self.assertEqual(self.start("aaa", "third"), {"ok": False, "error": "busy"})
        self.assertEqual(self.start("bbb", "other"), {"ok": True})

    def test_failed_mono_flow_keeps_its_error_on_its_own_slot(self):
        self.start("aaa", "fix the header")
        flow = self.app.mono_flows["aaa"]
        flow.fail("Mono is not tied to a live Tern session.", flow.gen)
        snap = self.app.snapshot()
        self.assertEqual(snap["monos"]["aaa"]["mode"], "error")
        self.assertIn("not tied", snap["monos"]["aaa"]["error"])
        self.assertFalse(flow.busy)
        # the same mono can send again right away
        self.assertEqual(self.start("aaa", "try again"), {"ok": True})


if __name__ == "__main__":
    unittest.main()
