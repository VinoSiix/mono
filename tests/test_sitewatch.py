#!/usr/bin/env python3
"""Unit tests for site directory watching: snapshots, debounce, site_seq."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402
import sitewatch  # noqa: E402


def write(path: Path, body: str, mtime_ns: int = 1_700_000_000_000_000_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    # Small ticks are offsets off a real epoch base: Windows clamps pre-epoch
    # values and rounds timestamps to 100 ns, so 10 ns and 20 ns would collide.
    if mtime_ns < 10**15:
        mtime_ns = 1_700_000_000_000_000_000 + mtime_ns * 1_000_000
    os.utime(path, ns=(mtime_ns, mtime_ns))


class SnapshotTests(unittest.TestCase):
    def test_captures_root_and_one_subdir_level(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root / "sky.html", "<html/>", 10)
            write(root / "assets" / "hero.png", "img", 20)
            write(root / "a" / "b" / "deep.css", "x", 30)
            snap = sitewatch.snapshot(str(root))
            self.assertEqual(set(snap), {"sky.html", os.path.join("assets", "hero.png")})
            self.assertEqual(snap["sky.html"][1], len("<html/>"))

    def test_ignores_vcs_hidden_caches_and_swaps(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root / "sky.css", "body{}", 10)
            write(root / ".git" / "HEAD", "ref", 10)
            write(root / ".env", "secret", 10)
            write(root / "node_modules" / "pkg.js", "js", 10)
            write(root / "assets" / ".DS_Store", "x", 10)
            write(root / "sky.css.swp", "swap", 10)
            write(root / "tmp.tmp", "x", 10)
            snap = sitewatch.snapshot(str(root))
            self.assertEqual(set(snap), {"sky.css"})

    def test_mtime_and_size_changes_are_visible(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root / "sky.css", "a", 10)
            before = sitewatch.snapshot(str(root))
            write(root / "sky.css", "a", 20)
            after_mtime = sitewatch.snapshot(str(root))
            self.assertNotEqual(before, after_mtime)
            write(root / "sky.css", "longer", 20)
            after_size = sitewatch.snapshot(str(root))
            self.assertNotEqual(after_mtime, after_size)

    def test_missing_or_non_directory_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertIsNone(sitewatch.snapshot(str(root / "nope")))
            write(root / "file.txt", "x", 10)
            self.assertIsNone(sitewatch.snapshot(str(root / "file.txt")))
            self.assertIsNone(sitewatch.snapshot(""))

    def test_file_cap_bounds_the_scan(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(10):
                write(root / f"f{i}.html", "x", 10 + i)
            snap = sitewatch.snapshot(str(root), max_files=3)
            self.assertEqual(len(snap), 3)
            self.assertEqual(set(snap), {"f0.html", "f1.html", "f2.html"})

    def test_diff_paths_reports_added_removed_modified(self):
        before = {"a.css": (1, 5), "b.html": (1, 5), "old.js": (1, 5)}
        after = {"a.css": (1, 5), "b.html": (2, 5), "new.js": (3, 9)}
        self.assertEqual(sitewatch.diff_paths(before, after), ["b.html", "new.js", "old.js"])


class FakeSnap:
    def __init__(self, data: dict | None) -> None:
        self.data = data

    def __call__(self, root: str):
        if self.data is None:
            return None
        return dict(self.data)


class SiteWatcherTests(unittest.TestCase):
    def test_first_poll_seeds_without_reporting(self):
        snap = FakeSnap({"index.html": (1, 10)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        self.assertIsNone(w.poll("/site", now=0.0))
        self.assertIsNone(w.poll("/site", now=1.0))
        self.assertIsNone(w.poll("/site", now=5.0))

    def test_change_reports_once_after_writes_settle(self):
        snap = FakeSnap({"index.html": (1, 10)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        w.poll("/site", now=0.0)
        snap.data["index.html"] = (2, 10)
        self.assertIsNone(w.poll("/site", now=1.0))  # first sighting: pending
        self.assertIsNone(w.poll("/site", now=1.5))  # still within debounce
        self.assertEqual(w.poll("/site", now=2.1), ["index.html"])
        self.assertIsNone(w.poll("/site", now=3.0))  # already handled

    def test_continued_writes_reset_the_debounce(self):
        snap = FakeSnap({"sky.css": (1, 10)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        w.poll("/site", now=0.0)
        snap.data["sky.css"] = (2, 10)
        self.assertIsNone(w.poll("/site", now=1.0))
        snap.data["sky.css"] = (3, 10)
        self.assertIsNone(w.poll("/site", now=2.0))  # digest changed → restart
        self.assertIsNone(w.poll("/site", now=2.5))
        self.assertEqual(w.poll("/site", now=3.1), ["sky.css"])

    def test_change_reverted_before_settle_reports_nothing(self):
        snap = FakeSnap({"sky.css": (1, 10)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        w.poll("/site", now=0.0)
        snap.data["sky.css"] = (2, 10)
        self.assertIsNone(w.poll("/site", now=1.0))
        snap.data["sky.css"] = (1, 10)
        self.assertIsNone(w.poll("/site", now=1.5))
        self.assertIsNone(w.poll("/site", now=4.0))

    def test_switching_directory_reseeds_without_reporting(self):
        snap = FakeSnap({"index.html": (1, 10)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        w.poll("/site-a", now=0.0)
        snap.data["index.html"] = (2, 10)
        w.poll("/site-a", now=1.0)
        self.assertIsNone(w.poll("/site-b", now=2.0))  # new baseline
        self.assertIsNone(w.poll("/site-b", now=3.5))
        snap.data["other.css"] = (7, 4)
        self.assertIsNone(w.poll("/site-b", now=4.0))
        self.assertEqual(w.poll("/site-b", now=5.1), ["other.css"])

    def test_missing_directory_resets_and_reseeds(self):
        snap = FakeSnap({"a.css": (1, 1)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        w.poll("/site", now=0.0)
        snap.data = None
        self.assertIsNone(w.poll("/site", now=1.0))
        snap.data = {"a.css": (1, 1), "b.css": (2, 2)}
        self.assertIsNone(w.poll("/site", now=2.0))  # reseeds, no false bump
        self.assertIsNone(w.poll("/site", now=4.0))

    def test_empty_root_is_never_watched(self):
        snap = FakeSnap({"a.css": (1, 1)})
        w = sitewatch.SiteWatcher(debounce=1.0, snapshot_fn=snap)
        self.assertIsNone(w.poll("", now=0.0))
        self.assertIsNone(w.poll("", now=1.0))

    def test_real_directory_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root / "sky.css", "body{color:red}", 1_700_000_000_000_000_000)
            w = sitewatch.SiteWatcher(debounce=0.8)
            self.assertIsNone(w.poll(str(root), now=0.0))
            write(root / "sky.css", "body{color:blue}", 1_700_000_001_000_000_000)
            self.assertIsNone(w.poll(str(root), now=1.0))
            self.assertEqual(w.poll(str(root), now=1.9), ["sky.css"])


def make_app(cwd: str, snap_fn) -> tuple[server.TernVoice, list]:
    app = server.TernVoice.__new__(server.TernVoice)
    app.lock = threading.RLock()
    app.clients = []
    app.viewer_beats = {}
    app.clients_lock = threading.Lock()
    events: list = []
    app.log = lambda event, **fields: events.append((event, fields))
    app.state = {
        "site": {"url": "http://127.0.0.1:4181/sky.html", "title": "", "project": "",
                 "reachable": True, "cwd": cwd},
        "target": None,
        "site_seq": 0,
        "updated_at": "",
    }
    app.site_watch = sitewatch.SiteWatcher(debounce=0.8, snapshot_fn=snap_fn)
    return app, events


class ServerSiteWatchTests(unittest.TestCase):
    def test_watch_bumps_site_seq_once_and_publishes(self):
        snap = FakeSnap({"sky.css": (1, 10)})
        app, events = make_app("/site", snap)
        q = app.add_client()
        self.assertFalse(app.watch_site_once(now=0.0))
        self.assertTrue(q.empty())
        snap.data["sky.css"] = (2, 10)
        self.assertFalse(app.watch_site_once(now=1.0))
        self.assertTrue(app.watch_site_once(now=1.9))
        self.assertEqual(app.state["site_seq"], 1)
        self.assertEqual(events, [("site_changed", {"seq": 1, "count": 1, "files": ["sky.css"]})])
        data = json.loads(q.get_nowait())
        self.assertEqual(data["site_seq"], 1)
        self.assertFalse(app.watch_site_once(now=2.5))
        self.assertEqual(app.state["site_seq"], 1)
        self.assertTrue(q.empty())

    def test_site_switch_during_scan_discards_stale_bump(self):
        snap = FakeSnap({"old.css": (1, 10)})
        app, events = make_app("/old", snap)
        app.watch_site_once(now=0.0)
        snap.data["old.css"] = (2, 10)
        app.watch_site_once(now=1.0)
        app.state["site"]["cwd"] = "/new"  # user/site switch before settle
        self.assertFalse(app.watch_site_once(now=1.9))
        self.assertEqual(app.state["site_seq"], 0)
        self.assertEqual(events, [])
        snap.data["new.css"] = (3, 5)
        self.assertFalse(app.watch_site_once(now=2.5))  # seeds new baseline
        snap.data["new.css"] = (4, 5)
        app.watch_site_once(now=3.0)
        self.assertTrue(app.watch_site_once(now=3.9))
        self.assertEqual(app.state["site_seq"], 1)
        self.assertEqual(events[-1][1]["files"], ["new.css"])

    def test_no_cwd_does_nothing(self):
        snap = FakeSnap({"a.css": (1, 1)})
        app, events = make_app("", snap)
        self.assertFalse(app.watch_site_once(now=0.0))
        self.assertFalse(app.watch_site_once(now=1.0))
        self.assertEqual(app.state["site_seq"], 0)
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
