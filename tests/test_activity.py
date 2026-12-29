#!/usr/bin/env python3
"""Unit tests for live tool-activity summaries and Tern focus."""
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


class ActivityTests(unittest.TestCase):
    def test_latest_tool_title_in_current_turn(self):
        msgs = [
            {"role": "user", "text": "old request"},
            {"role": "assistant", "tools": [{"name": "edit", "title": "Old edit"}]},
            {"role": "user", "text": "new request"},
            {"role": "assistant", "tools": [
                {"name": "read", "title": "Reading sky.html"},
                {"name": "eval", "title": "Verifying smoother hover transition"},
            ]},
        ]
        self.assertEqual(tern.latest_activity(msgs), "Verifying smoother hover transition")

    def test_previous_turn_is_ignored(self):
        msgs = [
            {"role": "user", "text": "old request"},
            {"role": "assistant", "tools": [{"name": "edit", "title": "Old edit"}]},
            {"role": "user", "text": "new request"},
        ]
        self.assertEqual(tern.latest_activity(msgs), "")

    def test_phase_does_not_rewind_to_think_after_edits(self):
        # a verifying read/grep after the change is not the agent starting over
        msgs = [
            {"role": "user", "text": "make it blue"},
            {"role": "assistant", "tools": [{"name": "read"}]},
            {"role": "assistant", "tools": [{"name": "edit"}]},
            {"role": "assistant", "tools": [{"name": "read"}]},
            {"role": "assistant", "tools": [{"name": "grep"}]},
        ]
        self.assertEqual(tern.latest_phase(msgs), "implement")

    def test_phase_newest_action_wins(self):
        msgs = [
            {"role": "user", "text": "make it blue"},
            {"role": "assistant", "tools": [{"name": "edit"}]},
            {"role": "assistant", "tools": [{"name": "bash"}]},
            {"role": "assistant", "tools": [{"name": "read"}]},
        ]
        self.assertEqual(tern.latest_phase(msgs), "apply")

    def test_phase_reads_only_is_think_and_old_turn_ignored(self):
        msgs = [
            {"role": "user", "text": "old"},
            {"role": "assistant", "tools": [{"name": "bash"}]},
            {"role": "user", "text": "new"},
            {"role": "assistant", "tools": [{"name": "read"}]},
        ]
        self.assertEqual(tern.latest_phase(msgs), "think")
        self.assertEqual(tern.latest_phase([{"role": "user", "text": "new"}]), "")

    def test_maps_known_tool_names_without_title(self):
        cases = {
            "edit": "Editing files…",
            "write": "Editing files…",
            "read": "Reading files…",
            "grep": "Searching files…",
            "bash": "Running a command…",
            "eval": "Running code…",
            "mystery": "Using mystery…",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(tern.tool_activity({"name": name}), expected)

    def test_flattens_and_truncates_title(self):
        long = "  •\n Updating   the   hero \t heading " + "x" * 120
        out = tern.tool_activity({"name": "edit", "title": long})
        self.assertTrue(out.startswith("Updating the hero heading xxx"))
        self.assertLessEqual(len(out), 80)
        self.assertTrue(out.endswith("…"))
        self.assertEqual(out.count("  "), 0)

    def test_real_transcript_shape_uses_name_and_target(self):
        # What Tern's transcript really returns: generic title, detail in target.
        cases = [
            ({"name": "edit", "title": "Edit", "target": "dev/Projects/demo-site/sky.css:581"},
             "Editing sky.css"),
            ({"name": "read", "title": "Read", "target": "/tmp/sky-mobile-reorg.png"},
             "Reading sky-mobile-reorg.png"),
            ({"name": "bash", "title": "Bash", "target": "Screenshotting fixed mobile hero"},
             "Running: Screenshotting fixed mobile hero"),
            ({"name": "read", "title": "Read", "target": "sky.css, sky.html"},
             "Reading sky.css, sky.html"),
            ({"name": "ast_edit", "title": "AST edit", "target": "~/a/b/page.ts:10-20"},
             "Editing page.ts"),
            ({"name": "edit", "title": "Edit", "target": "one.css, two.css, three.css, four.css"},
             "Editing one.css, two.css, three.css +1"),
        ]
        for tool, expected in cases:
            with self.subTest(tool=tool):
                self.assertEqual(tern.tool_activity(tool), expected)

    def test_generic_title_without_target_uses_default_label(self):
        self.assertEqual(tern.tool_activity({"name": "edit", "title": "Edit"}), "Editing files…")
        self.assertEqual(tern.tool_activity({"name": "bash", "title": "Bash", "target": "  "}),
                         "Running a command…")
        self.assertEqual(tern.tool_activity({"name": "grep", "title": "Grep"}), "Searching files…")

    def test_descriptive_title_still_wins_over_target(self):
        tool = {"name": "edit", "title": "Verifying smoother hover transition", "target": "sky.css"}
        self.assertEqual(tern.tool_activity(tool), "Verifying smoother hover transition")

    def test_long_target_truncated_and_whitespace_flattened(self):
        tool = {"name": "bash", "title": "Bash",
                "target": "  •\n Running   a   long \t verification script " + "y" * 120}
        out = tern.tool_activity(tool)
        self.assertTrue(out.startswith("Running: • Running a long verification script") or
                        out.startswith("Running: Running a long verification script"))
        self.assertLessEqual(len(out), 80)
        self.assertTrue(out.endswith("…"))
        self.assertEqual(out.count("  "), 0)

    def test_file_target_without_basename_falls_back(self):
        self.assertEqual(tern.tool_activity({"name": "edit", "title": "Edit", "target": "/"}),
                         "Editing files…")
        self.assertEqual(tern.tool_activity({"name": "edit", "title": "Edit", "target": "  ,  "}),
                         "Editing files…")

    def test_latest_activity_skips_later_tool_free_messages(self):
        msgs = [
            {"role": "user", "text": "reorganize it on mobile"},
            {"role": "assistant", "tools": [{"name": "edit", "title": "Edit",
                                              "target": "sky.css:581"}]},
            {"role": "assistant", "tools": [{"name": "bash", "title": "Bash",
                                              "target": "Screenshotting fixed mobile hero"}]},
            {"role": "assistant", "text": "Done", "tools": []},
        ]
        self.assertEqual(tern.latest_activity(msgs),
                         "Running: Screenshotting fixed mobile hero")

    def test_empty_and_malformed_inputs(self):
        self.assertEqual(tern.latest_activity([]), "")
        self.assertEqual(tern.latest_activity(None), "")
        self.assertEqual(tern.latest_activity([None, "x", {"role": "assistant"}, {"role": "assistant", "tools": "nope"}]), "")
        self.assertEqual(tern.tool_activity(None), "")
        self.assertEqual(tern.tool_activity({"title": "   "}), "")
        # Non-string target must not crash or invent detail.
        self.assertEqual(tern.tool_activity({"name": "edit", "title": "Edit", "target": ["sky.css"]}),
                         "Editing files…")


class WorkingLoopTests(unittest.TestCase):
    def test_working_loop_publishes_live_activity(self):
        app = server.TernVoice.__new__(server.TernVoice)
        app.config = {"prompt_template": "{command}", "error_hold_ms": 0, "done_hold_ms": 0}
        app.lock = threading.RLock()
        app.log_lock = threading.Lock()
        app.clients = []
        app.clients_lock = threading.Lock()
        app.flow_busy = True
        app._idle_gen = 0
        app._site_user_locked = False
        app.state = {
            "mode": "sending",
            "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
            "target": None, "command": "make it bigger",
            "reply": "", "error": "", "status": "", "activity": "",
            "elapsed": 0, "started_at": None,
            "reload_seq": 0, "version": "test", "updated_at": "",
        }
        app.log = lambda *a, **k: None
        app._schedule_idle = lambda ms: None
        app._resolve_site = lambda: (
            "http://127.0.0.1:4181/sky.html",
            {"url": "http://127.0.0.1:4181/sky.html", "title": "T", "project": "p", "reachable": True, "cwd": ""},
        )
        chosen = {"pane": 42, "title": "FDE: test", "program": "omp", "kind": "agent",
                  "state": "idle", "last_message": "old", "window": "", "cwd": "/home"}
        app._route_site = lambda ctx, agents: (chosen, [], "score", None)
        app._target_payload = lambda agent, ctx, source: {
            "pane": 42, "label": "FDE", "project": "p", "window": "", "pinned": False, "sticky": False,
        }
        seen_activity: list[str] = []
        orig_publish = app.publish

        def spy_publish():
            with app.lock:
                seen_activity.append(app.state.get("activity", ""))
            orig_publish()

        app.publish = spy_publish

        calls = {"list": 0, "transcript": 0}

        def fake_list():
            calls["list"] += 1
            if calls["list"] == 1 or calls["transcript"] >= 2:
                return [dict(chosen, state="idle", last_message="Updated the button")]
            return [dict(chosen, state="working")]

        def fake_transcript(pane, last=8, window="", timeout=10, session_file=None):
            calls["transcript"] += 1
            msgs = [{"role": "user", "text": "make it bigger"}]
            if calls["transcript"] >= 2:
                msgs.append({"role": "assistant", "tools": [{"name": "edit", "title": "Editing sky.css"}]})
            return msgs

        with mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "get_transcript", side_effect=fake_transcript), \
                mock.patch.object(tern, "bridge_ask", return_value={"ok": True, "status": "accepted"}), \
                mock.patch.object(tern, "remember_target", return_value=None), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it bigger")

        self.assertIn("Editing sky.css", seen_activity)
        self.assertEqual(app.state["mode"], "done")
        self.assertEqual(app.state["reply"], "Updated the button")
        self.assertEqual(app.state["activity"], "")
        self.assertGreaterEqual(calls["transcript"], 2)
        self.assertEqual(calls["transcript"], 2)

    def test_fast_turn_finished_before_any_working_poll_still_completes(self):
        # The agent finished the change before one working poll landed and
        # the agents list still carries the previous reply: the transcript
        # already has the new one, so the state must become done, not sit
        # on Thinking… until the 25 s "didn't start working" failure.
        app = server.TernVoice.__new__(server.TernVoice)
        app.config = {"prompt_template": "{command}", "error_hold_ms": 0, "done_hold_ms": 0}
        app.lock = threading.RLock()
        app.log_lock = threading.Lock()
        app.clients = []
        app.clients_lock = threading.Lock()
        app.flow_busy = True
        app._idle_gen = 0
        app._site_user_locked = False
        app.state = {
            "mode": "sending",
            "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
            "target": None, "command": "make it blue",
            "reply": "", "error": "", "status": "", "activity": "",
            "elapsed": 0, "started_at": None,
            "reload_seq": 0, "version": "test", "updated_at": "",
        }
        app.log = lambda *a, **k: None
        app._schedule_idle = lambda ms: None
        app._resolve_site = lambda: (
            "http://127.0.0.1:4181/sky.html",
            {"url": "http://127.0.0.1:4181/sky.html", "title": "T", "project": "p", "reachable": True, "cwd": ""},
        )
        chosen = {"pane": 42, "title": "FDE: test", "program": "omp", "kind": "agent",
                  "state": "idle", "last_message": "old reply", "window": "", "cwd": "/home"}
        app._route_site = lambda ctx, agents: (chosen, [], "score", None)
        app._target_payload = lambda agent, ctx, source: {
            "pane": 42, "label": "FDE", "project": "p", "window": "", "pinned": False, "sticky": False,
        }
        app.publish = lambda: None

        def fake_transcript(pane, last=8, window="", timeout=10, session_file=None):
            return [
                {"role": "user", "text": "make it blue"},
                {"role": "assistant", "text": "Yes, made it blue."},
            ]

        with mock.patch.object(tern, "list_agents", return_value=[dict(chosen)]), \
                mock.patch.object(tern, "get_transcript", side_effect=fake_transcript), \
                mock.patch.object(tern, "bridge_ask", return_value={"ok": True, "status": "accepted"}), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        self.assertEqual(app.state["mode"], "done")
        self.assertEqual(app.state["reply"], "Yes, made it blue.")


