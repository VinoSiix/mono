#!/usr/bin/env python3
"""Tests for viewer liveness: overlay heartbeats and SSE clients."""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402


def make_app() -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.config = {}
    app.lock = threading.RLock()
    app.clients = []
    app.viewer_beats = {}
    app.clients_lock = threading.Lock()
    app.flow_busy = False
    app._idle_gen = 0
    app._request_gen = 0
    app.state = {
        "mode": "idle",
        "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
        "target": None, "command": "", "reply": "", "error": "",
        "status": server.IDLE_STATUS, "activity": "", "changed": [], "elapsed": 0,
        "started_at": None, "reload_seq": 0, "version": "test", "updated_at": "",
    }
    events: list = []
    app.log = lambda event, **fields: events.append((event, fields))
    app.publish = lambda: None
    return app, events


class ViewerLivenessTests(unittest.TestCase):
    def test_beat_marks_viewer_fresh(self):
        app, _ = make_app()
        self.assertFalse(app.viewer_fresh())
        app.beat_viewer("mono-1")
        self.assertTrue(app.viewer_fresh())

    def test_stale_beat_is_not_fresh(self):
        app, _ = make_app()
        app.viewer_beats["mono-1"] = time.time() - (server.TernVoice.VIEWER_BEAT_TTL + 1)
        self.assertFalse(app.viewer_fresh())

    def test_beat_never_drives_request_state(self):
        # a viewer heartbeat only marks liveness; it must not start a flow
        # or change mode/status
        app, events = make_app()
        app.beat_viewer("mono-1")
        self.assertEqual(app.state["mode"], "idle")
        self.assertEqual(app.state["status"], server.IDLE_STATUS)
        self.assertFalse(app.flow_busy)
        self.assertEqual(events, [])

    def test_add_and_remove_client(self):
        app, _ = make_app()
        q = app.add_client()
        self.assertIn(q, app.clients)
        app.remove_client(q)
        self.assertNotIn(q, app.clients)
        # removing the same queue again is a no-op
        app.remove_client(q)


if __name__ == "__main__":
    unittest.main(verbosity=2)