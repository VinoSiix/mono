"""The Tern window plugin's poller can stall silently; a timed-out bridge
round must reload the plugin once and retry before giving up."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import tern


class BridgeHealTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._old_dir = tern.BRIDGE_DIR
        tern.BRIDGE_DIR = Path(self._tmp.name)
        self._old_heal = tern._bridge_heal
        self._old_gap = tern._BRIDGE_HEAL_GAP
        self._old_run = tern.subprocess.run
        tern._BRIDGE_HEAL_GAP = 0.0

    def tearDown(self):
        tern.BRIDGE_DIR = self._old_dir
        tern._bridge_heal = self._old_heal
        tern._BRIDGE_HEAL_GAP = self._old_gap
        tern.subprocess.run = self._old_run
        self._tmp.cleanup()

    def test_timeout_reloads_plugin_once(self):
        calls = []
        tern._bridge_heal = lambda: calls.append(1) or False
        r = tern._bridge_call({"pane": 1, "text": "hi"}, timeout=0.15)
        self.assertFalse(r["ok"])
        self.assertIn("did not answer", r["error"])
        self.assertEqual(len(calls), 1)

    def test_retry_after_reload_answers(self):
        def fake_heal():
            req = json.loads((tern.BRIDGE_DIR / "req.json").read_text())
            (tern.BRIDGE_DIR / "resp.json").write_text(
                json.dumps({"id": req["id"], "ok": True, "status": "accepted"}))
            return True
        tern._bridge_heal = fake_heal
        r = tern._bridge_call({"pane": 1, "text": "hi"}, timeout=2.0)
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "accepted")
        self.assertFalse((tern.BRIDGE_DIR / "resp.json").exists())

    def test_heal_rate_limited(self):
        ran = []
        class P:
            returncode = 0
        tern.subprocess.run = lambda *a, **k: ran.append(a) or P()
        tern._last_heal = 0.0
        tern._BRIDGE_HEAL_GAP = 60.0
        self.assertTrue(tern._bridge_heal())
        self.assertFalse(tern._bridge_heal())
        self.assertEqual(len(ran), 1)


if __name__ == "__main__":
    unittest.main()