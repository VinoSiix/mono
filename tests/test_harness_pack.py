#!/usr/bin/env python3
"""Tests for the second harness pack: Gemini CLI, Qwen Code, Cursor Agent,
Factory Droid, Goose, Crush, GitHub Copilot CLI, Cline CLI and OpenHands.

Each harness has its own on-disk store; these pin discovery from a
synthetic fixture of that store, ref resolution, headless resume delivery
and error surfacing.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import sessions as hs  # noqa: E402


def write_lines(path: Path, rows: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n")
    return path


class HarnessPackTests(unittest.TestCase):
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

    def _argv_from(self, name: str, body: str):
        out = self.tmp / f"{name}.argv.json"
        script = self._script(name, "import json, os, sys\n"
                                    "json.dump(sys.argv[1:], open(os.environ['ARGV_OUT'], 'w'))\n" + body)
        os.environ["ARGV_OUT"] = str(out)
        return script, out

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-pack-"))
        self.gem_sid = "abcd1234-1111-2222-3333-444455556666"
        self.qwen_sid = "qwen-session-1"
        self.cur_sid = "c6b62c6f-aaaa-bbbb-cccc-ddddeeeeffff"
        self.droid_sid = "8af22e0a-1111-2222-3333-444455556666"
        self.droid_child = "8af22e0a-1111-2222-3333-000000000000"
        self.goose_sid = "20261226_1"
        self.crush_sid = "0199aaaa-bbbb-cccc-dddd-eeeeffff0001"
        self.crush_child = "0199aaaa-bbbb-cccc-dddd-eeeeffff0002"
        self.cop_sid = "copilot-1111-2222-3333-444455556666"
        self.oh_sid = "ohconv123456"

        # ---- Gemini CLI: ~/.gemini/tmp/<project>/chats/session-*.jsonl
        groot = self.tmp / "gemini-home" / ".gemini"
        (groot / "tmp" / "projX" / "chats").mkdir(parents=True)
        (groot / "projects.json").write_text(json.dumps(
            {"projects": {"/home/tester/site": "projX"}}))
        write_lines(groot / "tmp" / "projX" / "chats" /
                    f"session-2026-12-26T00-00-00-{self.gem_sid[:8]}.jsonl", [
                        {"sessionId": self.gem_sid, "startTime": "2026-12-26T00:00:00Z",
                         "lastUpdated": "2026-12-26T00:01:00Z"},
                        {"id": "m1", "timestamp": "2026-12-26T00:00:30Z", "type": "user",
                         "content": [{"text": "Shift the hero left"}]},
                        {"id": "m2", "timestamp": "2026-12-26T00:01:00Z", "type": "gemini",
                         "content": [{"text": "Shifted."}]},
                    ])

        # ---- Qwen Code: ~/.qwen/projects/<enc>/chats/<id>.jsonl
        qroot = self.tmp / "qwen"
        write_lines(qroot / "projects" / "-home-vino-site" / "chats" / f"{self.qwen_sid}.jsonl", [
            {"type": "user", "sessionId": self.qwen_sid, "timestamp": "2026-12-26T01:00:00Z",
             "cwd": "/home/tester/site",
             "message": {"role": "user", "parts": [{"text": "Make the nav sticky"}]}},
            {"type": "assistant", "sessionId": self.qwen_sid, "timestamp": "2026-12-26T01:01:00Z",
             "message": {"role": "model", "parts": [{"text": "Done."}]}},
        ])

        # ---- Cursor Agent: ~/.cursor/projects/<enc>/agent-transcripts/<id>/<id>.jsonl
        croot = self.tmp / "cursor"
        write_lines(croot / "projects" / "-home-vino-site" / "agent-transcripts" /
                    self.cur_sid / f"{self.cur_sid}.jsonl", [
                        {"role": "user", "message": {"content": [{
                            "type": "text",
                            "text": "<timestamp>Saturday, Dec 26, 2026, 9:00 AM (UTC+1)</timestamp>\n"
                                    "Align the header"}]}},
                        {"role": "assistant", "message": {
                            "content": [{"type": "text", "text": "Aligned."}]}},
                    ])
        (croot / "chats" / "0123456789abcdef0123456789abcdef" / self.cur_sid).mkdir(parents=True)
        (croot / "chats" / "0123456789abcdef0123456789abcdef" / self.cur_sid / "meta.json").write_text(
            json.dumps({"cwd": "/home/tester/site"}))
        # subagent transcript deeper in the tree must not become a session
        write_lines(croot / "projects" / "-home-vino-site" / "agent-transcripts" /
                    self.cur_sid / "subagents" / "child-1.jsonl", [
                        {"role": "user", "message": {"content": [{"type": "text", "text": "Explore"}]}},
                    ])

        # ---- Factory Droid: ~/.factory/sessions/<projectKey>/<id>.jsonl
        droot = self.tmp / "factory-home" / ".factory" / "sessions" / "-home-vino-site"
        write_lines(droot / f"{self.droid_sid}.jsonl", [
            {"type": "session_start", "id": self.droid_sid, "title": "New Session",
             "cwd": "/home/tester/site"},
            {"type": "message", "timestamp": "2026-12-26T02:00:00Z",
             "message": {"role": "user", "content": [{"type": "text", "text": "Tune the footer"}]}},
            {"type": "message", "timestamp": "2026-12-26T02:01:00Z",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "Tuned."}]}},
        ])
        write_lines(droot / f"{self.droid_child}.jsonl", [
            {"type": "session_start", "id": self.droid_child, "title": "sub",
             "cwd": "/home/tester/site", "callingSessionId": self.droid_sid},
            {"type": "message", "timestamp": "2026-12-26T02:02:00Z",
             "message": {"role": "user", "content": [{"type": "text", "text": "side"}]}},
        ])

        # ---- Goose: $GOOSE_PATH_ROOT/data/sessions/sessions.db
        groot2 = self.tmp / "goose-root" / "data" / "sessions"
        groot2.mkdir(parents=True)
        conn = sqlite3.connect(groot2 / "sessions.db")
        conn.execute("create table sessions (id text primary key, name text, description text, "
                     "working_dir text, created_at text, updated_at text, "
                     "parent_session_id text, archived_at text)")
        conn.execute("create table messages (id integer primary key, session_id text, role text, "
                     "content_json text, created_timestamp integer)")
        conn.execute("insert into sessions values (?,?,?,?,?,?,?,?)", (
            self.goose_sid, "", "", "/home/tester/site",
            "2026-12-26 03:00:00", "2026-12-26 03:05:00", "", None))
        conn.execute("insert into messages values (1, ?, 'user', ?, 1000)", (
            self.goose_sid, json.dumps([{"type": "text", "text": "Improve the spacing"}])))
        conn.execute("insert into sessions values ('20261226_2', 'Archived one', '', "
                     "'/home/tester/site', '2026-12-26 02:00:00', '2026-12-26 02:00:00', '', "
                     "'2026-12-26 02:10:00')")
        conn.commit()
        conn.close()

        # ---- Crush: projects.json -> <data_dir>/crush.db
        cdb = self.tmp / "crushdata"
        cdb.mkdir()
        conn = sqlite3.connect(cdb / "crush.db")
        conn.execute("create table sessions (id text primary key, parent_session_id text, "
                     "title text, updated_at integer, created_at integer)")
        conn.execute("insert into sessions values (?,?,?,?,?)", (
            self.crush_sid, None, "Rework the pricing card", 1798249000, 1798248000))
        conn.execute("insert into sessions values (?,?,?,?,?)", (
            self.crush_child, self.crush_sid, "child task", 1798249100, 1798248100))
        conn.commit()
        conn.close()
        (self.tmp / "xdg" / "crush").mkdir(parents=True)
        (self.tmp / "xdg" / "crush" / "projects.json").write_text(json.dumps(
            {"projects": [{"path": "/home/tester/site", "data_dir": str(cdb)}]}))

        # ---- Copilot CLI: ~/.copilot/session-state/<id>/events.jsonl
        cop = self.tmp / "copilot" / "session-state" / self.cop_sid
        write_lines(cop / "events.jsonl", [
            {"type": "session.start", "timestamp": "2026-12-26T04:00:00Z",
             "data": {"sessionId": self.cop_sid, "context": {"cwd": "/home/tester/api"}}},
            {"type": "user.message", "timestamp": "2026-12-26T04:00:05Z",
             "data": {"content": "Add rate limiting"}},
            {"type": "assistant.message", "timestamp": "2026-12-26T04:00:40Z",
             "data": {"content": "Added."}},
        ])

        # ---- Cline: sessions.db index + file layout
        csess = self.tmp / "cline-sess"
        csess.mkdir()
        conn = sqlite3.connect(csess / "sessions.db")
        conn.execute("create table sessions (session_id text primary key, prompt text, cwd text, "
                     "started_at text, updated_at text, messages_path text, "
                     "parent_session_id text, is_subagent integer, model text)")
        conn.execute("insert into sessions values (?,?,?,?,?,?,?,?,?)", (
            "cline-1", "Fix the login redirect", "/home/tester/clineproj",
            "2026-12-26T05:00:00Z", "2026-12-26T05:03:00Z", "", None, 0, "claude-sonnet-4"))
        conn.execute("insert into sessions values (?,?,?,?,?,?,?,?,?)", (
            "cline-child", "subtask", "/home/tester/clineproj",
            "2026-12-26T05:04:00Z", "2026-12-26T05:04:30Z", "", "cline-1", 1, ""))
        conn.commit()
        conn.close()
        d = csess / "cline-dir"
        d.mkdir()
        (d / "cline-dir.json").write_text(json.dumps(
            {"title": "Darken the sidebar", "cwd": "/home/tester/darkproj",
             "updatedAt": "2026-12-26T05:02:00Z"}))

        # ---- OpenHands: ~/.openhands/conversations/<id>/events/event-*.json
        oh = self.tmp / "openhands" / "conversations" / self.oh_sid / "events"
        oh.mkdir(parents=True)
        (oh / "event-00001.json").write_text(json.dumps({
            "kind": "MessageEvent", "source": "user", "timestamp": "2026-12-26T06:00:00Z",
            "llm_message": {"role": "user", "content": [{"type": "text", "text": "Launch the app"}]}}))
        (oh / "event-00002.json").write_text(json.dumps({
            "kind": "ActionEvent", "source": "agent", "timestamp": "2026-12-26T06:00:30Z"}))

        self.env = mock.patch.dict(os.environ, {
            "GEMINI_CLI_HOME": str(self.tmp / "gemini-home"),
            "QWEN_HOME": str(self.tmp / "qwen"),
            "CURSOR_CONFIG_DIR": str(self.tmp / "cursor"),
            "FACTORY_HOME_OVERRIDE": str(self.tmp / "factory-home"),
            "GOOSE_PATH_ROOT": str(self.tmp / "goose-root"),
            "XDG_CONFIG_HOME": str(self.tmp / "xdg"),
            "COPILOT_HOME": str(self.tmp / "copilot"),
            "CLINE_SESSION_DATA_DIR": str(self.tmp / "cline-sess"),
            "OPENHANDS_HOME": str(self.tmp / "openhands"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    # ---- catalogue / resolution ------------------------------------------------

    def test_catalog_lists_every_harness(self):
        refs = {e["ref"]: e for e in hs.catalog([])}
        expected = {
            f"gemini:{self.gem_sid}": ("gemini", "Shift the hero left", "/home/tester/site"),
            f"qwen:{self.qwen_sid}": ("qwen", "Make the nav sticky", "/home/tester/site"),
            f"cursor:{self.cur_sid}": ("cursor", "Align the header", "/home/tester/site"),
            f"droid:{self.droid_sid}": ("droid", "Tune the footer", "/home/tester/site"),
            f"goose:{self.goose_sid}": ("goose", "Improve the spacing", "/home/tester/site"),
            f"crush:{self.crush_sid}": ("crush", "Rework the pricing card", "/home/tester/site"),
            f"copilot:{self.cop_sid}": ("copilot", "Add rate limiting", "/home/tester/api"),
            "cline:cline-1": ("cline", "Fix the login redirect", "/home/tester/clineproj"),
            "cline:cline-dir": ("cline", "Darken the sidebar", "/home/tester/darkproj"),
            f"openhands:{self.oh_sid}": ("openhands", "Launch the app", ""),
        }
        for ref, (harness, title, cwd) in expected.items():
            self.assertIn(ref, refs, ref)
            self.assertEqual(refs[ref]["harness"], harness)
            self.assertEqual(refs[ref]["title"], title, ref)
            self.assertEqual(refs[ref]["cwd"], cwd, ref)
        # hidden: subagents / archived / child sessions
        self.assertNotIn(f"droid:{self.droid_child}", refs)
        self.assertNotIn("goose:20261226_2", refs)
        self.assertNotIn(f"crush:{self.crush_child}", refs)
        self.assertNotIn("cline:cline-child", refs)
        self.assertNotIn("cursor:child-1", refs)
        updated = [float(e.get("updated") or 0) for e in hs.catalog([])]
        self.assertEqual(updated, sorted(updated, reverse=True))

    def test_resolve_and_unknown(self):
        for ref, harness in (
            (f"gemini:{self.gem_sid}", "gemini"),
            (f"qwen:{self.qwen_sid}", "qwen"),
            (f"cursor:{self.cur_sid}", "cursor"),
            (f"droid:{self.droid_sid}", "droid"),
            (f"goose:{self.goose_sid}", "goose"),
            (f"crush:{self.crush_sid}", "crush"),
            (f"copilot:{self.cop_sid}", "copilot"),
            ("cline:cline-1", "cline"),
            (f"openhands:{self.oh_sid}", "openhands"),
        ):
            row = hs.resolve(ref, [])
            self.assertIsNotNone(row, ref)
            self.assertEqual(row["harness"], harness)
            self.assertEqual(row["ref"], ref)
            self.assertIsNone(hs.resolve(f"{harness}:nope-not-here", []), harness)

    # ---- delivery --------------------------------------------------------------

    def test_send_gemini_resumes_json(self):
        script, out = self._argv_from("fake-gemini", 'print(json.dumps({"response": "Hero shifted.", "stats": {}}))\n')
        row = hs.resolve(f"gemini:{self.gem_sid}", [])
        with mock.patch.object(hs, "_gemini_bin", return_value=script):
            reply, err = hs.send(row, "shift the hero")
        self.assertEqual((reply, err), ("Hero shifted.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[argv.index("--resume") + 1], self.gem_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertIn("shift the hero", argv)

    def test_send_gemini_reports_error(self):
        script = self._script("gemini-err", 'import json\nprint(json.dumps({"error": {"message": "Quota exceeded"}}))\n')
        row = {"harness": "gemini", "id": self.gem_sid}
        with mock.patch.object(hs, "_gemini_bin", return_value=script):
            reply, err = hs.send(row, "go")
        self.assertEqual(reply, "")
        self.assertIn("Quota exceeded", err)

    def test_send_qwen_parses_result_array(self):
        script, out = self._argv_from("fake-qwen", """
