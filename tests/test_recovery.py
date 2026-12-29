#!/usr/bin/env python3
"""Unit tests for error and recovery paths (waiting_input, site down, cancel)."""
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

SITE_URL = "http://127.0.0.1:4181/sky.html"
SITE_CTX = {"url": SITE_URL, "title": "T", "project": "p", "reachable": True, "cwd": ""}


class FakeTime:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def make_app() -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.config = {"prompt_template": "{command}", "error_hold_ms": 0, "done_hold_ms": 0}
    app.lock = threading.RLock()
    app.log_lock = threading.Lock()
    app.clients = []
    app.clients_lock = threading.Lock()
    app.flow_busy = True
    app._idle_gen = 0
    app._site_user_locked = False
    app.tern_ok = None
    events: list = []
    app.events = events
    app.state = {
        "mode": "sending",
        "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
        "target": None, "command": "make it blue",
        "reply": "", "error": "", "status": "", "activity": "",
        "elapsed": 0, "started_at": 999.0,
        "reload_seq": 0, "tern_ok": None, "version": "test", "updated_at": "",
    }
    app.log = lambda event, **fields: events.append((event, fields))
    app._schedule_idle = lambda ms: None
    return app, events


def configure_worker(app: server.TernVoice, *, state: str = "idle", last: str = "old",
                     reachable: bool = True) -> dict:
    ctx = dict(SITE_CTX, reachable=reachable)
    chosen = {"pane": 42, "title": "FDE: test", "program": "omp", "kind": "agent",
              "state": state, "last_message": last, "window": "", "cwd": "/home"}
    app._resolve_site = lambda: (SITE_URL, ctx)
    app._route_site = lambda ctx, agents: (dict(chosen), [], "score", None)
    app._target_payload = lambda agent, ctx, source: {
        "pane": 42, "label": "FDE", "project": "p", "window": "", "pinned": False, "sticky": False,
    }
    return chosen


class RequestRecoveryTests(unittest.TestCase):
    def test_waiting_input_shows_needs_input_then_auto_sends(self):
        app, events = make_app()
        chosen = configure_worker(app, state="waiting_input", last="Always or hover?")
        fake = FakeTime()
        pre_calls = {"n": 0}
        asked = {"n": 0, "text": ""}
        work_polls = {"n": 0}

        def fake_list():
            if asked["n"] == 0:
                pre_calls["n"] += 1
                if pre_calls["n"] <= 2:
                    return [dict(chosen, state="waiting_input", last_message="Always or hover?")]
                return [dict(chosen, state="idle", last_message="old")]
            work_polls["n"] += 1
            if work_polls["n"] == 1:
                return [dict(chosen, state="working", last_message="old")]
            return [dict(chosen, state="idle", last_message="Made it blue")]

        def fake_ask(pane, text):
            asked["n"] += 1
            asked["text"] = text
            return {"ok": True, "status": "accepted"}

        seen = []
        orig_publish = app.publish

        def spy_publish():
            with app.lock:
                seen.append((app.state["mode"], app.state.get("reply", "")))
            orig_publish()

        app.publish = spy_publish

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "bridge_ask", side_effect=fake_ask), \
                mock.patch.object(tern, "remember_target", return_value=None), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        self.assertIn(("needs_input", "Always or hover?"), seen)
        self.assertGreaterEqual(pre_calls["n"], 3)
        self.assertEqual(asked["n"], 1)
        self.assertIn("make it blue", asked["text"])
        self.assertEqual(app.state["mode"], "done")
        self.assertEqual(app.state["reply"], "Made it blue")
        self.assertEqual(app.state["activity"], "")
        self.assertFalse(app.flow_busy)
        self.assertIn("waiting_input_resumed", [name for name, _ in events])

    def test_waiting_input_that_never_resumes_times_out_clearly(self):
        app, _ = make_app()
        chosen = configure_worker(app, state="waiting_input", last="Which colour?")
        fake = FakeTime()

        def fake_list():
            return [dict(chosen, state="waiting_input", last_message="Which colour?")]

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "bridge_ask") as ask, \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        ask.assert_not_called()
        self.assertEqual(app.state["mode"], "error")
        self.assertIn("still waiting for your answer", app.state["error"])
        self.assertFalse(app.flow_busy)

    def test_agent_closed_while_waiting_for_input(self):
        app, _ = make_app()
        chosen = configure_worker(app, state="waiting_input", last="Which colour?")
        fake = FakeTime()
        calls = {"n": 0}

        def fake_list():
            calls["n"] += 1
            if calls["n"] == 1:
                return [dict(chosen, state="waiting_input", last_message="Which colour?")]
            return []

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "bridge_ask") as ask, \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        ask.assert_not_called()
        self.assertEqual(app.state["mode"], "error")
        self.assertIn("closed before the change could be sent", app.state["error"])

    def test_unreachable_site_fails_before_prompting_agent(self):
        app, _ = make_app()
        configure_worker(app, reachable=False)
        with mock.patch.object(tern, "list_agents") as agents, \
                mock.patch.object(tern, "bridge_ask") as ask, \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")
        agents.assert_not_called()
        ask.assert_not_called()
        self.assertEqual(app.state["mode"], "error")
        self.assertIn("Can't reach", app.state["error"])
        self.assertIn(SITE_URL, app.state["error"])
        self.assertIn("dev server", app.state["error"])
        self.assertFalse(app.flow_busy)


