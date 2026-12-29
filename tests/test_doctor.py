#!/usr/bin/env python3
"""Unit tests for `mono doctor` checks and install.sh idempotency."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import doctor  # noqa: E402
from doctor import FAIL, OK, WARN  # noqa: E402


def base_cfg(**over):
    cfg = {
        "host": "127.0.0.1",
        "port": 4182,
        "site_url": None,
    }
    cfg.update(over)
    return cfg


class FakeEnv(doctor.Env):
    def __init__(self, home=None):
        super().__init__(home=home or Path("/tmp/fake-home"))
        self.commands = {}
        self.json = {}
        self.metas = {}
        self.browsers = "/usr/bin/brave"
        self.which_map = {"tern": "/usr/bin/tern"}

    def run(self, argv, timeout=5.0):
        key = tuple(argv)
        if key in self.commands:
            value = self.commands[key]
            if isinstance(value, Exception):
                raise value
            return value
        return 127, "", f"{argv[0]}: command not found"

    def get_json(self, url, timeout=2.5):
        return self.json.get(url, (False, None, "connection refused"))

    def site_meta(self, url, timeout=3.0):
        return self.metas.get(url, {"reachable": False})

    def which(self, name):
        return self.which_map.get(name)

    def is_file(self, path):
        return False

    def find_browser(self):
        return self.browsers


class HelperTests(unittest.TestCase):
    def test_decode_modmask_and_label(self):
        self.assertEqual(doctor.decode_modmask(72), ["Super", "Alt"])
        self.assertEqual(doctor.decode_modmask(65), ["Super", "Shift"])
        self.assertEqual(doctor.decode_modmask("bad"), [])
        self.assertEqual(
            doctor.binding_label({"modmask": 65, "key": "M"}), "Super+Shift+M"
        )


class ConfigCheckTests(unittest.TestCase):
    def test_missing_config_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = doctor.check_config(base_cfg(), Path(tmp) / "config.json")
        self.assertEqual(r["status"], WARN)
        self.assertIn("defaults", r["detail"])
        self.assertIn("config.example.json", r["hint"])

    def test_invalid_json_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{not json")
            r = doctor.check_config(base_cfg(), p)
        self.assertEqual(r["status"], FAIL)
        self.assertIn("not valid JSON", r["detail"])
        self.assertTrue(r["hint"])

    def test_non_object_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("[]")
            r = doctor.check_config(base_cfg(), p)
        self.assertEqual(r["status"], FAIL)

    def test_bad_values_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{}")
            cfg = base_cfg(port=0)
            r = doctor.check_config(cfg, p)
        self.assertEqual(r["status"], FAIL)
        self.assertIn("port", r["detail"])

    def test_valid_config_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{}")
            r = doctor.check_config(base_cfg(), p)
        self.assertEqual(r["status"], OK)


class ServiceCheckTests(unittest.TestCase):
    def test_tern_missing_or_failing(self):
        env = FakeEnv()
        env.which_map = {}
        # a missing bridge CLI is optional here, not a failure
        self.assertEqual(doctor.check_tern(env)[0]["status"], WARN)
        env = FakeEnv()
        env.commands[("tern", "agents", "--all-windows", "--json")] = (1, "", "socket down")
        r, agents = doctor.check_tern(env)
        self.assertEqual(r["status"], FAIL)
        self.assertIn("socket down", r["detail"])
        self.assertEqual(agents, [])

    def test_tern_bad_json(self):
        env = FakeEnv()
        env.commands[("tern", "agents", "--all-windows", "--json")] = (0, "nope", "")
        r, _ = doctor.check_tern(env)
        self.assertEqual(r["status"], FAIL)

    def test_tern_ok_lists_agents(self):
        env = FakeEnv()
        env.commands[("tern", "agents", "--all-windows", "--json")] = (
            0, json.dumps([{"pane": 1}, {"pane": 2}]), ""
        )
        r, agents = doctor.check_tern(env)
        self.assertEqual(r["status"], OK)
        self.assertIn("2 agent", r["detail"])
        self.assertEqual(len(agents), 2)

    def test_plugin_missing_not_ready_and_ready(self):
        env = FakeEnv()
        env.commands[("tern", "plugin", "list")] = (0, "other 0.1 ready\n", "")
        r = doctor.check_plugin(env)
        self.assertEqual(r["status"], FAIL)
        self.assertIn("not loaded", r["detail"])
        self.assertIn("plugin link", r["hint"])

        env.commands[("tern", "plugin", "list")] = (
            0, "vino-voice-bridge 0.1.0 Shell Bridge — loading\n", ""
        )
        self.assertEqual(doctor.check_plugin(env)["status"], FAIL)

        env.commands[("tern", "plugin", "list")] = (
            0, "vino-voice-bridge 0.1.0 Shell Bridge — 0 blocks ready\n", ""
        )
        r = doctor.check_plugin(env)
        self.assertEqual(r["status"], OK)
        self.assertIn("ready", r["detail"])

    def test_plugin_command_failure(self):
        env = FakeEnv()
        env.commands[("tern", "plugin", "list")] = (127, "", "tern: not found")
        r = doctor.check_plugin(env)
        self.assertEqual(r["status"], FAIL)

    def test_backend_failure_and_reachable(self):
        env = FakeEnv()
        r, state = doctor.check_backend(base_cfg(), env, sleep=lambda _s: None)
        self.assertEqual(r["status"], FAIL)
        self.assertEqual(state, {})
        self.assertIn("mono open", r["hint"])

        env.json["http://127.0.0.1:4182/api/health"] = (
            True, {"ok": True, "mode": "idle"}, ""
        )
        env.json["http://127.0.0.1:4182/api/state"] = (
            True, {"mode": "idle",
                   "site": {"url": "http://127.0.0.1:4181/sky.html"}}, ""
        )
        r, state = doctor.check_backend(base_cfg(), env, sleep=lambda _s: None)
        self.assertEqual(r["status"], OK)
        self.assertIn("idle", r["detail"])
        self.assertEqual(state["site"]["url"], "http://127.0.0.1:4181/sky.html")

    def test_backend_retry_recovers_after_boot_race(self):
        class BootRaceEnv(FakeEnv):
            def __init__(self):
                super().__init__()
                self.health_calls = 0

            def get_json(self, url, timeout=2.5):
                if url.endswith("/api/health"):
                    self.health_calls += 1
                    if self.health_calls <= 2:
                        return (False, None, "connection refused")
                return super().get_json(url, timeout)

        env = BootRaceEnv()
        env.json["http://127.0.0.1:4182/api/health"] = (
            True, {"ok": True, "mode": "idle"}, ""
        )
        r, _state = doctor.check_backend(base_cfg(), env,
                                         sleep=lambda _s: None)
        self.assertEqual(r["status"], OK)
        self.assertEqual(env.health_calls, 3)

    def test_backend_retry_gives_up_then_fails(self):
        env = FakeEnv()
        r, _state = doctor.check_backend(base_cfg(), env,
                                         sleep=lambda _s: None)
        self.assertEqual(r["status"], FAIL)
        self.assertIn("mono open", r["hint"])


class RoutingCheckTests(unittest.TestCase):
    def test_no_site_warns(self):
        r = doctor.check_routing({})
        self.assertEqual(r["status"], WARN)
        self.assertIn("no site", r["detail"])

    def test_site_without_target_warns(self):
        r = doctor.check_routing({"site": {"url": "http://127.0.0.1:4181/sky.html"}})
        self.assertEqual(r["status"], WARN)
        self.assertIn("no agent matched", r["detail"])
        self.assertIn("target chip", r["hint"])

    def test_target_modes(self):
        state = {
            "site": {"url": "http://127.0.0.1:4181/sky.html"},
            "target": {"pane": 42, "label": "DEMO", "project": "demo-site"},
        }
        r = doctor.check_routing(state)
        self.assertEqual(r["status"], OK)
        self.assertIn("DEMO · demo-site — automatic (pane 42)", r["detail"])

        state["target"]["sticky"] = True
        self.assertIn("sticky", doctor.check_routing(state)["detail"])

        state["target"].update({"sticky": True, "pinned": True})
        self.assertIn("pinned", doctor.check_routing(state)["detail"])

        state["target"] = {"pane": 7}
        r = doctor.check_routing(state)
        self.assertEqual(r["status"], OK)
        self.assertIn("agent", r["detail"])
        self.assertNotIn("None", r["detail"])

    def test_happy_env_has_target(self):
        env = FakeEnv()
        env.json["http://127.0.0.1:4182/api/health"] = (
            True, {"ok": True, "mode": "idle"}, ""
        )
        env.json["http://127.0.0.1:4182/api/state"] = (
            True, {
                "mode": "idle",
                "site": {"url": "http://127.0.0.1:4181/sky.html"},
                "target": {"pane": 42, "label": "DEMO", "project": "demo-site"},
            }, ""
        )
        results = doctor.run_checks(base_cfg(), env)
        by_id = {r["id"]: r for r in results}
        self.assertEqual(by_id["routing"]["status"], OK)
        self.assertIn("DEMO", by_id["routing"]["detail"])


class SiteBrowserTests(unittest.TestCase):
    def test_site_states(self):
        env = FakeEnv()
        self.assertEqual(doctor.check_site(base_cfg(), {}, env)["status"], WARN)
        env.metas["http://127.0.0.1:4181/sky.html"] = {"reachable": False}
        self.assertEqual(
            doctor.check_site(base_cfg(), {"site": {"url": "http://127.0.0.1:4181/sky.html"}}, env)["status"],
            FAIL,
        )
        env.metas["http://127.0.0.1:4181/sky.html"] = {"reachable": True, "title": "My Site"}
        r = doctor.check_site(base_cfg(), {"site": {"url": "http://127.0.0.1:4181/sky.html"}}, env)
        self.assertEqual(r["status"], OK)
        self.assertIn("My Site", r["detail"])

class BindingViewerTests(unittest.TestCase):
    def binds(self):
        return json.dumps([
            {"modmask": 72, "key": "O", "description": "Mono"},
            {"modmask": 64, "key": "Q", "description": "Terminal"},
        ])

    def test_bindings_ok(self):
        env = FakeEnv()
        env.which_map = {"hyprctl": "/usr/bin/hyprctl"}
        env.commands[("hyprctl", "binds", "-j")] = (0, self.binds(), "")
        r = doctor.check_bindings(env)
        self.assertEqual(r["status"], OK)
        self.assertIn("Super+Alt+O open", r["detail"])

    def test_bindings_missing_fail(self):
        env = FakeEnv()
        env.which_map = {"hyprctl": "/usr/bin/hyprctl"}
        partial = json.dumps([
            {"modmask": 64, "key": "Q", "description": "Terminal"},
        ])
        env.commands[("hyprctl", "binds", "-j")] = (0, partial, "")
        r = doctor.check_bindings(env)
        self.assertEqual(r["status"], FAIL)
        self.assertIn("Mono", r["detail"])
        self.assertIn("re-add the binds", r["hint"])

    def test_bindings_no_hyprctl_warns(self):
        env = FakeEnv()
        env.which_map = {}
        self.assertEqual(doctor.check_bindings(env)["status"], WARN)

    def test_viewer_open_and_closed(self):
        env = FakeEnv()
        env.which_map = {"hyprctl": "/usr/bin/hyprctl"}
        env.commands[("hyprctl", "clients", "-j")] = (
            0, json.dumps([{"class": "mono", "title": "Mono — Sky"}]), ""
        )
        self.assertEqual(doctor.check_viewer(env)["status"], OK)
        env.commands[("hyprctl", "clients", "-j")] = (
            0, json.dumps([{"class": "firefox", "title": "Docs"}]), ""
        )
        r = doctor.check_viewer(env)
        self.assertEqual(r["status"], WARN)
        self.assertIn("Super+Alt+O", r["hint"])


class RunChecksTests(unittest.TestCase):
    def happy_env(self):
        env = FakeEnv()
        env.commands[("tern", "agents", "--all-windows", "--json")] = (0, "[]", "")
        env.commands[("tern", "plugin", "list")] = (
            0, "vino-voice-bridge 0.1.0 Shell Bridge — 0 blocks ready\n", ""
        )
        env.json["http://127.0.0.1:4182/api/health"] = (
            True, {"ok": True, "mode": "idle"}, ""
        )
        env.json["http://127.0.0.1:4182/api/state"] = (
            True, {"mode": "idle",
                   "site": {"url": "http://127.0.0.1:4181/sky.html"},
                   "target": {"pane": 42, "label": "DEMO", "project": "demo-site"}}, ""
        )
        env.metas["http://127.0.0.1:4181/sky.html"] = {"reachable": True, "title": "Sky"}
        env.which_map.update({"hyprctl": "/usr/bin/hyprctl"})
        env.commands[("hyprctl", "binds", "-j")] = (
            0, json.dumps([
                {"modmask": 72, "key": "O", "description": "Mono"},
            ]), ""
        )
        env.commands[("hyprctl", "clients", "-j")] = (
            0, json.dumps([{"class": "mono", "title": "Mono"}]), ""
        )
        return env

    def test_all_ok_summary_and_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{}")
            results = doctor.run_checks(base_cfg(), self.happy_env(), config_path=p)
        summary = doctor.summarize(results)
        self.assertTrue(summary["ok"], results)
        self.assertEqual(summary["fail"], 0)
        self.assertEqual(summary["warn"], 0)
        self.assertEqual(len(results), 8)
        text = doctor.render(results)
        self.assertIn("[ OK ]", text)
        self.assertIn("8 ok", text)

    def test_failure_summary_and_render_hint(self):
        env = self.happy_env()
        env.json.pop("http://127.0.0.1:4182/api/health")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{}")
            results = doctor.run_checks(base_cfg(), env, config_path=p)
        summary = doctor.summarize(results)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["fail"], 1)
        text = doctor.render(results)
        self.assertIn("[FAIL]", text)
        self.assertIn("-> start it with `mono open`", text)
        self.assertIn("Fix the FAIL items", text)

    def test_tern_down_skips_plugin(self):
        env = self.happy_env()
        env.which_map.pop("tern")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{}")
            results = doctor.run_checks(base_cfg(), env, config_path=p)
        by_id = {r["id"]: r for r in results}
        # absent bridge CLI is optional here; a broken one still fails
        self.assertEqual(by_id["tern"]["status"], WARN)
        self.assertEqual(by_id["plugin"]["status"], WARN)
        self.assertIn("skipped", by_id["plugin"]["detail"])


class InstallIdempotencyTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "install.sh is a POSIX shell installer for Omarchy")
    def test_install_twice_in_temp_home(self):
        script = ROOT / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            home = tmp / "home"
            home.mkdir()
            # the shell-plugin path (and its bridge CLI) only runs on a
            # machine that has the Omarchy shell installed
            (home / ".config" / "omarchy").mkdir(parents=True)
            fakebin = tmp / "bin"
            fakebin.mkdir()
            log = tmp / "tern.log"
            tern = fakebin / "tern"
            tern.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 0\n')
            tern.chmod(0o755)
            env = dict(os.environ, HOME=str(home), MONO_APP=str(ROOT))
            env["PATH"] = f"{fakebin}:{env.get('PATH', '')}"
            # exercise the Omarchy shell-plugin branch on every runner OS;
            # on macOS install.sh would otherwise delegate to the desktop
            # installer and never reach the plugin link/reload calls
            env["MONO_INSTALL_PLATFORM"] = "Linux"
            for _ in range(2):
                proc = subprocess.run(
                    ["bash", str(script)], capture_output=True, text=True,
                    env=env, timeout=20,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            link = home / ".local" / "bin" / "mono"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), (ROOT / "bin" / "mono").resolve())
            cfg = home / ".config" / "mono" / "config.json"
            self.assertTrue(cfg.is_file())
            self.assertTrue((home / ".local" / "state" / "mono" / "bridge").is_dir())
            # User edits must survive a re-install.
            marker = json.loads(cfg.read_text())
            marker["port"] = 4199
            cfg.write_text(json.dumps(marker))
            proc = subprocess.run(
                ["bash", str(script)], capture_output=True, text=True,
                env=env, timeout=20,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(json.loads(cfg.read_text())["port"], 4199)
            calls = log.read_text().splitlines()
            self.assertGreaterEqual(
                sum(1 for c in calls if c.startswith(f"plugin link {ROOT / 'tern-plugin'}")), 2
            )
            self.assertGreaterEqual(
                sum(1 for c in calls if c == "plugin reload vino-voice-bridge"), 2
            )


if __name__ == "__main__":
    unittest.main()
