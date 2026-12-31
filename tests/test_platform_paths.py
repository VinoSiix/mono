#!/usr/bin/env python3
"""Cross-platform discovery and launch: macOS / Windows path roots, CLI
lookup outside PATH, Windows shim command lines and the SQLite URI form."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import sessions as hs  # noqa: E402


class PlatformPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-plat-"))
        self.empty_path = str(self.tmp / "empty-path")
        os.makedirs(self.empty_path, exist_ok=True)
        self._p_home = mock.patch.object(hs, "HOME", self.tmp)
        self._p_home.start()
        self.addCleanup(self._p_home.stop)

    def _env(self, **extra):
        env = dict(os.environ)
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"):
            env.pop(key, None)
        env.update({
            "PATH": self.empty_path,
            "COMSPEC": "C:\\Windows\\system32\\cmd.exe",
        })
        env.update(extra)
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_roots_per_os(self):
        self._env()
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(hs._app_support(), self.tmp / ".config")
            self.assertEqual(hs._local_data(), self.tmp / ".local" / "share")
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(hs._app_support(), self.tmp / "Library" / "Application Support")
            self.assertEqual(hs._local_data(), self.tmp / "Library" / "Application Support")
        with mock.patch.object(sys, "platform", "win32"):
            ws = self.tmp / "AppData" / "Roaming"
            ls = self.tmp / "AppData" / "Local"
            with mock.patch.dict(os.environ, {"APPDATA": str(ws), "LOCALAPPDATA": str(ls)}):
                self.assertEqual(hs._app_support(), ws)
                self.assertEqual(hs._local_data(), ls)

    def test_find_bin_windows_npm_shim(self):
        self._env()
        npm = self.tmp / "AppData" / "Roaming" / "npm"
        npm.mkdir(parents=True)
        shim = npm / "claude.cmd"
        shim.write_text("@echo off\n")
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(hs.shutil, "which", return_value=None), \
                mock.patch.dict(os.environ, {"APPDATA": str(self.tmp / "AppData" / "Roaming")}):
            found = hs._find_bin("claude")
        self.assertEqual(Path(found), shim)

    def test_find_bin_unix_local_bin(self):
        self._env()
        local = self.tmp / ".local" / "bin"
        local.mkdir(parents=True)
        exe = local / "droid"
        exe.write_text("#!/bin/sh\n")
        with mock.patch.object(sys, "platform", "linux"):
            found = hs._find_bin("droid")
        self.assertEqual(Path(found), exe)

    def test_win_cmdline_wraps_batch_shims(self):
        self._env(COMSPEC="C:\\Windows\\system32\\cmd.exe")
        argv = ["C:\\Users\\user\\AppData\\Roaming\\npm\\claude.cmd", "-p", "hello world", "--resume", "abc"]
        with mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(hs._win_cmdline(argv))
        with mock.patch.object(sys, "platform", "win32"):
            line = hs._win_cmdline(argv)
            self.assertIsNotNone(line)
            self.assertTrue(line.startswith('"C:\\Windows\\system32\\cmd.exe" /d /s /c ""'))
            self.assertIn('claude.cmd" -p "hello world" --resume abc"', line)
            # native .exe runs directly, no cmd wrapper
            self.assertIsNone(hs._win_cmdline(["C:\\tools\\droid.exe", "exec"]))
            ps = hs._win_cmdline(["C:\\tools\\tool.ps1", "-x"])
            self.assertIn("powershell", ps)
            # newlines cannot cross cmd /c
            multi = hs._win_cmdline(["C:\\npm\\gemini.cmd", "-p", "one\ntwo"])
            self.assertNotIn("\n", multi)

    def test_sqlite_uri(self):
        db = self.tmp / "x.db"
        db.write_text("")
        uri = hs._sqlite_uri(db)
        self.assertTrue(uri.startswith("file:///"))
        self.assertTrue(uri.endswith("?mode=ro"))
        self.assertIn("?mode=ro&immutable=1", hs._sqlite_uri(db, "mode=ro&immutable=1"))

    def test_opencode_db_from_localappdata_on_windows(self):
        self._env()
        ls = self.tmp / "AppData" / "Local"
        db = ls / "opencode" / "opencode.db"
        db.parent.mkdir(parents=True)
        conn = sqlite3.connect(db)
        conn.execute("create table session_v2 (id text, title text, directory text, "
                     "time_updated integer, parent_id text, time_archived integer)")
        conn.execute("insert into session_v2 values ('s1','Windows session','C:/proj', 1700000000000, null, null)")
        conn.commit()
        conn.close()
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(ls)}), \
                mock.patch.object(hs, "OPENCODE_DB", self.tmp / "missing.db"):
            rows = hs.list_opencode_sessions()
        self.assertEqual([r["title"] for r in rows], ["Windows session"])
        self.assertEqual(rows[0]["cwd"], "C:/proj")

    def _make_goose_db(self, db: Path):
        db.parent.mkdir(parents=True)
        conn = sqlite3.connect(db)
        conn.execute("create table sessions (id text primary key, name text, description text, "
                     "working_dir text, created_at text, updated_at text, "
                     "parent_session_id text, archived_at text)")
        conn.execute("create table messages (id integer primary key, session_id text, role text, "
                     "content_json text, created_timestamp integer)")
        conn.execute("insert into sessions values ('g1','', '', 'C:/proj', "
                     "'2026-12-26 03:00:00','2026-12-26 03:05:00','', null)")
        conn.commit()
        conn.close()

    def test_goose_windows_and_macos_locations(self):
        self._env()
        win_db = self.tmp / "AppData" / "Roaming" / "Block" / "goose" / "data" / "sessions" / "sessions.db"
        self._make_goose_db(win_db)
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"APPDATA": str(self.tmp / "AppData" / "Roaming")}):
            rows = hs.list_goose_sessions()
        self.assertEqual([r["id"] for r in rows], ["g1"])

        mac_db = self.tmp / "Library" / "Application Support" / "goose" / "sessions" / "sessions.db"
        self._make_goose_db(mac_db)
        win_db.unlink()
        with mock.patch.object(sys, "platform", "darwin"):
            rows = hs.list_goose_sessions()
        self.assertEqual([r["id"] for r in rows], ["g1"])

    def test_crush_projects_json_from_appdata(self):
        self._env()
        data_dir = self.tmp / "crushdata"
        data_dir.mkdir()
        conn = sqlite3.connect(data_dir / "crush.db")
        conn.execute("create table sessions (id text primary key, parent_session_id text, "
                     "title text, updated_at integer, created_at integer)")
        conn.execute("insert into sessions values ('c1', null, 'Win crush', 1798249000, 1798248000)")
        conn.commit()
        conn.close()
        cfg = self.tmp / "AppData" / "Roaming" / "crush"
        cfg.mkdir(parents=True)
        (cfg / "projects.json").write_text(json.dumps(
            {"projects": [{"path": "C:/proj", "data_dir": str(data_dir)}]}))
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"APPDATA": str(self.tmp / "AppData" / "Roaming")}):
            rows = hs.list_crush_sessions()
        self.assertEqual([(r["id"], r["title"], r["cwd"]) for r in rows],
                         [("c1", "Win crush", "C:/proj")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
