#!/usr/bin/env python3
"""Cross-platform desktop installer helpers (desktop/install_desktop.py)."""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path, PurePosixPath
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import install_desktop  # noqa: E402


class DesktopInstallerTests(unittest.TestCase):
    def test_posix_launcher_execs_venv_python(self):
        text = install_desktop.posix_launcher(Path("/opt/venv/bin/python"), Path("/opt/mono"))
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn('exec "/opt/venv/bin/python" "/opt/mono/desktop/mono_desktop.py" "$@"', text)

    def test_windows_launcher_quotes_paths(self):
        text = install_desktop.windows_launcher(Path(r"C:\v\python.exe"), Path(r"C:\mono"))
        # pythonw.exe: GUI subsystem, no console window, survives the
        # launching terminal closing
        self.assertIn(r'start "" "C:\v\pythonw.exe" "C:\mono\desktop\mono_desktop.py" %*', text)
        self.assertTrue(text.endswith("\r\n"))

    def test_applet_script_escapes_path_for_applescript(self):
        # PurePosixPath keeps the input identical on every host OS
        self.assertEqual(install_desktop._as_script(PurePosixPath('/a"b\\c')),
                         '/a\\"b\\\\c')

    def test_linux_launchers(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            launchers = install_desktop._install_launchers(
                Path("/venv/bin/python"), Path("/repo"), dry=False,
                home=home, platform="linux")
            launcher = home / ".local" / "bin" / "mono-desktop"
            self.assertEqual(launchers, [launcher])
            self.assertTrue(launcher.is_file())
            if os.name != "nt":
                self.assertTrue(os.access(launcher, os.X_OK))
            self.assertIn("/venv/bin/python", launcher.read_text(encoding="utf-8"))
            self.assertFalse((home / "Applications").exists())

    def test_macos_applet_wraps_launcher_and_is_background(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(list(cmd))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            with mock.patch.object(install_desktop.subprocess, "run", fake_run):
                launchers = install_desktop._install_launchers(
                    Path("/venv/bin/python"), Path("/repo"), dry=False,
                    home=home, platform="darwin")
            app = home / "Applications" / "Mono.app"
            self.assertIn(app, launchers)
            self.assertTrue((home / ".local" / "bin" / "mono-desktop").is_file())
            osacompile = [c for c in calls if c and c[0] == "osacompile"]
            self.assertEqual(len(osacompile), 1)
            self.assertIn(">/dev/null 2>&1 &\"", osacompile[0][-1])
            # the launcher path is embedded AppleScript-escaped; on hosts
            # whose paths contain backslashes the raw string never appears
            self.assertIn(
                install_desktop._as_script(home / ".local" / "bin" / "mono-desktop"),
                osacompile[0][-1])
            buddy = [c for c in calls if "PlistBuddy" in " ".join(c)]
            self.assertEqual(len(buddy), 1)
            self.assertIn("LSUIElement", " ".join(buddy[0]))

    def test_windows_launchers(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            local = home / "AppData" / "Local"
            (local / "Microsoft" / "WindowsApps").mkdir(parents=True)
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}):
                launchers = install_desktop._install_launchers(
                    Path(r"C:\v\python.exe"), Path(r"C:\repo"), dry=False,
                    home=home, platform="win32")
            primary = local / "Programs" / "Mono" / "mono-desktop.cmd"
            in_path = local / "Microsoft" / "WindowsApps" / "mono-desktop.cmd"
            self.assertEqual(launchers, [primary, in_path])
            for p in (primary, in_path):
                self.assertTrue(p.is_file())
                text = p.read_text(encoding="utf-8")
                self.assertIn(r"C:\v\pythonw.exe", text)
                self.assertIn("%*", text)

    def test_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            buf = io.StringIO()
            with mock.patch.object(install_desktop.Path, "home", return_value=home), \
                 redirect_stdout(buf):
                code = install_desktop.main(["--dry-run", "--no-deps"])
            self.assertEqual(code, 0)
            self.assertIn("[dry-run]", buf.getvalue())
            self.assertEqual(list(home.rglob("*")), [])
            self.assertFalse((home / ".config").exists())

    def test_desktop_packages_are_just_pyside(self):
        self.assertEqual(install_desktop.DESKTOP_PACKAGES, ("PySide6-Essentials",))

    def test_pyside_slim_keeps_only_the_runtime_parts(self):
        import pyside_slim

        with tempfile.TemporaryDirectory() as td:
            venv = Path(td) / "venv"
            pyside = venv / "Lib" / "site-packages" / "PySide6"
            files = [
                "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "QtQml.pyd", "QtQuick.pyd",
                "QtNetwork.pyd", "QtOpenGL.pyd", "QtTest.pyd", "QtSql.pyd", "QtSvg.pyd",
                "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Qml.dll", "Qt6Quick.dll",
                "Qt6OpenGL.dll", "Qt6Network.dll", "Qt6QuickTemplates2.dll",
                "Qt6Designer.dll", "Qt6Sql.dll", "msvcp140.dll", "pyside6.abi3.dll",
                "opengl32sw.dll", "assistant.exe", "QtCore.pyi",
                "resources/icudtl.dat", "translations/qt_de.qm", "metatypes/x.json",
                "qml/QtQuick/Controls/Basic/Button.qml", "qml/QtQuick/Controls/Material/M.qml",
                "qml/QtQuick/Controls/qmldir", "qml/QtQuick/VirtualKeyboard/v.qml",
                "qml/QtQuick/Layouts/qmldir", "qml/QtQml/qmldir",
                "plugins/platforms/qwindows.dll", "plugins/platforms/qdirect2d.dll",
                "plugins/sqldrivers/qsqlite.dll", "plugins/imageformats/qico.dll",
                "plugins/imageformats/qjpeg.dll",
            ]
            for rel in files:
                f = pyside / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"x" * 16)
            removed = pyside_slim.slim(venv)
            self.assertGreater(removed, 0)
            for rel in ("QtCore.pyd", "QtQuick.pyd", "QtOpenGL.pyd",
                        "Qt6Core.dll", "Qt6Quick.dll", "Qt6OpenGL.dll",
                        "msvcp140.dll", "pyside6.abi3.dll",
                        "qml/QtQuick/Controls/Basic/Button.qml",
                        "qml/QtQuick/Controls/qmldir",
                        "plugins/platforms/qwindows.dll",
                        "plugins/imageformats/qico.dll"):
                self.assertTrue((pyside / rel).is_file(), rel)
            for rel in ("QtSql.pyd", "Qt6Designer.dll", "Qt6Sql.dll", "opengl32sw.dll",
                        "assistant.exe", "QtCore.pyi", "resources/icudtl.dat",
                        "translations/qt_de.qm", "metatypes/x.json",
                        "qml/QtQuick/Controls/Material/M.qml",
                        "qml/QtQuick/VirtualKeyboard/v.qml",
                        "plugins/platforms/qdirect2d.dll",
                        "plugins/sqldrivers/qsqlite.dll",
                        "plugins/imageformats/qjpeg.dll"):
                self.assertFalse((pyside / rel).exists(), rel)


