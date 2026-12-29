#!/usr/bin/env python3
"""Unit tests for safe undo of the last site change (typed + history)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import history  # noqa: E402
import server  # noqa: E402
import tern  # noqa: E402
import undo  # noqa: E402

SITE_URL = "http://127.0.0.1:4181/sky.html"


class CommandIntentTests(unittest.TestCase):
    def test_undo_phrases(self):
        for phrase in [
            "undo", "Undo that", "undo this", "undo it", "undo the last change",
            "undo last change", "undo last edit", "undo the change", "revert that",
            "revert the last change", "roll back that", "rollback it", "put it back",
            "put that back", "please undo that", "Undo that!", "  undo   that. ",
        ]:
            with self.subTest(phrase=phrase):
                self.assertTrue(undo.is_undo_command(phrase))

    def test_normal_commands_are_not_undo(self):
        for phrase in [
            "", "  ", None, "make the button blue", "undo the button color change",
            "add an undo button", "revert the hero to red", "put the heading there",
            "make the text bigger",
        ]:
            with self.subTest(phrase=phrase):
                self.assertFalse(undo.is_undo_command(phrase))


def write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


class SnapshotTests(unittest.TestCase):
    def test_captures_text_files_and_skips_other_content(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root / "sky.html", "<h1>Hi</h1>")
            write(root / "sky.css", "body{}")
            write(root / "assets" / "app.js", "console.log(1)")
            write(root / "a" / "b" / "deep.css", "deep")  # too deep
            write(root / "assets" / "hero.webp", "binary-ish")
            write(root / ".hidden.css", "hidden")
            write(root / "node_modules" / "x.js", "js")
            write(root / "sky.css.swp", "swap")
            (root / "bad.css").write_bytes(b"\xff\xfe\x00not utf8")
            snap = undo.snapshot_text(str(root))
            self.assertIn("sky.html", snap)
            self.assertIn("sky.css", snap)
            self.assertIn("assets/app.js", snap)
            self.assertNotIn("a/b/deep.css", snap)
            self.assertNotIn("assets/hero.webp", snap)
            self.assertNotIn(".hidden.css", snap)
            self.assertNotIn("node_modules/x.js", snap)
            self.assertNotIn("sky.css.swp", snap)
            self.assertNotIn("bad.css", snap)
            self.assertEqual(snap["sky.css"]["text"], "body{}")

    def test_missing_root_or_caps(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertIsNone(undo.snapshot_text(str(root / "nope")))
            self.assertIsNone(undo.snapshot_text(""))
            for i in range(5):
                write(root / f"f{i}.html", "<p>x</p>")
            snap = undo.snapshot_text(str(root), max_files=2)
            self.assertEqual(len(snap), 2)
            snap = undo.snapshot_text(str(root), max_file_bytes=3)
            self.assertEqual(snap, {})


class BuildRecordTests(unittest.TestCase):
    def snap(self, files: dict[str, str]) -> dict:
        import hashlib
        return {
            p: {"sha": hashlib.sha256(t.encode()).hexdigest(), "text": t}
            for p, t in files.items()
        }

    def test_records_only_changed_files(self):
        before = self.snap({"sky.css": "a", "index.html": "same"})
        after = self.snap({"sky.css": "b", "index.html": "same", "new.js": "n"})
        rec = undo.build_record(before, after, record_id="r1", cwd="/site", site=SITE_URL,
                                command="make  it blue", target="FDE")
        self.assertEqual(rec["id"], "r1")
        self.assertEqual(rec["command"], "make it blue")
        self.assertEqual(rec["target"], "FDE")
        self.assertEqual(rec["cwd"], os.path.normpath("/site"))
        self.assertEqual(rec["undone_at"], "")
        by_path = {f["path"]: f for f in rec["files"]}
        self.assertEqual(set(by_path), {"sky.css", "new.js"})
        self.assertEqual(by_path["sky.css"]["before"], "a")
        self.assertEqual(by_path["sky.css"]["after_sha"], after["sky.css"]["sha"])
        self.assertIsNone(by_path["new.js"]["before"])
        self.assertEqual(by_path["new.js"]["after_sha"], after["new.js"]["sha"])

    def test_deleted_file_keeps_before_content(self):
        before = self.snap({"old.js": "code"})
        after = self.snap({})
        rec = undo.build_record(before, after, cwd="/site")
        self.assertEqual(rec["files"], [{"path": "old.js", "before": "code", "after_sha": None}])
        self.assertTrue(rec["id"])

    def test_no_change_or_missing_snapshots_return_none(self):
        before = self.snap({"sky.css": "a"})
        self.assertIsNone(undo.build_record(before, self.snap({"sky.css": "a"})))
        self.assertIsNone(undo.build_record(None, before))
        self.assertIsNone(undo.build_record(before, None))

    def test_oversized_record_returns_none(self):
        before = self.snap({"sky.css": "x" * 40})
        after = self.snap({"sky.css": "y"})
        with mock.patch.object(undo, "MAX_RECORD_BYTES", 10):
            self.assertIsNone(undo.build_record(before, after))


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, files, cwd=None):
        return {"id": "r1", "cwd": str(cwd or self.root), "files": files}

    def test_restores_modified_added_and_deleted_files(self):
        write(self.root / "sky.css", "after-css")
        write(self.root / "added.js", "new file")
        # deleted.html was removed by the change
        css_sha = undo._sha((self.root / "sky.css").read_bytes())
        added_sha = undo._sha((self.root / "added.js").read_bytes())
        rec = self.record([
            {"path": "sky.css", "before": "before-css", "after_sha": css_sha},
            {"path": "added.js", "before": None, "after_sha": added_sha},
            {"path": "deleted.html", "before": "<p>gone</p>", "after_sha": None},
        ])
        res = undo.restore_record(str(self.root), rec)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["files"], ["sky.css", "added.js", "deleted.html"])
        self.assertEqual((self.root / "sky.css").read_text(), "before-css")
        self.assertFalse((self.root / "added.js").exists())
        self.assertEqual((self.root / "deleted.html").read_text(), "<p>gone</p>")

    def test_refuses_when_a_file_changed_since(self):
        write(self.root / "sky.css", "user changed again")
        rec = self.record([
            {"path": "sky.css", "before": "before-css", "after_sha": "deadbeef"},
        ])
        res = undo.restore_record(str(self.root), rec)
        self.assertFalse(res["ok"])
        self.assertIn("sky.css", res["error"])
        self.assertIn("changed since", res["error"])
        self.assertEqual((self.root / "sky.css").read_text(), "user changed again")

    def test_refuses_when_added_file_was_recreated(self):
        write(self.root / "added.js", "someone recreated it")
        rec = self.record([{"path": "added.js", "before": None, "after_sha": None}])
        res = undo.restore_record(str(self.root), rec)
        self.assertFalse(res["ok"])
        self.assertIn("added.js", res["error"])

    def test_missing_root_and_damaged_records(self):
        rec = self.record([{"path": "sky.css", "before": "x", "after_sha": None}])
        self.assertFalse(undo.restore_record(str(self.root / "nope"), rec)["ok"])
        self.assertFalse(undo.restore_record("", rec)["ok"])
        self.assertFalse(undo.restore_record(str(self.root), self.record([]))["ok"])
        self.assertFalse(undo.restore_record(str(self.root), self.record([{"nope": 1}]))["ok"])
        write(self.root / "fresh.css", "after")
        damaged = self.record([
            {"path": "fresh.css", "before": 123,
             "after_sha": undo._sha((self.root / "fresh.css").read_bytes())},
        ])
        res = undo.restore_record(str(self.root), damaged)
        self.assertFalse(res["ok"])
        self.assertIn("damaged", res["error"])

    def test_unsafe_paths_rejected(self):
        for bad in ["../outside/x.css", "/etc/passwd", "a//b.css", "a/./b.css", "a\\b.css"]:
            with self.subTest(bad=bad):
                res = undo.restore_record(str(self.root), self.record(
                    [{"path": bad, "before": "x", "after_sha": None}]
                ))
                self.assertFalse(res["ok"])
                self.assertIn("unsafe", res["error"])
        with tempfile.TemporaryDirectory() as d2:
            outside = Path(d2)
            write(outside / "x.css", "out")
            link = self.root / "link"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                return
            res = undo.restore_record(str(self.root), self.record(
                [{"path": "link/x.css", "before": "x", "after_sha": None}]
            ))
            self.assertFalse(res["ok"])
            self.assertIn("unsafe", res["error"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "undo.json"

    def tearDown(self):
        self.tmp.cleanup()

    def rec(self, rid, cwd="/site/a", files=None):
        return {"id": rid, "cwd": cwd, "ts": undo.utcnow(), "site": SITE_URL,
                "command": rid, "target": "FDE",
                "files": files or [{"path": "sky.css", "before": "a", "after_sha": "b"}],
                "undone_at": ""}

    def test_add_order_cap_persist_and_get(self):
        s = undo.Store(self.path, limit=3)
        for rid in ["a", "b", "c", "d"]:
            s.add(self.rec(rid))
        records = s.records()
        self.assertEqual([r["id"] for r in records], ["d", "c", "b"])
        again = undo.Store(self.path, limit=3)
        self.assertEqual([r["id"] for r in again.records()], ["d", "c", "b"])
        self.assertEqual(again.get("c")["id"], "c")
        self.assertIsNone(again.get("missing"))
        # Re-adding an id replaces it instead of duplicating.
        s.add(self.rec("b", files=[{"path": "x.css", "before": None, "after_sha": None}]))
        self.assertEqual([r["id"] for r in s.records()], ["b", "d", "c"])
        self.assertEqual(s.get("b")["files"][0]["path"], "x.css")

    def test_latest_for_cwd_and_mark_undone(self):
        s = undo.Store(self.path)
        s.add(self.rec("old", cwd="/site/a/"))
        s.add(self.rec("other", cwd="/site/b"))
        s.add(self.rec("new", cwd="/site/a"))
        self.assertEqual(s.latest_for("/site/a")["id"], "new")
        self.assertEqual(s.latest_for("/site/a/")["id"], "new")
        self.assertEqual(s.latest_for("/site/b")["id"], "other")
        self.assertIsNone(s.latest_for(""))
        self.assertIsNone(s.latest_for("/elsewhere"))
        marked = s.mark_undone("new")
        self.assertTrue(marked["undone_at"])
        # latest_for still returns the newest record (now marked undone).
        self.assertEqual(s.latest_for("/site/a")["id"], "new")
        self.assertTrue(s.latest_for("/site/a")["undone_at"])
        self.assertIsNone(s.mark_undone("missing"))

    def test_corrupt_and_malformed_store(self):
        self.assertEqual(undo.Store(self.path).records(), [])
        self.path.write_text("{broken")
        self.assertEqual(undo.Store(self.path).records(), [])
        self.path.write_text(json.dumps({"not": "a list"}))
        self.assertEqual(undo.Store(self.path).records(), [])
        self.path.write_text(json.dumps([
            {"id": "ok", "cwd": "/s", "files": []},
            {"id": "bad-files", "cwd": "/s", "files": "nope"},
            {"no_id": True}, "junk",
        ]))
        self.assertEqual([r["id"] for r in undo.Store(self.path).records()], ["ok"])


def make_app(tmpdir: str, cwd: str = "") -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.config = {"prompt_template": "{command}", "error_hold_ms": 0, "done_hold_ms": 0}
    app.lock = threading.RLock()
    app.log_lock = threading.Lock()
    app.clients = []
    app.clients_lock = threading.Lock()
    app.flow_busy = False
    app._idle_gen = 0
    app._site_user_locked = False
    app.history = history.History(Path(tmpdir) / "history.json")
    app.history_seq = 0
    app._history_entry_id = ""
    app.undo = undo.Store(Path(tmpdir) / "undo.json")
    events: list = []
    app.log = lambda event, **fields: events.append((event, fields))
    app._schedule_idle = lambda ms: None
    app.state = {
        "mode": "idle",
        "site": {"url": SITE_URL, "title": "T", "project": "p", "reachable": True, "cwd": cwd},
        "target": {"pane": 42, "label": "FDE", "project": "p"},
        "command": "", "reply": "", "error": "", "status": "",
        "activity": "", "elapsed": 0, "started_at": None,
        "reload_seq": 0, "version": "test", "ui_version": "x",
        "history_seq": 0, "updated_at": "",
    }
    return app, events


class ServerUndoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.site = Path(self.tmp.name) / "site"
        write(self.site / "sky.css", "body { color: red; }\n")
        write(self.site / "index.html", "<h1>Hi</h1>\n")
        self.app, self.events = make_app(self.tmp.name, cwd=str(self.site))
        self.chosen = {
            "pane": 42, "title": "FDE: test", "program": "omp", "kind": "agent",
            "state": "idle", "last_message": "old", "window": "", "cwd": "/home",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def base_patches(self):
        ctx = {"url": SITE_URL, "title": "T", "project": "p", "reachable": True,
               "cwd": str(self.site)}
        self.app._resolve_site = lambda: (SITE_URL, ctx)
        self.app._route_site = lambda ctx, agents: (
            dict(self.chosen), [], "sticky", {"pane": 42, "pinned": False}
        )
        self.app._target_payload = lambda agent, ctx, source: {
            "pane": 42, "label": "FDE", "project": "p", "window": "",
            "pinned": False, "sticky": True,
        }

    def fake_ask(self, pane, prompt, **kw):
        write(self.site / "sky.css", "body { color: blue; }\n")
        write(self.site / "extra.js", "console.log('new');\n")
        return {"ok": True, "status": "accepted"}

    def fake_list_agents(self):
        calls = self.counts
        calls["list"] += 1
        if calls["list"] == 1:
            return [dict(self.chosen, state="idle")]
        if calls["list"] == 2:
            return [dict(self.chosen, state="working")]
        return [dict(self.chosen, state="idle", last_message="Made it blue")]

    def run_turn(self):
        self.base_patches()
        self.counts = {"list": 0}
        entry = self.app.history.start("make it blue", source="typed")
        self.app._history_entry_id = entry["id"]
        self.app.flow_busy = True
        self.app.state.update(mode="sending", command="make it blue", started_at=time.time())
        with mock.patch.object(tern, "list_agents", side_effect=self.fake_list_agents), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "bridge_ask", side_effect=self.fake_ask), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            self.app._request_worker("make it blue")
        return entry

    def wait_for(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def wait_mode(self, mode, timeout=3.0):
        def settled():
            with self.app.lock:
                return self.app.state["mode"] == mode and not self.app.flow_busy
        return self.wait_for(settled, timeout)

    def test_turn_records_undo_and_typed_undo_restores(self):
        entry = self.run_turn()
        self.assertEqual(self.app.state["mode"], "done")
        self.assertEqual(self.app.state["reply"], "Made it blue")
        self.assertEqual(self.app.state["changed"], ["extra.js", "sky.css"])
        records = self.app.undo.records()
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["id"], entry["id"])
        self.assertEqual([f["path"] for f in rec["files"]], ["extra.js", "sky.css"])
        self.assertIn("undo_saved", [name for name, _ in self.events])

        snap = self.app.history_snapshot()
        row = snap["entries"][0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["changed"], ["extra.js", "sky.css"])
        self.assertTrue(row.get("can_undo"))
        self.assertFalse(row.get("undone"))

        reload_before = self.app.state["reload_seq"]
        self.assertTrue(self.app.start_request("undo that", source="typed")["ok"])
        self.assertTrue(self.wait_mode("done"))
        self.assertEqual((self.site / "sky.css").read_text(), "body { color: red; }\n")
        self.assertFalse((self.site / "extra.js").exists())
        self.assertIn("Undid the last change", self.app.state["reply"])
        self.assertIn("sky.css", self.app.state["reply"])
        self.assertEqual(self.app.state["changed"], [])
        self.assertGreater(self.app.state["reload_seq"], reload_before)
        self.assertTrue(self.app.undo.records()[0]["undone_at"])
        self.assertIn("undo", [name for name, _ in self.events])

        rows = {r["command"]: r for r in self.app.history_snapshot()["entries"]}
        self.assertEqual(rows["undo that"]["status"], "done")
        self.assertEqual(rows["undo that"]["changed"], [])
        self.assertEqual(rows["make it blue"]["changed"], ["extra.js", "sky.css"])
        self.assertTrue(rows["make it blue"].get("undone"))
        self.assertFalse(rows["make it blue"].get("can_undo"))

    def test_turn_without_file_changes_reports_empty_changed(self):
        self.base_patches()
        self.counts = {"list": 0}
        entry = self.app.history.start("say hi", source="typed")
        self.app._history_entry_id = entry["id"]
        self.app.flow_busy = True
        self.app.state.update(mode="sending", command="say hi", started_at=time.time(),
                              changed=["stale.css"])
        with mock.patch.object(tern, "list_agents", side_effect=self.fake_list_agents), \
                mock.patch.object(tern, "get_transcript", return_value=[]), \
                mock.patch.object(tern, "bridge_ask", return_value={"ok": True, "status": "accepted"}), \
                mock.patch.object(tern, "save_last_site", return_value=None):
            self.app._request_worker("say hi")
        self.assertEqual(self.app.state["mode"], "done")
        self.assertEqual(self.app.state["changed"], [])
        row = self.app.history_snapshot()["entries"][0]
        self.assertEqual(row["changed"], [])
        self.assertEqual(self.app.undo.records(), [])

    def test_capture_undo_without_snapshot_returns_empty(self):
        self.assertEqual(self.app._capture_undo(None, str(self.site), SITE_URL, "c", "FDE"), [])
        self.assertEqual(self.app._capture_undo({}, "", SITE_URL, "c", "FDE"), [])
        self.assertEqual(self.app._capture_undo({}, str(self.site), SITE_URL, "c", "FDE"), [])

    def test_second_undo_reports_already_undone(self):
        self.run_turn()
        self.assertTrue(self.app.start_request("undo", source="typed")["ok"])
        self.assertTrue(self.wait_mode("done"))
        self.app.start_request("undo", source="typed")
        self.assertTrue(self.wait_mode("error"))
        self.assertIn("already undone", self.app.state["error"])

    def test_undo_refuses_when_files_changed_since(self):
        self.run_turn()
        write(self.site / "sky.css", "body { color: green; }\n")
        self.app._undo_worker(None)
        self.assertEqual(self.app.state["mode"], "error")
        self.assertIn("sky.css", self.app.state["error"])
        self.assertIn("changed since", self.app.state["error"])
        self.assertEqual((self.site / "sky.css").read_text(), "body { color: green; }\n")
        self.assertEqual(self.app.undo.records()[0]["undone_at"], "")

    def test_undo_without_record_or_site(self):
        self.app._undo_worker(None)
        self.assertEqual(self.app.state["mode"], "error")
        self.assertIn("Nothing to undo", self.app.state["error"])
        self.app.state["mode"] = "sending"
        self.app.state["site"]["cwd"] = ""
        self.app._undo_worker(None)
        self.assertIn("No website", self.app.state["error"])

    def test_undo_by_record_id_targets_its_own_site(self):
        other = Path(self.tmp.name) / "other"
        write(other / "sky.css", "after")
        sha = undo._sha((other / "sky.css").read_bytes())
        self.app.undo.add({
            "id": "other-1", "cwd": str(other), "site": SITE_URL, "command": "c",
            "target": "FDE", "ts": undo.utcnow(), "undone_at": "",
            "files": [{"path": "sky.css", "before": "before", "after_sha": sha}],
        })
        # Current site is a different directory; explicit id still targets `other`.
        self.app._undo_worker("other-1")
        self.assertEqual(self.app.state["mode"], "done")
        self.assertEqual((other / "sky.css").read_text(), "before")
        self.assertEqual(self.app.state["reply"], "Undid the last change — reverted sky.css.")

    def test_undo_is_busy_aware_and_empty_command_still_rejected(self):
        self.assertEqual(self.app.start_request("  ")["error"], "empty command")
        self.app.flow_busy = True
        self.assertEqual(self.app.start_request("undo that"), {"ok": False, "error": "busy"})
        self.assertFalse(self.app.undo.records())


class UndoEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.site = Path(self.tmp.name) / "site"
        write(self.site / "sky.css", "after")
        sha = undo._sha((self.site / "sky.css").read_bytes())
        self.app, _ = make_app(self.tmp.name, cwd=str(self.site))
        self.app.undo.add({
            "id": "rec1", "cwd": str(self.site), "site": SITE_URL, "command": "make it blue",
            "target": "FDE", "ts": undo.utcnow(), "undone_at": "",
            "files": [{"path": "sky.css", "before": "before", "after_sha": sha}],
        })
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

    def post(self, path, payload):
        req = Request(
            f"http://127.0.0.1:{self.port}{path}", data=json.dumps(payload).encode(),
            method="POST", headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode())

    def test_post_undo_by_id_and_history_annotations(self):
        self.app.history.start("make it blue", source="typed")
        rows = self.app.history_snapshot()["entries"]
        entry_id = rows[0]["id"]
        # Align the undo record id with the history entry id so it is annotated.
        rec = self.app.undo.records()[0]
        self.app.undo.add(dict(rec, id="rec1", ts="old"))
        self.app.undo.add(dict(rec, id=entry_id))
        res = self.post("/api/undo", {"id": entry_id})
        self.assertTrue(res["ok"])
        deadline = time.time() + 3
        while time.time() < deadline:
            with self.app.lock:
                if self.app.state["mode"] in ("done", "error") and not self.app.flow_busy:
                    break
            time.sleep(0.02)
        with self.app.lock:
            mode, err = self.app.state["mode"], self.app.state.get("error")
        self.assertEqual(mode, "done", err)
        self.assertEqual((self.site / "sky.css").read_text(), "before")
        data = json.loads(urlopen(f"http://127.0.0.1:{self.port}/api/history", timeout=3).read())
        by_cmd = {e["command"]: e for e in data["entries"]}
        self.assertTrue(by_cmd["make it blue"].get("undone"))

    def test_post_undo_busy_returns_409(self):
        self.app.flow_busy = True
        req = Request(
            f"http://127.0.0.1:{self.port}/api/undo", data=b"{}",
            method="POST", headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as cm:
            urlopen(req, timeout=3)
        self.assertEqual(cm.exception.code, 409)
        self.assertEqual(json.loads(cm.exception.read().decode())["error"], "busy")


if __name__ == "__main__":
    unittest.main(verbosity=2)
