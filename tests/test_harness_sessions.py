#!/usr/bin/env python3
"""Tests for harness session refs, the session catalogue and delivery.

A Mono binds to `<harness>:<session-id>` (omp session uuid, opencode
session id) instead of a Tern pane id, so its link survives Tern restarts,
lists every harness session (not only Tern agent blocks) and can deliver to
a session with no live pane by resuming it headless.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402
import sessions as hs  # noqa: E402
import tern  # noqa: E402


def write_omp_session(path: Path, sid: str, cwd: str, title: str, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {"type": "session", "id": sid, "cwd": cwd, "timestamp": "2026-12-26T00:00:00Z"},
        {"type": "title", "v": "1", "title": title},
    ] + rows
    path.write_text("\n".join(json.dumps(r) for r in lines) + "\n")
    return path


def user_msg(text: str) -> dict:
    return {"type": "message", "message": {
        "role": "user", "content": [{"type": "text", "text": text}]}}


def assistant_tool(name: str, target: str = "x.ts") -> dict:
    return {"type": "message", "message": {
        "role": "assistant", "stopReason": "toolUse",
        "content": [{"type": "toolCall", "name": name, "arguments": {"path": target}}]}}


def assistant_final(text: str) -> dict:
    return {"type": "message", "message": {
        "role": "assistant", "stopReason": "stop",
        "content": [{"type": "text", "text": text}]}}


class FakeTimer:
    def __init__(self, delay, fn, args=()):
        self.delay, self.fn, self.args = delay, fn, args

    def start(self):
        pass

    def cancel(self):
        pass


class SessionFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-test-"))
        self.sid = "01a2b000-1111-2222-3333-444455556666"
        self.file = write_omp_session(
            self.tmp / "proj" / f"2026-12-26T00-00-00-000Z_{self.sid}.jsonl",
            self.sid, "/home/tester/site", "DEMO: Update hero copy",
            [user_msg("make it blue"), assistant_tool("write"), assistant_final("Made it blue.")],
        )

    def test_messages_final_text_and_tools(self):
        msgs = tern.session_messages(str(self.file), last=10)
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "assistant"])
        self.assertEqual(msgs[1]["tools"][0]["name"], "write")
        self.assertEqual(msgs[1]["text"], "")
        self.assertTrue(msgs[2]["final"])
        self.assertEqual(msgs[2]["text"], "Made it blue.")
        self.assertEqual(tern.latest_reply(msgs), "Made it blue.")
        self.assertEqual(tern.latest_phase(msgs), "implement")

    def test_done_count_and_running_state(self):
        self.assertEqual(tern.session_done_count(str(self.file)), 1)
        self.assertFalse(tern.session_is_running(str(self.file)))
        with open(self.file, "a") as fh:
            fh.write(json.dumps(user_msg("another")) + "\n")
        self.assertEqual(tern.session_done_count(str(self.file)), 1)
        self.assertTrue(tern.session_is_running(str(self.file)))

    def test_stale_session_file_reads_idle(self):
        # an interrupted headless turn leaves the file ending on a toolUse
        # stop; without the staleness guard a Mono's spinner would stick on
        # "Applying…" forever even though nothing is running
        with open(self.file, "a") as fh:
            fh.write(json.dumps(user_msg("another")) + "\n")
        self.assertTrue(tern.session_is_running(str(self.file)))
        old = time.time() - tern.SESSION_STALE_S - 60
        os.utime(self.file, (old, old))
        self.assertFalse(tern.session_is_running(str(self.file)))

    def test_get_transcript_reads_session_file_first(self):
        with mock.patch.object(tern, "run_tern", side_effect=AssertionError("cli called")):
            msgs = tern.get_transcript(42, last=4, session_file=str(self.file))
        self.assertEqual(tern.latest_reply(msgs), "Made it blue.")


class RefTests(unittest.TestCase):
    def test_parse_ref(self):
        self.assertEqual(hs.parse_ref("omp:abc-123"), ("omp", "abc-123"))
        self.assertEqual(hs.parse_ref("opencode:ses_x"), ("opencode", "ses_x"))
        self.assertEqual(hs.parse_ref("4217657884675"), ("", "4217657884675"))
        self.assertEqual(hs.parse_ref(""), ("", ""))

    def test_session_id_from_file(self):
        self.assertEqual(
            hs.session_id_from_file("/a/b/2026-01-01T00-00-00-000Z_01a2af67-01f2.jsonl"),
            "01a2af67-01f2",
        )


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-cat-"))
        self.omp_root = self.tmp / "omp"
        self.live_sid = "01a2b111-aaaa-bbbb-cccc-000000000001"
        self.disk_sid = "01a2b222-aaaa-bbbb-cccc-000000000002"
        self.live_file = write_omp_session(
            self.omp_root / "site" / f"2026-12-26T00-00-00-000Z_{self.live_sid}.jsonl",
            self.live_sid, "/home/tester/site", "DEMO: Update hero copy",
            [user_msg("hi"), assistant_final("Hello.")],
        )
        self.disk_file = write_omp_session(
            self.omp_root / "other" / f"2026-12-25T00-00-00-000Z_{self.disk_sid}.jsonl",
            self.disk_sid, "/home/tester/other", "OLD: Fix the nav",
            [user_msg("fix"), assistant_final("Fixed.")],
        )
        # recency order is what the picker shows: live newest, then opencode,
        # then the older omp session on disk
        os.utime(self.live_file, (3000, 3000))
        os.utime(self.disk_file, (1000, 1000))
        self.db = self.tmp / "opencode.db"
        conn = sqlite3.connect(self.db)
        conn.execute(
            "create table session_v2 (id text primary key, title text, directory text, "
            "time_updated integer, parent_id text, time_archived integer)")
        conn.execute("insert into session_v2 values (?,?,?,?,?,?)",
                     ("ses_oc1", "Opencode task", "/home/tester/oc", 2000 * 1000, None, None))
        conn.execute("insert into session_v2 values (?,?,?,?,?,?)",
                     ("ses_child", "Child", "/home/tester/oc", 9000 * 1000, "ses_oc1", None))
        conn.commit()
        conn.close()
        self.agents = [{
            "pane": 4242, "title": "π > 󰀦 DEMO: Update hero copy", "cwd": "/home/tester/site",
            "state": "working", "busy": True, "program": "omp", "kind": "agent",
            "window": "", "omp_session_file": str(self.live_file),
        }]
        self.patches = [
            mock.patch.object(hs, "OMP_ROOT", self.omp_root),
            mock.patch.object(hs, "OPENCODE_DB", self.db),
            mock.patch.dict(os.environ, {
                "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
                "CODEX_HOME": str(self.tmp / "codex"),
                "GROK_HOME": str(self.tmp / "grok"),
                "AGY_DIR": str(self.tmp / "agy"),
            }),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_catalog_lists_live_disk_and_opencode_sessions(self):
        cat = hs.catalog(self.agents)
        refs = {e["ref"]: e for e in cat}
        live = refs[f"omp:{self.live_sid}"]
        self.assertTrue(live["live"])
        self.assertEqual(live["pane"], 4242)
        self.assertEqual(live["state"], "working")
        self.assertEqual(live["label"], "DEMO")
        disk = refs[f"omp:{self.disk_sid}"]
        self.assertFalse(disk["live"])
        self.assertEqual(disk["title"], "OLD: Fix the nav")
        oc = refs["opencode:ses_oc1"]
        self.assertEqual(oc["harness"], "opencode")
        self.assertEqual(oc["title"], "Opencode task")
        self.assertNotIn("opencode:ses_child", refs)  # child sessions hidden
        # most recent first, across live, opencode and omp on disk
        self.assertEqual(
            [e["ref"] for e in cat],
            [f"omp:{self.live_sid}", "opencode:ses_oc1", f"omp:{self.disk_sid}"],
        )

    def test_live_session_uses_tern_tab_name(self):
        agents = [dict(self.agents[0], tern_name="Mono")]
        cat = hs.catalog(agents)
        live = cat[0]
        self.assertEqual(live["title"], "Mono")
        self.assertEqual(live["label"], "Mono")

    def test_session_titles_are_single_line(self):
        # an omp session whose title is a raw multi-line prompt must come
        # out as one line (the settings picker drew newline titles on top
        # of the rows below)
        sid = "01a2b333-aaaa-bbbb-cccc-000000000003"
        path = write_omp_session(
            self.omp_root / "multi" / f"2026-12-24T00-00-00-000Z_{sid}.jsonl",
            sid, "/home/tester/multi", "  You are the worker.\n\nRoot: /x\tbad  ",
            [user_msg("hi"), assistant_final("Hey.")],
        )
        os.utime(path, (500, 500))
        cat = hs.catalog(self.agents)
        row = {e["ref"]: e for e in cat}[f"omp:{sid}"]
        self.assertEqual(row["title"], "You are the worker. Root: /x bad")
        self.assertNotIn("\n", row["title"])
        # Tern tab names go through the same squash
        agents = [dict(self.agents[0], tern_name="Tab\nName")]
        live = {e["ref"]: e for e in hs.catalog(agents)}[f"omp:{self.live_sid}"]
        self.assertEqual(live["title"], "Tab Name")

    def test_resolve_live_ref_vs_disk_ref_vs_legacy_pane(self):
        live = hs.resolve(f"omp:{self.live_sid}", self.agents)
        self.assertTrue(live["live"])
        self.assertEqual(live["pane"], 4242)
        self.assertEqual(live["ref"], f"omp:{self.live_sid}")

        disk = hs.resolve(f"omp:{self.disk_sid}", self.agents)
        self.assertFalse(disk["live"])
        self.assertIsNone(disk["pane"])
        self.assertEqual(disk["cwd"], "/home/tester/other")
        self.assertEqual(disk["title"], "OLD: Fix the nav")

        legacy = hs.resolve("4242", self.agents)
        self.assertEqual(legacy["ref"], f"omp:{self.live_sid}")
        self.assertTrue(legacy["live"])

        self.assertIsNone(hs.resolve("omp:no-such-session", self.agents))
        oc = hs.resolve("opencode:ses_oc1", self.agents)
        self.assertEqual(oc["harness"], "opencode")
        self.assertEqual(oc["cwd"], "/home/tester/oc")


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-del-"))
        self.sid = "01a2b333-aaaa-bbbb-cccc-000000000003"
        self.file = write_omp_session(
            self.tmp / f"2026-12-26T00-00-00-000Z_{self.sid}.jsonl",
            self.sid, str(self.tmp), "SITE: Change it", [user_msg("first"), assistant_final("one")],
        )

    def _script(self, name: str, body: str) -> str:
        # Windows cannot exec a shebang script; wrap it in a .cmd shim (the
        # same npm-global shape sessions._win_cmdline handles).
        if sys.platform == "win32":
            py = self.tmp / f"{name}.py"
            py.write_text(body, encoding="utf-8")
            cmd = self.tmp / f"{name}.cmd"
            cmd.write_text(f'@echo off\r\n"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
            return str(cmd)
        p = self.tmp / name
        p.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return str(p)

    def test_headless_omp_appends_to_session_and_returns_reply(self):
        fake = self._script("omp", f"""
