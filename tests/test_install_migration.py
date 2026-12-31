#!/usr/bin/env python3
"""install.sh moves installs of the old plugin names to the new ones."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name == "nt", "install.sh is a POSIX script")
@unittest.skipUnless(shutil.which("bash"), "bash is required")
class InstallMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.plugins = self.home / ".config" / "omarchy" / "plugins"
        self.plugins.mkdir(parents=True)
        # Pin Tern's config dir so the test is independent of the platform
        # default (~/.config/tern on Linux, ~/Library/Application Support/Tern
        # on macOS) and of any tern CLI on the runner.
        self.tern_config = self.home / "tern-config"
        self.tern_plugins = self.tern_config / "plugins"
        self.tern_plugins.mkdir(parents=True)
        self.shell_json = self.home / ".config" / "omarchy" / "shell.json"

    def tearDown(self):
        self.tmp.cleanup()

    def run_install(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, HOME=str(self.home), MONO_INSTALL_PLATFORM="Linux")
        env["TERN_CONFIG_DIR"] = str(self.tern_config)
        env.pop("XDG_CONFIG_HOME", None)
        return subprocess.run(
            ["bash", str(ROOT / "install.sh"), *args],
            env=env, capture_output=True, text=True, timeout=60,
        )

    def old_install(self, enabled: bool = True) -> None:
        (self.plugins / "vino.mono").symlink_to(ROOT / "plugin" / "vino.mono")  # dangling, as after an update
        plugins = [{"id": "vino.mono"}] if enabled else []
        self.shell_json.write_text(json.dumps({"version": 1, "plugins": plugins}))
        (self.tern_plugins / "vino-voice-bridge.path").write_text(str(ROOT / "tern-plugin") + "\n")
        state = self.home / ".local" / "state" / "mono"
        state.mkdir(parents=True)
        (state / "keep.txt").write_text("state")

    def test_fresh_install_links_new_names(self):
        proc = self.run_install("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("plugins/vinosiix.mono", proc.stdout)
        self.assertNotIn("vino.mono", proc.stdout)
        proc = self.run_install()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        link = self.plugins / "vinosiix.mono"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(ROOT / "plugin" / "vinosiix.mono"))
        self.assertFalse((self.plugins / "vino.mono").is_symlink())

    def test_migrates_enabled_old_install(self):
        self.old_install(enabled=True)
        proc = self.run_install()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertFalse((self.plugins / "vino.mono").is_symlink())
        self.assertFalse((self.plugins / "vino.mono").exists())
        self.assertTrue((self.plugins / "vinosiix.mono").is_symlink())
        ids = [p["id"] for p in json.loads(self.shell_json.read_text())["plugins"]]
        self.assertEqual(ids, ["vinosiix.mono"])
        self.assertFalse((self.tern_plugins / "vino-voice-bridge.path").exists())
        self.assertEqual((self.home / ".local/state/mono/keep.txt").read_text(), "state")

    def test_migrates_hidden_old_install_without_enabling(self):
        self.old_install(enabled=False)
        proc = self.run_install()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        ids = [p["id"] for p in json.loads(self.shell_json.read_text())["plugins"]]
        self.assertEqual(ids, [])
        self.assertFalse((self.plugins / "vino.mono").is_symlink())

    def test_dry_run_changes_nothing(self):
        self.old_install(enabled=True)
        proc = self.run_install("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("migrating old plugin", proc.stdout)
        self.assertTrue((self.plugins / "vino.mono").is_symlink())
        self.assertTrue((self.tern_plugins / "vino-voice-bridge.path").exists())

    def test_leaves_unrelated_old_named_entries_alone(self):
        other = self.home / "elsewhere"
        other.mkdir()
        (self.plugins / "vino.mono").symlink_to(other)
        proc = self.run_install()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.plugins / "vino.mono").is_symlink())


if __name__ == "__main__":
    unittest.main()