class FocusTargetTests(unittest.TestCase):
    def _app(self, target):
        app = server.TernVoice.__new__(server.TernVoice)
        app.lock = threading.RLock()
        app.state = {"target": target}
        app.log = lambda *a, **k: None
        return app

    def test_focus_calls_tern_for_current_target(self):
        app = self._app({"pane": 231928233987, "window": "", "label": "FDE"})
        with mock.patch.object(tern, "run_tern", return_value="") as run:
            res = app.focus_target()
        self.assertEqual(res, {"ok": True})
        run.assert_called_once_with(["focus", "231928233987"], timeout=5, window=None)

    def test_focus_uses_target_window(self):
        app = self._app({"pane": 42, "window": "win-2", "label": "FDE"})
        with mock.patch.object(tern, "run_tern", return_value="") as run:
            app.focus_target()
        run.assert_called_once_with(["focus", "42"], timeout=5, window="win-2")

    def test_focus_without_target(self):
        app = self._app(None)
        self.assertFalse(app.focus_target()["ok"])

    def test_focus_maps_bridge_errors(self):
        app = self._app({"pane": 42, "window": "", "label": "FDE"})
        with mock.patch.object(tern, "run_tern", side_effect=tern.TernError("gone")):
            res = app.focus_target()
        self.assertFalse(res["ok"])
        self.assertIn("bridge", res["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