import json, sys
argv = sys.argv[1:]
path = argv[argv.index("--session") + 1]
rows = [
    {{"type": "message", "message": {{"role": "user", "content": [{{"type": "text", "text": "second"}}]}}}},
    {{"type": "message", "message": {{"role": "assistant", "stopReason": "stop",
      "content": [{{"type": "text", "text": "Made the header blue."}}]}}}},
]
with open(path, "a") as fh:
    for r in rows:
        fh.write(json.dumps(r) + "\\n")
print("Working...")
print("Made the header blue.")
""")
        row = {"harness": "omp", "omp_session_file": str(self.file), "cwd": str(self.tmp)}
        with mock.patch.object(hs, "_omp_bin", return_value=fake):
            reply, err = hs.send(row, "make the header blue")
        self.assertEqual(err, "")
        self.assertEqual(reply, "Made the header blue.")
        self.assertEqual(tern.session_done_count(str(self.file)), 2)

    def test_headless_opencode_parses_json_events(self):
        fake = self._script("opencode", """
import json
print(json.dumps({"type": "step_start"}))
print(json.dumps({"type": "text", "part": {"text": "Blue it is."}}))
print(json.dumps({"type": "step_finish"}))
""")
        row = {"harness": "opencode", "session_id": "ses_oc1", "cwd": str(self.tmp)}
        with mock.patch.object(hs, "_opencode_bin", return_value=fake):
            reply, err = hs.send(row, "make it blue")
        self.assertEqual(err, "")
        self.assertEqual(reply, "Blue it is.")


class FlowResolutionTests(unittest.TestCase):
    """The server flow uses the session catalogue: asks go to a resumed
    headless omp session when its pane is gone, and a reply the session file
    already holds settles the turn instead of failing after 25 s."""

    def setUp(self):
        # keep the done hold from settling the mono slot back to idle
        p = mock.patch.object(server.threading, "Timer", FakeTimer)
        p.start()
        self.addCleanup(p.stop)

    def _app(self) -> server.TernVoice:
        app = server.TernVoice.__new__(server.TernVoice)
        app.config = {"prompt_template": "{command}", "error_hold_ms": 0, "done_hold_ms": 0}
        app.lock = threading.RLock()
        app.log_lock = threading.Lock()
        app.clients = []
        app.clients_lock = threading.Lock()
        app.flow_busy = False
        app.mono_flows = {}
        app._idle_gen = 0
        app._request_gen = 0
        app._history_entry_id = ""
        app.history = None
        app.undo = None
        app.state = {
            "mode": "idle",
            "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
            "target": None, "mono_id": "", "command": "",
            "reply": "", "error": "", "status": "", "activity": "", "changed": [],
            "elapsed": 0, "started_at": None, "reload_seq": 0,
            "hud_active": False, "version": "test", "updated_at": "",
        }
        app.log = lambda event, **fields: None
        app._schedule_idle = lambda ms: None
        app.publish = lambda: None
        app._resolve_site = lambda: ("", {"url": "", "title": "", "project": "p", "reachable": False, "cwd": ""})
        return app

    def test_mono_ref_without_live_pane_runs_headless(self):
        app = self._app()
        sid = "01a2b444-aaaa-bbbb-cccc-000000000004"
        row = {
            "ref": f"omp:{sid}", "harness": "omp", "session_id": sid, "pane": None,
            "live": False, "title": "OLD: Fix the nav", "label": "OLD",
            "cwd": "/tmp", "state": "idle", "omp_session_file": "/tmp/x.jsonl",
        }
        flow = server._MonoFlow(app, "m1")
        flow.busy = True
        flow.gen = 1
        sent: list[str] = []

        def fake_send(chosen, prompt, timeout=900.0, cancel=None, on_tick=None):
            sent.append(prompt)
            return "Nav fixed.", ""

        with mock.patch.object(tern, "list_agents", return_value=[]), \
                mock.patch.object(hs, "resolve", return_value=row), \
                mock.patch.object(hs, "send", side_effect=fake_send):
            app._request_worker("fix the nav", gen=1, caller="mono",
                                mono_session=row["ref"], flow=flow)
        self.assertEqual(len(sent), 1)
        self.assertIn("fix the nav", sent[0])
        self.assertEqual(flow.state["mode"], "done")
        self.assertEqual(flow.state["reply"], "Nav fixed.")

    def test_reply_already_in_session_file_settles_fast_turn(self):
        app = self._app()
        tmp = Path(tempfile.mkdtemp(prefix="hs-flow-"))
        sid = "01a2b555-aaaa-bbbb-cccc-000000000005"
        path = write_omp_session(
            tmp / f"2026-12-26T00-00-00-000Z_{sid}.jsonl", sid, "/tmp", "SITE: Change it",
            [user_msg("earlier"), assistant_final("Old reply.")],
        )
        chosen = {
            "pane": 42, "title": "SITE: Change it", "program": "omp", "kind": "agent",
            "state": "idle", "last_message": None, "window": "", "cwd": "/tmp",
            "omp_session_file": str(path),
        }
        calls = {"list": 0}

        def fake_list():
            calls["list"] += 1
            if calls["list"] <= 2:
                return [dict(chosen)]
            # the agent answered between polls: the file has the final message
            with open(path, "a") as fh:
                fh.write(json.dumps(user_msg("make it blue")) + "\n")
                fh.write(json.dumps(assistant_final("Made it blue.")) + "\n")
            return [dict(chosen, state="idle", last_message=None)]

        flow = server._MonoFlow(app, "m1")
        flow.busy = True
        flow.gen = 1
        with mock.patch.object(tern, "list_agents", side_effect=fake_list), \
                mock.patch.object(tern, "bridge_ask", return_value={"ok": True, "status": "accepted"}), \
                mock.patch.object(tern, "ensure_thinking_medium", return_value=None):
            app._request_worker("make it blue", gen=1, caller="mono",
                                mono_session=f"omp:{sid}", flow=flow)
        self.assertEqual(flow.state["mode"], "done")
        self.assertEqual(flow.state["reply"], "Made it blue.")

    def test_migration_rewrites_pane_pins_to_refs(self):
        app = self._app()
        tmp = Path(tempfile.mkdtemp(prefix="hs-mig-"))
        sid = "01a2b666-aaaa-bbbb-cccc-000000000006"
        path = write_omp_session(
            tmp / f"2026-12-26T00-00-00-000Z_{sid}.jsonl", sid, "/tmp",
            "VOICE: Voice UI", [user_msg("hi"), assistant_final("ok")],
        )
        listp = tmp / "mono-list.json"
        listp.write_text(json.dumps([
            {"id": "0", "name": "Demo", "color": "#397d52", "session": "4242"},
            {"id": "1", "name": "Mono", "color": "#0A0A0A", "session": ""},
            {"id": "2", "name": "Portfolio", "color": "#2c63a8", "session": f"omp:{sid}"},
        ]))
        agents = [{"pane": 4242, "title": "π VOICE: Voice UI", "state": "idle",
                   "omp_session_file": str(path), "cwd": "/tmp"}]
        events: list = []
        app.log = lambda event, **fields: events.append((event, fields))
        with mock.patch.object(server, "STATE_DIR", tmp), \
                mock.patch.object(tern, "list_agents", return_value=agents):
            app._migrate_mono_refs()
        out = json.loads(listp.read_text())
        self.assertEqual(out[0]["session"], f"omp:{sid}")
        self.assertEqual(out[1]["session"], "")
        self.assertEqual(out[2]["session"], f"omp:{sid}")
        self.assertTrue(any(e[0] == "mono_refs_migrated" for e in events))


class MoreHarnessTests(unittest.TestCase):
    """Claude Code, Codex, Antigravity and Grok Build: discovery from each
    harness's own store, resolution by ref, and headless delivery."""

    def _script(self, name: str, body: str) -> str:
        # Windows cannot exec a shebang script; wrap it in a .cmd shim (the
        # same npm-global shape sessions._win_cmdline handles).
        if sys.platform == "win32":
            py = self.tmp / f"{name}.py"
            py.write_text(body, encoding="utf-8")
            cmd = self.tmp / f"{name}.cmd"
            cmd.write_text(f'@echo off\r\n"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
            return str(cmd)
        p = self.tmp / name
        p.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return str(p)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-more-"))
        self.claude_sid = "11111111-2222-3333-4444-555555555555"
        self.codex_sid = "99999999-8888-7777-6666-555555555555"
        self.codex_child = "99999999-8888-7777-6666-000000000000"
        self.grok_sid = "01a20bf3-e80f-7dd2-ac6e-0959d11d8396"
        self.grok_child = "01a20bf3-e80f-7dd2-ac6e-000000000000"
        self.agy_sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        self.agy_sid2 = "aaaaaaaa-bbbb-cccc-dddd-ffffffffffff"
        self.agy_child = "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee"

        # ---- Claude Code: ~/.claude/projects/<slug>/<uuid>.jsonl
        cproj = self.tmp / "claude" / "projects" / "-home-user-site"
        cproj.mkdir(parents=True)
        self.claude_file = cproj / f"{self.claude_sid}.jsonl"
        self.claude_file.write_text("\n".join(json.dumps(r) for r in [
            {"type": "user", "sessionId": self.claude_sid, "cwd": "/home/tester/site",
             "message": {"role": "user", "content": [{"type": "text", "text": "Make the hero blue"}]}},
            {"type": "assistant", "sessionId": self.claude_sid, "cwd": "/home/tester/site",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}},
        ]) + "\n")
        os.utime(self.claude_file, (5000, 5000))

        # ---- Codex: $CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl
        cdir = self.tmp / "codex" / "sessions" / "2026" / "12" / "26"
        cdir.mkdir(parents=True)
        self.codex_file = cdir / f"rollout-2026-12-26T00-00-00-{self.codex_sid}.jsonl"
        self.codex_file.write_text("\n".join(json.dumps(r) for r in [
            {"type": "session_meta", "payload": {
                "id": self.codex_sid, "cwd": "/home/tester/app",
                "model_provider": "openai", "source": "exec"}},
            {"type": "event_msg", "payload": {
                "type": "user_message", "kind": "plain", "message": "Add a dark mode toggle"}},
            {"type": "event_msg", "payload": {
                "type": "item_completed", "item": {"type": "UserMessage", "text": "Add a dark mode toggle"}}},
        ]) + "\n")
        os.utime(self.codex_file, (4000, 4000))
        child = cdir / f"rollout-2026-12-26T00-00-01-{self.codex_child}.jsonl"
        child.write_text("\n".join(json.dumps(r) for r in [
            {"type": "session_meta", "payload": {
                "id": self.codex_child, "cwd": "/home/tester/app", "source": {"subagent": "explore"}}},
            {"type": "event_msg", "payload": {"type": "user_message", "kind": "plain", "message": "Explore"}},
        ]) + "\n")

        # ---- Grok Build: $GROK_HOME/sessions/<encoded-cwd>/<uuid>/summary.json
        ggroup = self.tmp / "grok" / "sessions" / "%2Fhome%2Fuser%2Fsite"
        gdir = ggroup / self.grok_sid
        gdir.mkdir(parents=True)
        (gdir / "summary.json").write_text(json.dumps({
            "info": {"id": self.grok_sid, "cwd": "/home/tester/site"},
            "generated_title": "Brighten the buttons",
            "last_active_at": "2026-12-26T03:00:00Z",
            "num_messages": 4, "session_kind": "primary",
        }))
        (gdir / "updates.jsonl").write_text(json.dumps({
            "method": "session/update", "params": {
                "sessionId": self.grok_sid,
                "update": {"sessionUpdate": "user_message_chunk",
                           "content": {"type": "text", "text": "brighten the buttons"}}},
        }) + "\n")
        gchild = ggroup / self.grok_child
        gchild.mkdir(parents=True)
        (gchild / "summary.json").write_text(json.dumps({
            "info": {"id": self.grok_child, "cwd": "/home/tester/site"},
            "session_kind": "subagent:explore", "num_messages": 2,
        }))

        # ---- Antigravity: $AGY_DIR/conversation_summaries.db + brain/<id>/...
        aroot = self.tmp / "agy"
        (aroot / "brain" / self.agy_sid / ".system_generated" / "logs").mkdir(parents=True)
        conn = sqlite3.connect(aroot / "conversation_summaries.db")
        conn.execute(
            "create table conversation_summaries (conversation_id text, title text, "
            "preview text, last_modified_time text, workspace_uris text, "
            "parent_conversation_id text)")
        conn.execute("insert into conversation_summaries values (?,?,?,?,?,?)", (
            self.agy_sid, "Fix the search bar", "fix the search bar",
            "2026-12-26 02:00:00.123456789+00:00",
            json.dumps(["file:///home/tester/agyproj"]), ""))
        conn.execute("insert into conversation_summaries values (?,?,?,?,?,?)", (
            self.agy_sid2, "", "",
            "2026-12-26 01:00:00.123456789+00:00", "", ""))
        conn.execute("insert into conversation_summaries values (?,?,?,?,?,?)", (
            self.agy_child, "Subagent task", "", "2026-12-26 02:30:00+00:00", "", self.agy_sid))
        conn.commit()
        conn.close()
        tdir = aroot / "brain" / self.agy_sid2 / ".system_generated" / "logs"
        tdir.mkdir(parents=True)
        (tdir / "transcript.jsonl").write_text(json.dumps({
            "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "step_index": 0,
            "created_at": "2026-12-26T01:00:00Z",
            "content": "<USER_REQUEST>\nPolish the footer\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>",
        }) + "\n")

        self.env = mock.patch.dict(os.environ, {
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "CODEX_HOME": str(self.tmp / "codex"),
            "GROK_HOME": str(self.tmp / "grok"),
            "AGY_DIR": str(self.tmp / "agy"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_catalog_lists_every_harness_and_hides_subagents(self):
        cat = hs.catalog([])
        refs = {e["ref"]: e for e in cat}
        self.assertIn(f"claude:{self.claude_sid}", refs)
        self.assertIn(f"codex:{self.codex_sid}", refs)
        self.assertIn(f"grok:{self.grok_sid}", refs)
        self.assertIn(f"agy:{self.agy_sid}", refs)
        self.assertIn(f"agy:{self.agy_sid2}", refs)
        self.assertNotIn(f"codex:{self.codex_child}", refs)
        self.assertNotIn(f"grok:{self.grok_child}", refs)
        self.assertNotIn(f"agy:{self.agy_child}", refs)
        self.assertEqual(refs[f"claude:{self.claude_sid}"]["harness"], "claude")
        self.assertEqual(refs[f"claude:{self.claude_sid}"]["title"], "Make the hero blue")
        self.assertEqual(refs[f"claude:{self.claude_sid}"]["cwd"], "/home/tester/site")
        self.assertEqual(refs[f"codex:{self.codex_sid}"]["title"], "Add a dark mode toggle")
        self.assertEqual(refs[f"codex:{self.codex_sid}"]["cwd"], "/home/tester/app")
        self.assertEqual(refs[f"grok:{self.grok_sid}"]["title"], "Brighten the buttons")
        self.assertEqual(refs[f"grok:{self.grok_sid}"]["cwd"], "/home/tester/site")
        self.assertEqual(refs[f"agy:{self.agy_sid}"]["title"], "Fix the search bar")
        self.assertEqual(refs[f"agy:{self.agy_sid}"]["cwd"], "/home/tester/agyproj")
        self.assertEqual(refs[f"agy:{self.agy_sid2}"]["title"], "Polish the footer")
        updated = [float(e.get("updated") or 0) for e in cat]
        self.assertEqual(updated, sorted(updated, reverse=True))

    def test_claude_summary_line_titles_the_session(self):
        p = self.tmp / "claude" / "projects" / "-home-user-x" / "22222222-2222-3333-4444-555555555555.jsonl"
        p.parent.mkdir(parents=True)
        p.write_text("\n".join(json.dumps(r) for r in [
            {"type": "user", "sessionId": p.stem, "cwd": "/home/tester/x",
             "message": {"role": "user", "content": "random first prompt"}},
            {"type": "assistant", "sessionId": p.stem},
            {"type": "summary", "summary": "Pricing card redesign"},
        ]) + "\n")
        meta = hs._claude_parse(p)
        self.assertEqual(meta["title"], "Pricing card redesign")

    def test_claude_custom_and_ai_titles_win_over_prompt(self):
        p = self.tmp / "claude" / "projects" / "-home-user-y" / "33333333-2222-3333-4444-555555555555.jsonl"
        p.parent.mkdir(parents=True)
        p.write_text("\n".join(json.dumps(r) for r in [
            {"type": "user", "sessionId": p.stem, "cwd": "/home/tester/y",
             "message": {"role": "user", "content": "plain prompt"}},
            {"type": "ai-title", "aiTitle": "Auto made title"},
            {"type": "custom-title", "customTitle": "My renamed session"},
        ]) + "\n")
        meta = hs._claude_parse(p)
        self.assertEqual(meta["title"], "My renamed session")
        p.write_text("\n".join(json.dumps(r) for r in [
            {"type": "user", "sessionId": p.stem, "cwd": "/home/tester/y",
             "message": {"role": "user", "content": "plain prompt"}},
            {"type": "ai-title", "aiTitle": "Auto made title"},
        ]) + "\n")
        self.assertEqual(hs._claude_parse(p)["title"], "Auto made title")

    def test_codex_thread_name_from_session_index(self):
        index = self.tmp / "codex" / "session_index.jsonl"
        index.write_text(json.dumps({"id": self.codex_sid, "thread_name": "Renamed codex thread",
                                     "updated_at": "2026-12-26T00:00:00Z"}) + "\n")
        row = hs.resolve(f"codex:{self.codex_sid}", [])
        self.assertEqual(row["title"], "Renamed codex thread")

    def test_resolve_each_harness_ref(self):
        cl = hs.resolve(f"claude:{self.claude_sid}", [])
        self.assertEqual((cl["harness"], cl["title"]), ("claude", "Make the hero blue"))
        cx = hs.resolve(f"codex:{self.codex_sid}", [])
        self.assertEqual((cx["harness"], cx["cwd"]), ("codex", "/home/tester/app"))
        gr = hs.resolve(f"grok:{self.grok_sid}", [])
        self.assertEqual((gr["harness"], gr["title"]), ("grok", "Brighten the buttons"))
        ag = hs.resolve(f"agy:{self.agy_sid}", [])
        self.assertEqual((ag["harness"], ag["cwd"]), ("agy", "/home/tester/agyproj"))
        alias = hs.resolve(f"antigravity:{self.agy_sid}", [])
        self.assertEqual(alias["ref"], f"agy:{self.agy_sid}")
        self.assertIsNone(hs.resolve("claude:not-a-session", []))
        self.assertIsNone(hs.resolve("codex:not-a-session", []))
        self.assertIsNone(hs.resolve("grok:not-a-session", []))
        self.assertIsNone(hs.resolve("agy:not-a-session", []))

    def _argv_from(self, script_name: str, body: str):
        out = self.tmp / f"{script_name}.argv.json"
        script = self._script(script_name, body)
        os.environ["ARGV_OUT"] = str(out)
        return script, out

    def test_send_claude_resumes_print_mode(self):
        record = "import json, os, sys; json.dump(sys.argv[1:], open(os.environ['ARGV_OUT'], 'w'))\n"
        script, out = self._argv_from("fake-claude", record +
                                      'print(json.dumps({"type": "result", "is_error": False, '
                                      '"result": "Hero is blue.", "session_id": "x"}))\n')
        row = hs.resolve(f"claude:{self.claude_sid}", [])
        with mock.patch.object(hs, "_claude_bin", return_value=script):
            reply, err = hs.send(row, "make the hero blue")
        self.assertEqual((reply, err), ("Hero is blue.", ""))
        argv = json.loads(out.read_text())
        self.assertIn("-p", argv)
        self.assertEqual(argv[argv.index("--resume") + 1], self.claude_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(argv[-1], "make the hero blue")

    def test_send_claude_reports_error_result(self):
        script = self._script("claude-err",
                              'import json\nprint(json.dumps({"is_error": True, "result": "Invalid API key"}))\n')
        row = {"harness": "claude", "id": self.claude_sid, "cwd": str(self.tmp)}
        with mock.patch.object(hs, "_claude_bin", return_value=script):
            reply, err = hs.send(row, "go")
        self.assertEqual(reply, "")
        self.assertIn("Invalid API key", err)

    def test_send_codex_exec_resume_parses_json_events(self):
        record = "import json, os, sys; json.dump(sys.argv[1:], open(os.environ['ARGV_OUT'], 'w'))\n"
        script, out = self._argv_from("fake-codex", record + """
print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Dark mode added."}}))
print(json.dumps({"type": "turn.completed", "usage": {}}))
""")
        row = hs.resolve(f"codex:{self.codex_sid}", [])
        with mock.patch.object(hs, "_codex_bin", return_value=script):
            reply, err = hs.send(row, "add dark mode")
        self.assertEqual((reply, err), ("Dark mode added.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[0], "exec")
        self.assertIn("--json", argv)
        self.assertEqual(argv[argv.index("--sandbox") + 1], "workspace-write")
        self.assertIn(self.codex_sid, argv)
        self.assertEqual(argv[-1], "add dark mode")

    def test_send_codex_surfaces_turn_failed(self):
        script = self._script("codex-fail",
                              'import json\nprint(json.dumps({"type": "turn.failed", "error": {"message": "Rate limited"}}))\n')
        row = {"harness": "codex", "id": self.codex_sid, "cwd": str(self.tmp)}
        with mock.patch.object(hs, "_codex_bin", return_value=script):
            reply, err = hs.send(row, "go")
        self.assertEqual(reply, "")
        self.assertIn("Rate limited", err)

    def test_send_agy_resumes_conversation_json(self):
        record = "import json, os, sys; json.dump(sys.argv[1:], open(os.environ['ARGV_OUT'], 'w'))\n"
        script, out = self._argv_from("fake-agy", record +
                                      'print(json.dumps({"conversation_id": "abc", "status": "SUCCESS", '
                                      '"response": "Search fixed."}))\n')
        row = hs.resolve(f"agy:{self.agy_sid}", [])
        with mock.patch.object(hs, "_agy_bin", return_value=script):
            reply, err = hs.send(row, "fix the search")
        self.assertEqual((reply, err), ("Search fixed.", ""))
        argv = json.loads(out.read_text())
        self.assertIn("-p", argv)
        self.assertEqual(argv[argv.index("--conversation") + 1], self.agy_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertIn("fix the search", argv)

    def test_send_grok_resumes_headless_json(self):
        record = "import json, os, sys; json.dump(sys.argv[1:], open(os.environ['ARGV_OUT'], 'w'))\n"
        script, out = self._argv_from("fake-grok", record +
                                      'print(json.dumps({"text": "Buttons are brighter.", '
                                      '"stopReason": "end_turn", "sessionId": "s"}))\n')
        row = hs.resolve(f"grok:{self.grok_sid}", [])
        with mock.patch.object(hs, "_grok_bin", return_value=script):
            reply, err = hs.send(row, "brighten the buttons")
        self.assertEqual((reply, err), ("Buttons are brighter.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[0], "-p")
        self.assertEqual(argv[1], "brighten the buttons")
        self.assertEqual(argv[argv.index("--resume") + 1], self.grok_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")

    def test_missing_cli_reports_install_message(self):
        row = {"harness": "grok", "id": self.grok_sid, "cwd": str(self.tmp)}
        with mock.patch.object(hs, "_grok_bin", return_value="/nonexistent/grok"):
            reply, err = hs.send(row, "hi")
        self.assertEqual(reply, "")
        self.assertIn("not installed", err)


class OpenCodeBinTests(unittest.TestCase):
    def test_prefers_official_install_over_path_shim(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            bindir = home / ".opencode" / "bin"
            bindir.mkdir(parents=True)
            exe = bindir / "opencode"
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            with mock.patch.object(hs, "HOME", home), \
                    mock.patch.object(hs, "_find_bin", return_value="/usr/bin/opencode"):
                self.assertEqual(hs._opencode_bin(), str(exe))

    def test_falls_back_to_path_when_official_install_missing(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(hs, "HOME", Path(td)), \
                    mock.patch.object(hs, "_find_bin", return_value="/usr/bin/opencode"):
                self.assertEqual(hs._opencode_bin(), "/usr/bin/opencode")


class ReplyCleanTests(unittest.TestCase):
    def test_planning_prelude_line_is_dropped(self):
        self.assertEqual(
            hs._clean_reply("The user greeted me, so I should reply briefly and ask "
                          "how I can help.\nHi! What can I help you with today?"),
            "Hi! What can I help you with today?")
        self.assertEqual(
            hs._clean_reply("I should check the files first.\n\nDone — the header is fixed."),
            "Done — the header is fixed.")

    def test_real_multiline_answers_are_kept(self):
        code = "Here's the fix:\n\n```py\nprint(1)\n```"
        self.assertEqual(hs._clean_reply(code), code)
        self.assertEqual(hs._clean_reply("Done.\nI updated the header."),
                         "Done.\nI updated the header.")
        # a question as the first line is the answer, not a monologue
        q = "The user asked which session, right?\nOpen the gear and pick one."
        self.assertEqual(hs._clean_reply(q), q)
        # a single prelude sentence with nothing after it is the answer
        self.assertEqual(hs._clean_reply("The user said hi."), "The user said hi.")
        self.assertEqual(
            hs._clean_reply("Let me check the file. The button is now blue."),
            "The button is now blue.")
        # monologue written inline without a newline loses only its first
        # prelude sentence
        self.assertEqual(
            hs._clean_reply("Let me look at your screen for context."
                            "I just said hi. The user said \"again\"."),
            "I just said hi. The user said \"again\".")

    def test_send_applies_cleanup(self):
        row = {"harness": "opencode"}
        with mock.patch.object(hs, "_send_opencode",
                               return_value=("The user greeted me, briefly.\nHi!", "")):
            self.assertEqual(hs.send(row, "hi"), ("Hi!", ""))
        with mock.patch.object(hs, "_send_opencode", return_value=("", "boom")):
            self.assertEqual(hs.send(row, "hi"), ("", "boom"))




class NewSessionTests(unittest.TestCase):
    """Mono's "auto" binding starts a brand-new harness session."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-new-"))

    def _script(self, name: str, body: str) -> str:
        if sys.platform == "win32":
            py = self.tmp / f"{name}.py"
            py.write_text(body, encoding="utf-8")
            cmd = self.tmp / f"{name}.cmd"
            cmd.write_text(f'@echo off\r\n"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
            return str(cmd)
        p = self.tmp / name
        p.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return str(p)

    def test_new_opencode_session_captures_id_and_reply(self):
        script = self._script("new-opencode", """
import json
print(json.dumps({"type": "step_start", "sessionID": "ses_fresh1"}))
print(json.dumps({"type": "text", "sessionID": "ses_fresh1",
                  "part": {"type": "text", "text": "Hero is blue."}}))
print(json.dumps({"type": "step_finish", "sessionID": "ses_fresh1"}))
""")
        with mock.patch.object(hs, "_opencode_bin", return_value=script):
            row, reply, err = hs._new_opencode("make the hero blue", str(self.tmp), 900.0, None, None)
        self.assertEqual(err, "")
        self.assertEqual(row["ref"], "opencode:ses_fresh1")
        self.assertEqual(row["harness"], "opencode")
        self.assertEqual(reply, "Hero is blue.")

    def test_new_codex_session_captures_thread_id(self):
        script = self._script("new-codex", """
import json
print(json.dumps({"type": "thread.started", "thread_id": "thread-fresh"}))
print(json.dumps({"type": "item.completed",
                  "item": {"type": "agent_message", "text": "Dark mode added."}}))
print(json.dumps({"type": "turn.completed", "usage": {}}))
""")
        with mock.patch.object(hs, "_codex_bin", return_value=script):
            row, reply, err = hs._new_codex("add dark mode", str(self.tmp), 900.0, None, None)
        self.assertEqual(err, "")
        self.assertEqual(row["ref"], "codex:thread-fresh")
        self.assertEqual(reply, "Dark mode added.")

    def test_new_claude_session_captures_session_id(self):
        script = self._script("new-claude", """
import json
print(json.dumps({"type": "result", "is_error": False,
                  "result": "Claude says hi.", "session_id": "claude-fresh"}))
""")
        with mock.patch.object(hs, "_claude_bin", return_value=script):
            row, reply, err = hs._new_claude("say hi", str(self.tmp), 900.0, None, None)
        self.assertEqual(err, "")
        self.assertEqual(row["ref"], "claude:claude-fresh")
        self.assertEqual(reply, "Claude says hi.")

    def test_new_omp_session_finds_the_new_file(self):
        omp_root = self.tmp / "omp"
        (omp_root / "site").mkdir(parents=True)
        sid = "01a2b555-aaaa-bbbb-cccc-000000000005"
        new_file = omp_root / "site" / f"2026-12-27T00-00-00-000Z_{sid}.jsonl"
        body = "\n".join(json.dumps(r) for r in [
            {"type": "session", "id": sid, "cwd": str(self.tmp)},
            {"type": "title", "v": "1", "title": "Fresh omp session"},
            user_msg("say hi"), assistant_final("Brand new."),
        ]) + "\n"
        script = self._script("new-omp", """
import os
open(os.environ["OMP_NEW_FILE"], "w", encoding="utf-8").write(os.environ["OMP_NEW_BODY"])
""")
        with mock.patch.object(hs, "OMP_ROOT", omp_root), \
             mock.patch.object(hs, "_omp_bin", return_value=script), \
             mock.patch.dict(os.environ, {"OMP_NEW_FILE": str(new_file),
                                           "OMP_NEW_BODY": body}):
            row, reply, err = hs._new_omp("say hi", str(self.tmp), 900.0, None, None)
        self.assertEqual(err, "")
        self.assertEqual(row["ref"], f"omp:{sid}")
        self.assertEqual(row["omp_session_file"], str(new_file))
        self.assertEqual(reply, "Brand new.")

    def test_new_session_falls_through_uninstalled_harnesses(self):
        row = {"ref": "opencode:ses_x", "harness": "opencode"}
        with mock.patch.object(hs, "catalog", return_value=[]), \
             mock.patch.object(hs, "_new_omp", return_value=(None, "", "omp is not installed")), \
             mock.patch.object(hs, "_new_opencode", return_value=(row, "ok", "")):
            got, reply, err = hs.new_session("hi")
        self.assertIs(got, row)
        self.assertEqual((reply, err), ("ok", ""))

    def test_new_session_ignores_mono_auto_sessions_in_the_vote(self):
        omp_row = {"ref": "omp:auto", "harness": "omp"}
        oc_row = {"ref": "opencode:user", "harness": "opencode"}
        rows = [{"harness": "omp", "ref": "omp:auto"},
                {"harness": "opencode", "ref": "opencode:user"}]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "auto-sessions.json"
            with mock.patch.object(hs, "AUTO_SESSIONS_PATH", path), \
                 mock.patch.object(hs, "catalog", return_value=rows), \
                 mock.patch.object(hs, "_new_omp",
                                   return_value=(omp_row, "omp", "")), \
                 mock.patch.object(hs, "_new_opencode",
                                   return_value=(oc_row, "oc", "")):
                hs.record_auto_session("omp:auto")
                self.assertEqual(hs.new_session_harness(), "opencode")
                got, reply, err = hs.new_session("hi")
                self.assertIs(got, oc_row)

    def test_new_session_harness_names_the_first_in_order(self):
        rows = [{"harness": "codex", "ref": "codex:1"},
                {"harness": "omp", "ref": "omp:old"}]
        with mock.patch.object(hs, "catalog", return_value=rows):
            self.assertEqual(hs.new_session_harness(), "codex")

    def test_new_session_uses_the_most_recent_harness(self):
        omp_row = {"ref": "omp:new", "harness": "omp"}
        oc_row = {"ref": "opencode:new", "harness": "opencode"}
        # grok is the most recent store but has no starter; opencode wins
        rows = [{"harness": "grok", "ref": "grok:1"},
                {"harness": "opencode", "ref": "opencode:old"},
                {"harness": "omp", "ref": "omp:old"}]
        with mock.patch.object(hs, "catalog", return_value=rows), \
             mock.patch.object(hs, "_new_omp", return_value=(omp_row, "omp", "")), \
             mock.patch.object(hs, "_new_opencode", return_value=(oc_row, "oc", "")):
            got, reply, err = hs.new_session("hi")
        self.assertIs(got, oc_row)
        self.assertEqual((reply, err), ("oc", ""))
        # an empty catalogue falls back to the fixed order
        with mock.patch.object(hs, "catalog", return_value=[]), \
             mock.patch.object(hs, "_new_omp", return_value=(omp_row, "omp", "")), \
             mock.patch.object(hs, "_new_opencode", return_value=(oc_row, "oc", "")):
            got, reply, err = hs.new_session("hi")
        self.assertIs(got, omp_row)

    def test_new_session_with_no_agents_explains(self):
        miss = lambda name: (None, "", f"{name} is not installed")
        with mock.patch.object(hs, "_new_omp", return_value=miss("omp")), \
             mock.patch.object(hs, "_new_opencode", return_value=miss("opencode")), \
             mock.patch.object(hs, "_new_codex", return_value=miss("codex")), \
             mock.patch.object(hs, "_new_claude", return_value=miss("claude")):
            row, reply, err = hs.new_session("hi")
        self.assertIsNone(row)
        self.assertIn("No coding agent found", err)

    def test_new_session_strips_planning_prelude(self):
        row = {"ref": "opencode:ses_x", "harness": "opencode"}
        with mock.patch.object(hs, "_new_omp", return_value=(None, "", "omp is not installed")), \
             mock.patch.object(hs, "_new_opencode",
                               return_value=(row, "The user greeted me, briefly.\nHi!", "")):
            got, reply, err = hs.new_session("hi")
        self.assertEqual(reply, "Hi!")
    def test_new_session_takes_its_name_from_the_first_ask(self):
        row = {"ref": "opencode:ses_named", "harness": "opencode",
               "title": "", "label": ""}
        with tempfile.TemporaryDirectory() as td:
            names = Path(td) / "names.json"
            with mock.patch.object(hs, "SESSION_NAMES_PATH", names), \
                 mock.patch.object(hs, "_new_omp",
                                   return_value=(None, "", "omp is not installed")), \
                 mock.patch.object(hs, "_new_opencode", return_value=(row, "ok", "")):
                got, reply, err = hs.new_session(
                    "prompt", name=hs.session_name_from_command("make the hero blue"))
            self.assertEqual((reply, err), ("ok", ""))
            self.assertEqual(got["title"], "make the hero blue")
            self.assertEqual(got["label"], "make the hero blue")
            # the catalogue shows that name for the session afterwards
            with mock.patch.object(hs, "SESSION_NAMES_PATH", names):
                named = hs._named_row(
                    {"ref": "opencode:ses_named", "title": "Greeting", "label": "Greeting"})
            self.assertEqual(named["title"], "make the hero blue")
            self.assertEqual(named["label"], "make the hero blue")

    def test_session_name_from_command_trims_and_shortens(self):
        self.assertEqual(hs.session_name_from_command("  make   the hero blue "),
                         "make the hero blue")
        long = hs.session_name_from_command("word " * 30)
        self.assertLessEqual(len(long), 49)
        self.assertTrue(long.endswith("…"))
        self.assertEqual(hs.session_name_from_command("   "), "New session")


if __name__ == "__main__":
    unittest.main(verbosity=2)
