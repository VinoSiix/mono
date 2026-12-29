#!/usr/bin/env python3
"""Unit tests for event logging and its stderr fallback."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402


def make_app() -> server.TernVoice:
    app = server.TernVoice.__new__(server.TernVoice)
    app.log_lock = server.threading.Lock()
    return app


class LogTests(unittest.TestCase):
    def test_writes_jsonl_to_events_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "events.log"
            app = make_app()
            stderr = io.StringIO()
            with mock.patch.object(server, "EVENTS_LOG", log), contextlib.redirect_stderr(stderr):
                app.log("probe", pane=111)
            self.assertEqual(stderr.getvalue(), "")
            rec = json.loads(log.read_text().strip())
            self.assertEqual(rec["event"], "probe")
            self.assertEqual(rec["pane"], 111)
            self.assertIn("ts", rec)

    def test_stderr_fallback_when_write_fails(self):
        with tempfile.TemporaryDirectory() as d:
            blocked = Path(d) / "events.log"
            blocked.mkdir()  # open("a") on a directory fails
            app = make_app()
            stderr = io.StringIO()
            with mock.patch.object(server, "EVENTS_LOG", blocked), contextlib.redirect_stderr(stderr):
                app.log("probe", pane=222)
            out = stderr.getvalue()
            self.assertIn("events log write failed", out)
            self.assertIn('"event": "probe"', out)
            self.assertIn('"pane": 222', out)

    def test_parent_mkdir_failure_falls_back_to_stderr(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "not-a-dir"
            blocker.write_text("x")
            app = make_app()
            stderr = io.StringIO()
            with mock.patch.object(server, "EVENTS_LOG", blocker / "events.log"), \
                    contextlib.redirect_stderr(stderr):
                app.log("blocked")
            self.assertIn("blocked", stderr.getvalue())

    def test_unserializable_field_is_coerced_not_lost(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "events.log"
            app = make_app()
            with mock.patch.object(server, "EVENTS_LOG", log):
                app.log("weird", obj=object())
            rec = json.loads(log.read_text().strip())
            self.assertEqual(rec["event"], "weird")
            self.assertIsInstance(rec["obj"], str)

    def test_rotation_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "events.log"
            log.write_text("x" * 2_000_001)
            app = make_app()
            with mock.patch.object(server, "EVENTS_LOG", log):
                app.log("after_rotate")
            self.assertTrue((Path(d) / "events.log.1").exists())
            self.assertEqual(json.loads(log.read_text().strip())["event"], "after_rotate")


if __name__ == "__main__":
    unittest.main(verbosity=2)
