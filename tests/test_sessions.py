#!/usr/bin/env python3
"""Tests for the per-session run-state mirror in /api/state.

A mono bound to a Tern agent session must show the working state whenever
that session is running (typed in Tern, another mono), not only while
its own request flow is active, so the backend mirrors each agent's state by
pane id and reads the phase word for working sessions.
"""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402
import tern  # noqa: E402


def make_app() -> server.TernVoice:
    app = server.TernVoice.__new__(server.TernVoice)
    app.lock = threading.RLock()
    app.clients_lock = threading.Lock()
    app.viewer_beats = {"v": 1e18}
    app.mono_flows = {}
    app.sessions = {}
    app._session_phases = {}
    # the mirror also reads bound mono refs from mono-list.json; these tests
    # exercise the live-pane rows only, never the machine's real list
    app._bound_refs = lambda: []
    app.state = {
        "mode": "idle", "site": {"url": ""},
        "target": None, "mono_id": "", "status": "", "updated_at": "",
    }
    return app


class SessionWatchTests(unittest.TestCase):
    def test_working_session_carries_phase_word(self):
        app = make_app()
        agents = [
            {"pane": 111, "state": "working", "title": "π MINE: work", "window": "w1"},
            {"pane": 222, "state": "idle", "title": "π OTHER: idle"},
        ]
        msgs = [
            {"role": "user", "text": "change it"},
            {"role": "assistant", "tools": [{"name": "write"}]},
        ]
        with mock.patch.object(tern, "list_agents", return_value=agents), \
             mock.patch.object(tern, "get_transcript", return_value=msgs) as gt:
            out = app.poll_sessions_once(now=100.0)
        self.assertEqual(out["111"]["state"], "working")
        self.assertEqual(out["111"]["status"], "Implementing…")
        self.assertEqual(out["222"]["state"], "idle")
        self.assertNotIn("status", out["222"])
        gt.assert_called_once()

    def test_phase_read_is_cached_then_refreshed(self):
        app = make_app()
        agents = [{"pane": 111, "state": "working", "title": "π MINE: work"}]
        msgs = [{"role": "assistant", "tools": [{"name": "read"}]}]
        with mock.patch.object(tern, "list_agents", return_value=agents), \
             mock.patch.object(tern, "get_transcript", return_value=msgs) as gt:
            app.poll_sessions_once(now=100.0)
            app.poll_sessions_once(now=100.5)
            self.assertEqual(gt.call_count, 1)
            self.assertEqual(app.sessions["111"]["status"], "Thinking…")
            # past SESSION_PHASE_TTL the transcript is read again
            app.poll_sessions_once(now=100.0 + app.SESSION_PHASE_TTL + 0.1)
            self.assertEqual(gt.call_count, 2)

    def test_transcript_failure_falls_back_to_working(self):
        app = make_app()
        agents = [{"pane": 111, "state": "working", "title": "π MINE: work"}]
        with mock.patch.object(tern, "list_agents", return_value=agents), \
             mock.patch.object(tern, "get_transcript", side_effect=RuntimeError("gone")):
            out = app.poll_sessions_once(now=100.0)
        self.assertEqual(out["111"]["status"], "Working…")

    def test_phase_cache_dropped_once_session_settles(self):
        app = make_app()
        working = [{"pane": 111, "state": "working", "title": "π MINE: work"}]
        idle = [{"pane": 111, "state": "idle", "title": "π MINE: work"}]
        msgs = [{"role": "assistant", "tools": [{"name": "edit"}]}]
        with mock.patch.object(tern, "list_agents", return_value=working), \
             mock.patch.object(tern, "get_transcript", return_value=msgs):
            app.poll_sessions_once(now=100.0)
        self.assertIn("111", app._session_phases)
        with mock.patch.object(tern, "list_agents", return_value=idle):
            out = app.poll_sessions_once(now=100.6)
        self.assertEqual(out["111"]["state"], "idle")
        self.assertNotIn("111", app._session_phases)

    def test_stale_working_without_busy_reads_idle(self):
        # omp's progress OSC can stay stuck after an abandoned turn: Tern
        # then reports "working" while the agent rests at its prompt
        # (busy=false). Only a busy row is really running a turn.
        app = make_app()
        agents = [
            {"pane": 111, "state": "working", "busy": False, "title": "π STUCK: work"},
            {"pane": 222, "state": "working", "busy": True, "title": "π LIVE: work"},
        ]
        with mock.patch.object(tern, "list_agents", return_value=agents), \
             mock.patch.object(tern, "get_transcript", return_value=[]) as gt:
            out = app.poll_sessions_once(now=100.0)
        self.assertEqual(out["111"]["state"], "idle")
        self.assertNotIn("status", out["111"])
        self.assertEqual(out["222"]["state"], "working")
        gt.assert_called_once()

    def test_agent_state_without_busy_field_keeps_tern_state(self):
        self.assertEqual(
            tern.agent_state({"state": "working"}), "working")
        self.assertEqual(
            tern.agent_state({"state": "working", "busy": False}), "idle")
        self.assertEqual(
            tern.agent_state({"state": "waiting_input", "busy": False}),
            "waiting_input")
        self.assertEqual(tern.agent_state(None), "")

    def test_snapshot_publishes_session_map(self):
        app = make_app()
        agents = [{"pane": 111, "state": "working", "title": "π MINE: work"}]
        with mock.patch.object(tern, "list_agents", return_value=agents), \
             mock.patch.object(tern, "get_transcript", return_value=[]):
            app.poll_sessions_once(now=100.0)
        snap = app.snapshot()
        self.assertEqual(snap["sessions"]["111"]["state"], "working")
        # a copy: mutating the snapshot must not touch the live mirror
        snap["sessions"]["111"]["state"] = "idle"
        self.assertEqual(app.sessions["111"]["state"], "working")


if __name__ == "__main__":
    unittest.main()