class ForceQuickSendTests(unittest.TestCase):
    def test_quick_send_interrupts_working_agent_then_delivers_now(self):
        app, events = make_app()
        app.config["done_hold_ms"] = 60000
        chosen = configure_worker(app, state="working", last="old")
        chosen.update({"live": True, "omp_session_file": "", "ref": "omp:abc", "label": "FDE"})
        app._mono_agent = lambda agents, override=None: dict(chosen)
        app._target_payload = lambda agent, ctx, source: {
            "pane": 42, "label": "FDE", "project": "p", "window": "",
            "pinned": False, "sticky": False,
        }
        flow = server._MonoFlow(app, "aaa")
        app.mono_flows = {"aaa": flow}
        flow.busy = True
        flow.gen = 1
        flow.state.update(mode="working", started_at=1000.0, target={"pane": 42})
        fake = FakeTime(1000.0)
        calls = {"n": 0, "asked": "", "interrupted": 0}

        def fake_list():
            calls["n"] += 1
            if calls["n"] <= 2:
                return [dict(chosen, state="working", busy=True, last_message="old")]
            if calls["n"] == 3:
                return [dict(chosen, state="idle", busy=False, last_message="old")]
            return [dict(chosen, state="idle", busy=False, last_message="New reply")]

        def fake_interrupt(pane, window=None):
            calls["interrupted"] += 1
            return True

        def fake_ask(pane, text):
            calls["asked"] = text
            return {"ok": True, "status": "accepted"}

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "interrupt_pane", side_effect=fake_interrupt), \
                mock.patch.object(tern, "bridge_ask", side_effect=fake_ask), \
                mock.patch.object(tern, "ensure_thinking_medium", return_value=None), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "session_done_count", return_value=0):
            app._request_worker("second ask", gen=1, caller="mono",
                                mono_session="omp:abc", flow=flow, force=True)
        self.assertEqual(calls["interrupted"], 1)
        self.assertIn("second ask", calls["asked"])
        self.assertEqual(flow.state["mode"], "done")
        self.assertEqual(flow.state["reply"], "New reply")
        self.assertIn("interrupt", [name for name, _ in events])


