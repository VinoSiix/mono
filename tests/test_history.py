#!/usr/bin/env python3
"""Unit tests for the persisted request history used by the HUD history panel."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import history  # noqa: E402
import server  # noqa: E402

SITE_URL = "http://127.0.0.1:4181/sky.html"


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "history.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_records_newest_first_and_cleans_fields(self):
        h = history.History(self.path)
        first = h.start("  make   the header\nsmaller  ", source="typed")
        second = h.start("change the footer", source="typed")
        entries = h.entries()
        self.assertEqual([e["id"] for e in entries], [second["id"], first["id"]])
        self.assertEqual(entries[1]["command"], "make the header smaller")
        self.assertEqual(entries[1]["source"], "typed")
        self.assertEqual(entries[0]["status"], "running")
        self.assertTrue(first["id"] and second["id"])
        self.assertNotEqual(first["id"], second["id"])
        self.assertTrue(self.path.exists())

    def test_invalid_source_normalized(self):
        h = history.History(self.path)
        entry = h.start("do a thing", source="api")
        self.assertEqual(entry["source"], "typed")
        self.assertEqual(h.entries()[0]["source"], "typed")

    def test_command_and_error_lengths_are_capped(self):
        h = history.History(self.path)
        entry = h.start("x" * 900, source="typed")
        self.assertLessEqual(len(entry["command"]), history.COMMAND_LIMIT)
        self.assertTrue(entry["command"].endswith("…"))
        h.finish(entry["id"], "error", error="e" * 900)
        stored = h.entries()[0]
        self.assertLessEqual(len(stored["error"]), history.ERROR_LIMIT)
        self.assertTrue(stored["error"].endswith("…"))

    def test_cap_drops_oldest(self):
        h = history.History(self.path, limit=3)
        ids = [h.start(f"cmd {i}")["id"] for i in range(5)]
        entries = h.entries()
        self.assertEqual(len(entries), 3)
        self.assertEqual([e["id"] for e in entries], list(reversed(ids[-3:])))
        reloaded = history.History(self.path, limit=3).entries()
        self.assertEqual([e["id"] for e in reloaded], [e["id"] for e in entries])

    def test_persistence_roundtrip(self):
        h = history.History(self.path)
        entry = h.start("make it purple", source="typed")
        self.assertEqual(entry["changed"], [])
        h.finish(entry["id"], "done", reply="Made it purple.", elapsed=12,
                 site=SITE_URL, target="FDE", changed=["sky.css"])
        again = history.History(self.path).entries()
        self.assertEqual(len(again), 1)
        row = again[0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["reply"], "Made it purple.")
        self.assertEqual(row["elapsed"], 12)
        self.assertEqual(row["site"], SITE_URL)
        self.assertEqual(row["target"], "FDE")
        self.assertEqual(row["changed"], ["sky.css"])

    def test_finish_cleans_changed_paths_and_clears_on_error(self):
        h = history.History(self.path)
        entry = h.start("make it purple")
        long_path = "a/" + "x" * 300 + ".css"
        changed = ["sky.css", "sky.css", "  sub/\nfile.js  ", 42, "", long_path]
        changed += [f"f{i}.css" for i in range(10)]
        h.finish(entry["id"], "done", reply="ok", changed=changed)
        row = h.entries()[0]
        self.assertEqual(row["changed"][:3], ["sky.css", "sub/ file.js", long_path[:history.CHANGED_PATH_LIMIT - 1] + "…"])
        self.assertEqual(len(row["changed"]), history.CHANGED_LIMIT)
        self.assertEqual(len(set(row["changed"])), history.CHANGED_LIMIT)
        # Malformed values are ignored; failed turns never claim changed files.
        e2 = h.start("fail")
        h.finish(e2["id"], "error", error="boom", changed=["sky.css"])
        self.assertEqual(h.entries()[0]["changed"], [])
        e3 = h.start("weird")
        h.finish(e3["id"], "done", reply="ok", changed="sky.css")
        self.assertEqual(h.entries()[0]["changed"], [])

    def test_finish_only_running_and_once(self):
        h = history.History(self.path)
        entry = h.start("first")
        self.assertEqual(h.finish(entry["id"], "error", error="boom")["error"], "boom")
        # A late success must not overwrite the error.
        self.assertIsNone(h.finish(entry["id"], "done", reply="late"))
        stored = h.entries()[0]
        self.assertEqual(stored["status"], "error")
        self.assertEqual(stored["error"], "boom")
        self.assertEqual(stored["reply"], "")
        self.assertIsNone(h.finish("missing", "done", reply="nope"))
        self.assertIsNone(h.finish(entry["id"], "weird"))

    def test_finish_cancelled_clears_detail_and_never_rewrites(self):
        h = history.History(self.path)
        entry = h.start("make it blue", source="typed")
        res = h.finish(entry["id"], "cancelled", reply="ignored", error="ignored",
                       elapsed=7, site=SITE_URL, target="FDE", changed=["sky.css"])
        self.assertEqual(res["status"], "cancelled")
        row = h.entries()[0]
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["reply"], "")
        self.assertEqual(row["error"], "")
        self.assertEqual(row["changed"], [])
        self.assertEqual(row["elapsed"], 7)
        self.assertEqual(row["site"], SITE_URL)
        self.assertEqual(row["target"], "FDE")
        # A late completion must not turn a cancelled row into done/error.
        self.assertIsNone(h.finish(entry["id"], "done", reply="late"))
        self.assertEqual(h.entries()[0]["status"], "cancelled")

    def test_success_clears_error_and_failure_clears_reply(self):
        h = history.History(self.path)
        a = h.start("a")
        h.finish(a["id"], "done", reply="ok")
        row = h.entries()[0]
        self.assertEqual(row["error"], "")
        self.assertEqual(row["reply"], "ok")
        b = h.start("b")
        h.finish(b["id"], "error", error="bad", reply="ignored")
        row = h.entries()[0]
        self.assertEqual(row["reply"], "")
        self.assertEqual(row["error"], "bad")

    def test_recover_marks_running_interrupted(self):
        h = history.History(self.path)
        done = h.start("finished")
        h.finish(done["id"], "done", reply="ok")
        running = h.start("still going")
        self.assertEqual(history.History(self.path).recover(), 1)
        rows = history.History(self.path).entries()
        by_id = {e["id"]: e for e in rows}
        self.assertEqual(by_id[done["id"]]["status"], "done")
        self.assertEqual(by_id[running["id"]]["status"], "error")
        self.assertIn("Interrupted", by_id[running["id"]]["error"])
        self.assertEqual(history.History(self.path).recover(), 0)

    def test_clear_empties_and_persists(self):
        h = history.History(self.path)
        h.start("one")
        h.start("two")
        h.clear()
        self.assertEqual(h.entries(), [])
        self.assertEqual(history.History(self.path).entries(), [])
        self.assertEqual(json.loads(self.path.read_text()), [])

    def test_corrupt_missing_and_malformed_files(self):
        missing = Path(self.tmp.name) / "nope.json"
        self.assertEqual(history.History(missing).entries(), [])
        self.path.write_text("{not json")
        self.assertEqual(history.History(self.path).entries(), [])
        self.path.write_text(json.dumps({"not": "a list"}))
        self.assertEqual(history.History(self.path).entries(), [])
        self.path.write_text(json.dumps([
            {"command": "kept", "id": "a", "status": "done"},
            {"no_command": True},
            "garbage",
        ]))
        self.assertEqual([e["command"] for e in history.History(self.path).entries()], ["kept"])


def make_app(tmpdir: str) -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.config = {"prompt_template": "{command}", "error_hold_ms": 0, "done_hold_ms": 0}
    app.lock = threading.RLock()
    app.log_lock = threading.Lock()
    app.clients = []
    app.viewer_beats = {}
    app.clients_lock = threading.Lock()
    app.flow_busy = False
    app._idle_gen = 0
    app._site_user_locked = False
    app.history = history.History(Path(tmpdir) / "history.json")
    app.history_seq = 0
    app._history_entry_id = ""
    events: list = []
    app.log = lambda event, **fields: events.append((event, fields))
    app._schedule_idle = lambda ms: None
    app._request_worker = lambda command, gen=None, source="typed", mono_session=None, flow=None: None
    app.state = {
        "mode": "idle",
        "site": {"url": SITE_URL, "title": "T", "project": "p", "reachable": True, "cwd": ""},
        "target": {"pane": 42, "label": "FDE", "project": "p"},
        "command": "", "reply": "", "error": "", "status": "",
        "activity": "", "elapsed": 0, "started_at": None,
        "reload_seq": 0, "version": "test", "ui_version": "x",
        "history_seq": 0, "updated_at": "",
    }
    return app, events


class ServerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.events = make_app(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_request_records_running_entry_and_succeeds(self):
        res = self.app.start_request("make the header smaller", source="typed")
        self.assertTrue(res["ok"])
        self.assertEqual(self.app.state["mode"], "sending")
        seq1 = self.app.state["history_seq"]
        self.assertEqual(seq1, 1)
        snap = self.app.history_snapshot()
        self.assertEqual(snap["seq"], seq1)
        self.assertEqual(len(snap["entries"]), 1)
        row = snap["entries"][0]
        self.assertEqual(row["status"], "running")
        self.assertEqual(row["command"], "make the header smaller")
        self.assertEqual(row["source"], "typed")

        self.app.succeed("Made the header smaller.", 9, changed=["sky.css"])
        seq2 = self.app.state["history_seq"]
        self.assertEqual(seq2, seq1 + 1)
        snap = self.app.history_snapshot()
        row = snap["entries"][0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["reply"], "Made the header smaller.")
        self.assertEqual(row["elapsed"], 9)
        self.assertEqual(row["target"], "FDE")
        self.assertEqual(row["site"], SITE_URL)
        self.assertEqual(row["changed"], ["sky.css"])
        self.assertEqual(self.app.state["changed"], ["sky.css"])
        # SSE state stays lean: history entries are served from /api/history.
        self.assertNotIn("history", self.app.snapshot())

    def test_failed_request_records_error(self):
        self.assertTrue(self.app.start_request("make it broken", source="typed")["ok"])
        self.app.fail("Can't reach http://127.0.0.1:4181/sky.html — is its dev server running?")
        row = self.app.history_snapshot()["entries"][0]
        self.assertEqual(row["status"], "error")
        self.assertIn("Can't reach", row["error"])
        self.assertEqual(row["reply"], "")
        self.assertEqual(row["changed"], [])
        self.assertEqual(self.app.state["changed"], [])
        self.assertIn("error", [name for name, _ in self.events])

    def test_busy_request_does_not_add_entry(self):
        self.assertTrue(self.app.start_request("first", source="typed")["ok"])
        seq = self.app.state["history_seq"]
        self.assertEqual(self.app.start_request("second", source="typed"), {"ok": False, "error": "busy"})
        snap = self.app.history_snapshot()
        self.assertEqual(len(snap["entries"]), 1)
        self.assertEqual(snap["seq"], seq)
        self.assertEqual(snap["entries"][0]["command"], "first")

    def test_retry_creates_new_entry(self):
        self.app.start_request("retry me", source="typed")
        self.app.fail("boom")
        self.app.flow_busy = False
        entry = self.app.history_snapshot()["entries"][0]
        self.app.start_request(entry["command"], source="typed")
        rows = self.app.history_snapshot()["entries"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["status"] for r in rows], ["running", "error"])
        self.assertEqual(rows[0]["command"], "retry me")
        self.assertEqual(rows[1]["id"], entry["id"])

    def test_clear_history_bumps_seq_and_logs(self):
        self.app.start_request("one", source="typed")
        before = self.app.state["history_seq"]
        res = self.app.clear_history()
        self.assertTrue(res["ok"])
        self.assertEqual(self.app.history_snapshot()["entries"], [])
        self.assertEqual(self.app.state["history_seq"], before + 1)
        self.assertIn("history_clear", [name for name, _ in self.events])

    def test_empty_command_is_rejected_without_history(self):
        self.assertEqual(self.app.start_request("   ", source="typed"), {"ok": False, "error": "empty command"})
        self.assertEqual(self.app.history_snapshot()["entries"], [])
        self.assertEqual(self.app.state["history_seq"], 0)

    def test_cancel_during_sending_marks_entry_cancelled(self):
        self.assertTrue(self.app.start_request("make it blue", source="typed")["ok"])
        gen = self.app._request_gen
        self.assertGreater(gen, 0)
        self.app.cancel_pending()
        self.assertEqual(self.app.state["mode"], "idle")
        self.assertEqual(self.app.state["command"], "")
        self.assertEqual(self.app.state["status"], server.IDLE_STATUS)
        self.assertFalse(self.app.flow_busy)
        self.assertGreater(self.app._request_gen, gen)
        row = self.app.history_snapshot()["entries"][0]
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["error"], "")
        self.assertEqual(row["reply"], "")
        self.assertEqual(row["changed"], [])
        self.assertIn("request_cancelled", [name for name, _ in self.events])
        # The cancelled worker can no longer finish the state or the entry.
        self.app.succeed("late", 3, gen=gen)
        self.app.fail("late error", gen=gen)
        self.assertEqual(self.app.state["mode"], "idle")
        self.assertEqual(self.app.history_snapshot()["entries"][0]["status"], "cancelled")


class HistoryEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, _ = make_app(self.tmp.name)
        self._prev = server.SERVER
        server.SERVER = self.app
        self.httpd = server.Server(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server.SERVER = self._prev
        self.tmp.cleanup()

    def test_history_and_clear_over_http(self):
        self.app.start_request("make it teal", source="typed")
        with urlopen(f"http://127.0.0.1:{self.port}/api/history", timeout=3) as resp:
            data = json.loads(resp.read().decode())
        self.assertTrue(data["ok"])
        self.assertEqual(data["entries"][0]["command"], "make it teal")
        self.assertGreaterEqual(data["seq"], 1)
        req = Request(
            f"http://127.0.0.1:{self.port}/api/history/clear",
            data=b"{}", method="POST", headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=3) as resp:
            res = json.loads(resp.read().decode())
        self.assertTrue(res["ok"])
        with urlopen(f"http://127.0.0.1:{self.port}/api/history", timeout=3) as resp:
            data = json.loads(resp.read().decode())
        self.assertEqual(data["entries"], [])

    def test_unknown_post_404(self):
        req = Request(
            f"http://127.0.0.1:{self.port}/api/nope",
            data=b"{}", method="POST", headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as cm:
            urlopen(req, timeout=3)
        self.assertEqual(cm.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
