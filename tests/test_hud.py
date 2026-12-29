#!/usr/bin/env python3
"""Tests for overlay viewer heartbeats (hud_active) and SSE cleanup."""
from __future__ import annotations

import json
import queue
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402


class ImmediateTimer:
    def __init__(self, delay, fn, args=()):
        self.fn, self.args = fn, args

    def start(self):
        self.fn(*self.args)

    def cancel(self):
        pass


def make_app() -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.config = {"viewer_grace_s": 0}
    app.lock = threading.RLock()
    app.clients = []
    app.viewer_beats = {}
    app.clients_lock = threading.Lock()
    app.flow_busy = False
    app._viewer_gen = 0
    events: list = []
    app.state = {
        "mode": "idle",
        "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
        "target": None, "command": "", "reply": "", "error": "",
        "status": "", "activity": "", "changed": [], "elapsed": 0, "started_at": None,
        "reload_seq": 0, "hud_active": False,
        "version": "test", "updated_at": "",
    }
    app.log = lambda event, **fields: events.append((event, fields))
    return app, events


def latest(q) -> dict:
    """Newest queued state message (earlier ones are superseded frames)."""
    item = None
    while True:
        try:
            item = json.loads(q.get_nowait())
        except queue.Empty:
            return item


class ViewerBeatTests(unittest.TestCase):
    def test_beat_sets_hud_active_and_expires_after_ttl(self):
        app, _ = make_app()
        self.assertFalse(app.snapshot()["hud_active"])
        app.beat_viewer("overlay-1")
        self.assertTrue(app.snapshot()["hud_active"])
        with mock.patch.object(server.time, "time",
                               return_value=time.time() + app.VIEWER_BEAT_TTL + 1):
            self.assertFalse(app.snapshot()["hud_active"])
            self.assertEqual(app.viewer_beats, {})
        app.beat_viewer("overlay-1")
        self.assertTrue(app.snapshot()["hud_active"])

    def test_beats_reach_viewers_on_publish(self):
        app, _ = make_app()
        viewer = app.add_client()
        app.beat_viewer("overlay-1")
        app.update(reply="hello")
        payload = latest(viewer)
        self.assertTrue(payload["hud_active"])
        self.assertEqual(payload["reply"], "hello")

    def test_publish_skips_serializing_without_any_clients(self):
        app, _ = make_app()
        with mock.patch.object(server, "json") as fake_json:
            app.publish()
        fake_json.dumps.assert_not_called()

    def test_viewer_queue_is_bounded_and_drops_oldest(self):
        app, _ = make_app()
        viewer = app.add_client()
        for i in range(70):
            app.update(elapsed=i)
        # Drain: the newest values must survive rather than blocking publish.
        last = latest(viewer)
        self.assertIsNotNone(last)
        self.assertEqual(last["elapsed"], 69)
        with mock.patch.object(server.threading, "Timer", ImmediateTimer):
            app.remove_client(viewer)

    def test_sse_disconnect_removes_client(self):
        app, events = make_app()
        prev = server.SERVER
        server.SERVER = app
        httpd = server.Server(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        ).start()
        s = socket.create_connection(("127.0.0.1", port), timeout=3)
        try:
            with mock.patch.object(server.threading, "Timer", ImmediateTimer):
                s.sendall(b"GET /api/events HTTP/1.1\r\nHost: x\r\n\r\n")
                buf = b""
                while b"data:" not in buf:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                self.assertIn(b"data:", buf)
                self.assertEqual(len(app.clients), 1)
                s.close()
                # The stream thread notices the closed socket on its next
                # write, then remove_client drops the client.
                deadline = time.time() + 3.0
                while time.time() < deadline and app.clients:
                    time.sleep(0.05)
            self.assertEqual(len(app.clients), 0)
        finally:
            s.close()
            deadline = time.time() + 3.0
            while time.time() < deadline and app.clients:
                time.sleep(0.05)
            httpd.shutdown()
            httpd.server_close()
            server.SERVER = prev


if __name__ == "__main__":
    unittest.main(verbosity=2)