class BootstrapResumeTests(unittest.TestCase):
    """A crawling bootstrap download retries on a fresh connection and
    resumes from where it stalled instead of starting over."""

    @unittest.skipIf(sys.platform == "win32",
                     "the standalone python bootstrap is POSIX-only")
    def test_crawl_retries_with_range_resume(self):
        import tarfile
        import io as _io
        import install_desktop as idm

        raw = _io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tf:
            info = tarfile.TarInfo("python/x")
            body = b"x" * 30000
            info.size = len(body)
            tf.addfile(info, _io.BytesIO(body))
            # the bootstrap only execs once the interpreter is really there
            interp = tarfile.TarInfo("python/bin/python3.12")
            interp.size = 1
            tf.addfile(interp, _io.BytesIO(b"#"))
        payload = raw.getvalue()

        clock = [0.0]

        class FakeTime:
            @staticmethod
            def time():
                return clock[0]

        class FakeResp:
            def __init__(self, chunks, status=200):
                self.chunks = list(chunks)
                self.status = status

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n):
                # one fake-clock tick per read forces the 5 s rate window
                clock[0] += 5.0
                return self.chunks.pop(0) if self.chunks else b""

        head = payload[:16]
        # one slow chunk trips the <5 KB/s crawl check at the first tick
        resp1 = FakeResp([head])
        resp2 = FakeResp([payload[16:], b""], status=206)
        seen_ranges = []

        def _urlopen(req, timeout=None):
            seen_ranges.append(req.get_header("Range"))
            return resp1 if len(seen_ranges) == 1 else resp2

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.object(idm, "runtime_dir", return_value=root), \
                 mock.patch.object(idm, "time", FakeTime), \
                 mock.patch.object(idm.urllib.request, "urlopen",
                                   side_effect=_urlopen), \
                 mock.patch.object(idm.os, "execve",
                                   side_effect=SystemExit(42)), \
                 mock.patch.dict(os.environ, {"MONO_BOOTSTRAP_DONE": ""}):
                with self.assertRaises(SystemExit) as caught:
                    idm._bootstrap_python([])
            self.assertEqual(caught.exception.code, 42)
            self.assertEqual(seen_ranges, [None, "bytes=16-"])
            self.assertTrue((root / "python" / "x").is_file())


if __name__ == "__main__":
    unittest.main()


class LaunchOverlayTests(unittest.TestCase):
    def test_skips_when_instance_already_running(self):
        with mock.patch.object(install_desktop, "_overlay_running",
                               return_value=True), \
             mock.patch.object(install_desktop.subprocess, "Popen") as popen:
            self.assertEqual(install_desktop._launch_overlay(), "")
            popen.assert_not_called()

    def test_macos_launches_app_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "Applications" / "Mono.app").mkdir(parents=True)
            with mock.patch.object(Path, "home", return_value=home), \
                 mock.patch.object(install_desktop.sys, "platform", "darwin"), \
                 mock.patch.object(install_desktop, "_overlay_running",
                                   return_value=False), \
                 mock.patch.object(install_desktop.subprocess, "Popen") as popen:
                msg = install_desktop._launch_overlay()
            self.assertIn("launched", msg)
            self.assertEqual(popen.call_args.args[0][0], "open")
            self.assertIn("Mono.app", popen.call_args.args[0][1])

    def test_linux_launches_launcher_detached(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            with mock.patch.object(Path, "home", return_value=home), \
                 mock.patch.object(install_desktop.sys, "platform", "linux"), \
                 mock.patch.object(install_desktop, "_overlay_running",
                                   return_value=False), \
                 mock.patch.object(install_desktop.subprocess, "Popen") as popen:
                msg = install_desktop._launch_overlay()
            self.assertIn("launched", msg)
            argv = popen.call_args.args[0]
            self.assertTrue(argv[0].endswith("mono-desktop"))
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
