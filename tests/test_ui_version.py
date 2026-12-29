#!/usr/bin/env python3
"""Unit tests for static UI fingerprinting and open-viewer reload signaling."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402


def make_ui(tmp: Path) -> Path:
    for name, body in {
        "index.html": "<html>v1</html>",
        "app.js": "console.log(1);",
        "style.css": "body{}",
        "favicon.svg": "<svg/>",
    }.items():
        (tmp / name).write_text(body)
    return tmp


def make_app(version: str = "v1") -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.lock = threading.RLock()
    app.clients = []
    app.viewer_beats = {}
    app.clients_lock = threading.Lock()
    events: list = []
    app.log = lambda event, **fields: events.append((event, fields))
    app.state = {
        "ui_version": version, "updated_at": "",
        "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
        "target": None,
    }
    return app, events


class UiVersionTests(unittest.TestCase):
    def test_stable_for_unchanged_files(self):
        with tempfile.TemporaryDirectory() as d:
            ui = make_ui(Path(d))
            first = server.ui_version(ui)
            self.assertEqual(first, server.ui_version(ui))
            self.assertEqual(len(first), 12)

    def test_changes_when_any_asset_changes(self):
        with tempfile.TemporaryDirectory() as d:
            ui = make_ui(Path(d))
            before = server.ui_version(ui)
            (ui / "style.css").write_text("body{color:red}")
            after_css = server.ui_version(ui)
            self.assertNotEqual(before, after_css)
            (ui / "app.js").write_text("console.log(2);")
            self.assertNotEqual(after_css, server.ui_version(ui))

    def test_unrelated_files_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            ui = make_ui(Path(d))
            before = server.ui_version(ui)
            (ui / "notes.txt").write_text("hello")
            self.assertEqual(before, server.ui_version(ui))

    def test_missing_files_still_fingerprint(self):
        with tempfile.TemporaryDirectory() as d:
            empty_dir = Path(d)
            empty = server.ui_version(empty_dir)
            self.assertEqual(len(empty), 12)
            (empty_dir / "app.js").write_text("x")
            self.assertNotEqual(empty, server.ui_version(empty_dir))


class WatchUiTests(unittest.TestCase):
    def test_watch_updates_state_and_publishes_only_on_change(self):
        app, events = make_app("v1")
        q = app.add_client()
        with mock.patch.object(server, "ui_version", return_value="v1"):
            self.assertFalse(app.watch_ui_once())
        self.assertTrue(q.empty())
        with mock.patch.object(server, "ui_version", return_value="v2"):
            self.assertTrue(app.watch_ui_once())
            self.assertFalse(app.watch_ui_once())
        self.assertEqual(app.state["ui_version"], "v2")
        self.assertEqual([name for name, _ in events], ["ui_version"])
        data = json.loads(q.get_nowait())
        self.assertEqual(data["ui_version"], "v2")
        self.assertTrue(q.empty())

    def test_publish_skips_serialization_without_clients(self):
        app, _ = make_app("v1")
        with mock.patch.object(app, "snapshot") as snap:
            app.update(ui_version="v9")
        snap.assert_not_called()
        self.assertEqual(app.state["ui_version"], "v9")
        q = app.add_client()
        with mock.patch.object(app, "snapshot", return_value={"ui_version": "v9"}) as snap:
            app.publish()
        snap.assert_called_once()
        self.assertEqual(json.loads(q.get_nowait())["ui_version"], "v9")

    def test_update_publishes_ui_version_to_clients(self):
        app, _ = make_app("v1")
        q = app.add_client()
        with mock.patch.object(server, "ui_version", return_value="v2"):
            app.watch_ui_once()
        self.assertEqual(json.loads(q.get_nowait())["ui_version"], "v2")


if __name__ == "__main__":
    unittest.main()