class AskDeliveryTests(unittest.TestCase):
    def test_busy_prompt_falls_back_to_typing_when_agent_idle(self):
        # Tern's try_ask can report "busy"/"queued" for a pane that sits
        # idle at its prompt (a phantom pending prompt); the ask is not
        # retained, so the backend must type it into the pane instead.
        app, events = make_app()
        chosen = configure_worker(app, state="idle", last="old")
        fake = FakeTime()
        polls = {"n": 0}
        typed = {"text": ""}

        def fake_list():
            if not typed["text"]:
                return [dict(chosen, state="working", busy=False, last_message="old")]
            polls["n"] += 1
            if polls["n"] == 1:
                return [dict(chosen, state="working", busy=True, last_message="old")]
            return [dict(chosen, state="idle", busy=False, last_message="Added it")]

        def fake_type(pane, text, window=None):
            typed["text"] = text
            return True

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "bridge_ask",
                                  return_value={"ok": True, "status": "busy"}), \
                mock.patch.object(tern, "type_into_pane", side_effect=fake_type) as ti, \
                mock.patch.object(tern, "remember_target", return_value=None), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        ti.assert_called_once()
        self.assertIn("make it blue", typed["text"])
        self.assertEqual(app.state["mode"], "done")
        self.assertEqual(app.state["reply"], "Added it")
        self.assertIn("ask_typed", [name for name, _ in events])

    def test_busy_prompt_while_agent_really_working_does_not_type(self):
        app, _ = make_app()
        chosen = configure_worker(app, state="idle", last="old")
        fake = FakeTime()

        def fake_list():
            return [dict(chosen, state="working", busy=True, last_message="old")]

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "bridge_ask",
                                  return_value={"ok": True, "status": "busy"}), \
                mock.patch.object(tern, "type_into_pane") as ti, \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        ti.assert_not_called()
        self.assertEqual(app.state["mode"], "error")
        self.assertIn("still busy", app.state["error"])


    def test_no_agent_block_pane_falls_back_to_typing(self):
        # omp panes started in a shell are not Tern agent blocks, so
        # cx.agents:try_ask raises "pane runs no agent"; the ask must be
        # typed into the pane instead of failing with the bridge error
        app, events = make_app()
        chosen = configure_worker(app, state="idle", last="old")
        fake = FakeTime()
        typed = {"text": ""}
        polls = {"n": 0}

        def fake_list():
            if not typed["text"]:
                return [dict(chosen, state="working", busy=False, last_message="old")]
            polls["n"] += 1
            if polls["n"] == 1:
                return [dict(chosen, state="working", busy=True, last_message="old")]
            return [dict(chosen, state="idle", busy=False, last_message="Done")]

        def fake_type(pane, text, window=None):
            typed["text"] = text
            return True

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "bridge_ask", return_value={
                    "ok": False, "error": "pane runs no agent"}), \
                mock.patch.object(tern, "type_into_pane", side_effect=fake_type) as ti, \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue")

        ti.assert_called_once()
        self.assertIn("make it blue", typed["text"])
        self.assertEqual(app.state["mode"], "done")
        self.assertIn("ask_typed", [name for name, _ in events])


