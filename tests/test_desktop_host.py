#!/usr/bin/env python3
"""Desktop host helpers: paste writes and tray/hotkey hooks import cleanly."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import helpers  # noqa: E402
import mono_desktop  # noqa: E402


class DesktopHostHelpers(unittest.TestCase):
    def test_write_paste_saves_exact_utf8_text(self):
        with tempfile.TemporaryDirectory() as td:
            text = "café — line 1\nline 2\n"
            p = helpers.write_paste(text, home=Path(td))
            self.assertTrue(p.is_file())
            self.assertEqual(p.parent, Path(td) / ".local" / "state" / "mono" / "pastes")
            self.assertEqual(p.read_text(encoding="utf-8"), text)

    def test_setup_tray_and_hotkeys_skip_gracefully_without_tools(self):
        class DummyApp:
            def quit(self):
                pass

            def allWindows(self):
                return []

        # Missing Qt widgets / pynput: both return None instead of raising.
        with mock.patch.dict(sys.modules, {"PySide6.QtGui": None, "PySide6.QtWidgets": None}):
            self.assertIsNone(mono_desktop._setup_tray(DummyApp()))
        with mock.patch.dict(sys.modules, {"pynput": None}):
            self.assertIsNone(mono_desktop._setup_hotkeys(DummyApp()))

    def test_tray_icon_assets_present(self):
        tray = Path(mono_desktop.ROOT) / "assets" / "tray"
        for name in ("mono-tray.png", "mono-tray.ico", "mono-trayTemplate.png"):
            p = tray / name
            self.assertTrue(p.is_file(), p)
            self.assertGreater(p.stat().st_size, 200)
        # the .ico carries real multi-resolution frames (16 px tray size up)
        import struct
        data = (tray / "mono-tray.ico").read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = set()
        for i in range(count):
            w, h = data[6 + i * 16], data[6 + i * 16 + 1]
            sizes.add((w or 256, h or 256))
        self.assertIn((16, 16), sizes)
        self.assertIn((32, 32), sizes)

    def test_tray_trigger_sets_property_on_mono_root(self):
        class PanelWindow:
            def __init__(self):
                self._root = mock.Mock()

        class Other:
            _root = mock.Mock()

        other, panel = Other(), PanelWindow()

        class App:
            def allWindows(self):
                return [other, panel]

        app = App()
        self.assertTrue(mono_desktop._tray_trigger(app, "trayAddRequested"))
        panel._root.setProperty.assert_called_once_with("trayAddRequested", True)
        other._root.setProperty.assert_not_called()

        class Empty:
            def allWindows(self):
                return []

        self.assertFalse(mono_desktop._tray_trigger(Empty(), "trayAskRequested"))


if __name__ == "__main__":
    unittest.main()