print(json.dumps([
  {"type": "system", "subtype": "session_start", "session_id": "s"},
  {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Working"}]}},
  {"type": "result", "subtype": "success", "is_error": False, "result": "Nav is sticky."},
]))
""")
        row = hs.resolve(f"qwen:{self.qwen_sid}", [])
        with mock.patch.object(hs, "_qwen_bin", return_value=script):
            reply, err = hs.send(row, "make the nav sticky")
        self.assertEqual((reply, err), ("Nav is sticky.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[argv.index("--resume") + 1], self.qwen_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")

    def test_send_cursor_reports_auth_failure(self):
        script = self._script("cursor-noauth",
                              'import sys\nsys.stderr.write("Error: Authentication required. Please run agent login first\\n")\nsys.exit(1)\n')
        row = {"harness": "cursor", "id": self.cur_sid, "cwd": str(self.tmp)}
        with mock.patch.object(hs, "_cursor_bin", return_value=script):
            reply, err = hs.send(row, "go")
        self.assertEqual(reply, "")
        self.assertIn("signed in", err)

    def test_send_cursor_resumes_json(self):
        script, out = self._argv_from("fake-cursor", 'print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"Header aligned."}))\n')
        row = hs.resolve(f"cursor:{self.cur_sid}", [])
        with mock.patch.object(hs, "_cursor_bin", return_value=script):
            reply, err = hs.send(row, "align the header")
        self.assertEqual((reply, err), ("Header aligned.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[argv.index("--resume") + 1], self.cur_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(argv[argv.index("-p") + 1], "align the header")

    def test_send_droid_resumes_session_json(self):
        script, out = self._argv_from("fake-droid", 'print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"Footer tuned."}))\n')
        row = hs.resolve(f"droid:{self.droid_sid}", [])
        with mock.patch.object(hs, "_droid_bin", return_value=script):
            reply, err = hs.send(row, "tune the footer")
        self.assertEqual((reply, err), ("Footer tuned.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[0], "exec")
        self.assertEqual(argv[argv.index("--session-id") + 1], self.droid_sid)
        self.assertEqual(argv[argv.index("--auto") + 1], "medium")
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")

    def test_send_goose_parses_json_envelope(self):
        script, out = self._argv_from("fake-goose", """
print(json.dumps({"messages": [
  {"role": "user", "content": [{"type": "text", "text": "improve spacing"}]},
  {"role": "assistant", "content": [{"type": "text", "text": "Spacing improved."}]},
], "metadata": {}}))
""")
        row = hs.resolve(f"goose:{self.goose_sid}", [])
        with mock.patch.object(hs, "_goose_bin", return_value=script):
            reply, err = hs.send(row, "improve spacing")
        self.assertEqual((reply, err), ("Spacing improved.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[0], "run")
        self.assertIn("--resume", argv)
        self.assertEqual(argv[argv.index("--session-id") + 1], self.goose_sid)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")

    def test_send_crush_runs_quiet_session(self):
        script, out = self._argv_from("fake-crush", 'print("Footer tuned.")\n')
        row = hs.resolve(f"crush:{self.crush_sid}", [])
        with mock.patch.object(hs, "_crush_bin", return_value=script):
            reply, err = hs.send(row, "tune the footer")
        self.assertEqual((reply, err), ("Footer tuned.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[0], "run")
        self.assertEqual(argv[argv.index("--session") + 1], self.crush_sid)
        self.assertIn("-q", argv)
        self.assertEqual(argv[-1], "tune the footer")

    def test_send_copilot_parses_jsonl_and_surfaces_error(self):
        script, out = self._argv_from("fake-copilot", """
print(json.dumps({"type": "session.start", "data": {"sessionId": "s"}}))
print(json.dumps({"type": "assistant.message", "data": {"content": "Rate limiting added."}}))
""")
        row = hs.resolve(f"copilot:{self.cop_sid}", [])
        with mock.patch.object(hs, "_copilot_bin", return_value=script):
            reply, err = hs.send(row, "add rate limiting")
        self.assertEqual((reply, err), ("Rate limiting added.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[0], "-p")
        self.assertIn(f"--resume={self.cop_sid}", argv)
        self.assertIn("--allow-all-tools", argv)
        self.assertIn("--no-ask-user", argv)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")

        fail = self._script("copilot-fail", 'import json\nprint(json.dumps({"type":"error","data":{"message":"Not authenticated"}}))\n')
        with mock.patch.object(hs, "_copilot_bin", return_value=fail):
            reply, err = hs.send(row, "go")
        self.assertEqual(reply, "")
        self.assertIn("Not authenticated", err)

    def test_send_cline_resumes_session_json(self):
        script, out = self._argv_from("fake-cline", """
print(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Redirect fixed."}]}}))
""")
        row = hs.resolve("cline:cline-1", [])
        with mock.patch.object(hs, "_cline_bin", return_value=script):
            reply, err = hs.send(row, "fix the redirect")
        self.assertEqual((reply, err), ("Redirect fixed.", ""))
        argv = json.loads(out.read_text())
        self.assertEqual(argv[argv.index("--id") + 1], "cline-1")
        self.assertIn("--json", argv)

    def test_send_openhands_headless_json(self):
        script, out = self._argv_from("fake-openhands", """
print(json.dumps({"type": "message", "role": "assistant", "content": "App launched."}))
""")
        row = hs.resolve(f"openhands:{self.oh_sid}", [])
        with mock.patch.object(hs, "_openhands_bin", return_value=script):
            reply, err = hs.send(row, "launch the app")
        self.assertEqual((reply, err), ("App launched.", ""))
        argv = json.loads(out.read_text())
        self.assertIn("--headless", argv)
        self.assertEqual(argv[argv.index("--resume") + 1], self.oh_sid)
        self.assertEqual(argv[argv.index("-t") + 1], "launch the app")

    def test_missing_cli_reports_install_message(self):
        for harness, bin_attr, label in (
            ("gemini", "_gemini_bin", "gemini"),
            ("qwen", "_qwen_bin", "qwen"),
            ("cursor", "_cursor_bin", "cursor-agent"),
            ("droid", "_droid_bin", "droid"),
            ("goose", "_goose_bin", "goose"),
            ("crush", "_crush_bin", "crush"),
            ("copilot", "_copilot_bin", "copilot"),
            ("cline", "_cline_bin", "cline"),
            ("openhands", "_openhands_bin", "openhands"),
        ):
            row = {"harness": harness, "id": "x", "cwd": str(self.tmp)}
            with mock.patch.object(hs, bin_attr, return_value=f"/nonexistent/{label}"):
                reply, err = hs.send(row, "hi")
            self.assertEqual(reply, "", harness)
            self.assertIn("not installed", err, harness)


if __name__ == "__main__":
    unittest.main(verbosity=2)