class SendingCancelTests(unittest.TestCase):
    def test_cancel_while_waiting_for_busy_agent_stops_before_prompt(self):
        app, events = make_app()
        chosen = configure_worker(app, state="working", last="busy turn")
        app._request_gen = 1
        fake = FakeTime()
        calls = {"n": 0, "ask": 0}

        def fake_list():
            calls["n"] += 1
            if calls["n"] == 1:
                return [dict(chosen, state="working", last_message="busy turn")]
            app.cancel_pending()
            return [dict(chosen, state="working", last_message="busy turn")]

        def fake_ask(pane, text):
            calls["ask"] += 1
            return {"ok": True, "status": "accepted"}

        with mock.patch.object(server, "time", fake), \
                mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "bridge_ask", side_effect=fake_ask), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            app._request_worker("make it blue", gen=1)

        self.assertEqual(calls["ask"], 0)
        self.assertEqual(app.state["mode"], "idle")
        self.assertEqual(app.state["command"], "")
        self.assertEqual(app.state["status"], server.IDLE_STATUS)
        self.assertFalse(app.flow_busy)
        self.assertIn(("request_cancelled", {"stage": "waiting-agent"}), events)
        self.assertNotIn("error", [name for name, _ in events])
        self.assertNotIn("done", [name for name, _ in events])

    def test_cancel_during_sending_returns_to_idle(self):
        app, _ = make_app()
        app.state.update(mode="sending", command="make it blue")
        app.cancel_pending()
        self.assertEqual(app.state["mode"], "idle")
        self.assertEqual(app.state["status"], server.IDLE_STATUS)
        self.assertEqual(app.state["command"], "")
        self.assertFalse(app.flow_busy)

    def test_stale_fail_and_succeed_are_ignored_after_cancel(self):
        app, events = make_app()
        app._request_gen = 5
        app.state.update(mode="sending", command="make it blue")
        app.fail("late error", gen=4)
        app.succeed("late reply", 2, gen=4)
        self.assertEqual(app.state["mode"], "sending")
        self.assertEqual(app.state["command"], "make it blue")
        self.assertEqual(app.state["error"], "")
        self.assertTrue(app.flow_busy)
        self.assertNotIn("error", [name for name, _ in events])
        self.assertNotIn("done", [name for name, _ in events])
        stages = [fields.get("stage") for name, fields in events if name == "request_cancelled"]
        self.assertEqual(stages, ["fail", "succeed"])

    def test_undo_worker_stops_when_cancelled(self):
        app, events = make_app()
        app.undo = mock.Mock()
        app._request_gen = 3
        app._undo_worker(None, gen=2)
        app.undo.latest_for.assert_not_called()
        self.assertIn(("request_cancelled", {"stage": "undo"}), events)
        self.assertTrue(app.flow_busy)


class TernHealthTests(unittest.TestCase):
    def test_reachable_ok(self):
        with mock.patch.object(tern, "run_tern", return_value='[{"pane": 1}]'):
            self.assertEqual(tern.reachable(), (True, ""))

    def test_reachable_cli_error(self):
        with mock.patch.object(tern, "run_tern", side_effect=tern.TernError("Tern is not running")):
            ok, err = tern.reachable()
        self.assertFalse(ok)
        self.assertIn("Tern is not running", err)

    def test_reachable_bad_json_and_wrong_shape(self):
        with mock.patch.object(tern, "run_tern", return_value="not json"):
            ok, err = tern.reachable()
        self.assertFalse(ok)
        self.assertIn("invalid JSON", err)
        with mock.patch.object(tern, "run_tern", return_value='{"pane": 1}'):
            ok, err = tern.reachable()
        self.assertFalse(ok)
        self.assertIn("unexpected", err)

    def test_set_tern_ok_logs_only_on_transition(self):
        app, events = make_app()
        app._set_tern_ok(False, "Tern is not running")
        app._set_tern_ok(False, "still down")
        self.assertFalse(app.tern_ok)
        self.assertFalse(app.state["tern_ok"])
        self.assertEqual(
            [e for e in events if e[0] == "tern_health"],
            [("tern_health", {"ok": False, "error": "Tern is not running"})],
        )
        app._set_tern_ok(True)
        app._set_tern_ok(True)
        self.assertTrue(app.state["tern_ok"])
        self.assertEqual(
            [e for e in events if e[0] == "tern_health"],
            [("tern_health", {"ok": False, "error": "Tern is not running"}),
             ("tern_health", {"ok": True})],
        )

    def test_tern_watch_once_flips_state_and_recovers(self):
        app, events = make_app()
        with mock.patch.object(tern, "reachable", return_value=(False, "Tern not responding")):
            self.assertFalse(app.tern_watch_once())
        self.assertFalse(app.state["tern_ok"])
        with mock.patch.object(tern, "reachable", return_value=(True, "")):
            self.assertTrue(app.tern_watch_once())
        self.assertTrue(app.state["tern_ok"])
        names = [name for name, _ in events if name == "tern_health"]
        self.assertEqual(names, ["tern_health", "tern_health"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
