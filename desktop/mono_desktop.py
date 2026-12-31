#!/usr/bin/env python3
"""Mono desktop overlay host — run Mono on macOS, Windows or Linux.

The Omarchy plugin runs Mono inside Quickshell (Wayland). This host runs the
same QML (plugin/vinosiix.mono/Mono.qml + MonoCore.qml) under PySide6's
QtQuick with small Quickshell-compatible shim types (desktop/qshim_*.py) and
cross-platform attachment probes (desktop/helpers.py).

Usage:
  python3 desktop/mono_desktop.py                  # overlay + backend
  python3 desktop/mono_desktop.py --no-backend     # assume backend is up
  python3 desktop/mono_desktop.py --smoke out.png  # render one frame, exit

Requirements: Python 3.11+ and PySide6 (`pip install PySide6-Essentials`).
The backend is started automatically if 127.0.0.1:4182/api/health is down.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = Path(__file__).resolve().parent
# Only the Basic QtQuick Controls style is needed (and shipped after trimming).
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")
sys.path.insert(0, str(DESKTOP))
sys.path.insert(0, str(ROOT / "backend"))



def _backend_ok(timeout: float = 0.6) -> bool:
    # http.client, not urllib: proxies from the environment must not be
    # consulted for a loopback probe (CI runners sometimes export them)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 4182, timeout=timeout)
        conn.request("GET", "/api/health")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return 200 <= resp.status < 400
    except Exception:
        return False


def _start_backend() -> subprocess.Popen | None:
    """Start backend/server.py if it is not already answering."""
    if _backend_ok():
        return None
    state_dir = Path.home() / ".local" / "state" / "mono"
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    log_path = state_dir / "desktop-backend.log"
    try:
        log = open(log_path, "ab")
    except OSError:
        log = subprocess.DEVNULL  # type: ignore[assignment]
    env = dict(os.environ)
    env.setdefault("MONO_APP", str(ROOT))
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "backend" / "server.py")],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if _backend_ok(0.4):
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    return proc


def _stop_backend(proc) -> None:
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _toggle_overlay(app) -> None:
    wins = list(app.allWindows())
    if not wins:
        return
    visible = any(w.isVisible() for w in wins)
    for w in wins:
        w.setVisible(not visible)


def _tray_icon():
    """Mono's orb glyph as the tray / app icon (assets/tray)."""
    from PySide6.QtGui import QIcon
    tray = ROOT / "assets" / "tray"
    if sys.platform == "darwin":
        # macOS menu bar: monochrome template image (the system tints it
        # for light/dark bars)
        tpl = tray / "mono-trayTemplate.png"
        if tpl.is_file():
            icon = QIcon(str(tpl))
            try:
                icon.setIsMask(True)
            except Exception:
                pass
            return icon
    elif os.name == "nt":
        ico = tray / "mono-tray.ico"
        if ico.is_file():
            return QIcon(str(ico))
    png = tray / "mono-tray.png"
    if png.is_file():
        return QIcon(str(png))
    fallback = ROOT / "docs" / "screenshots" / "mono-orb.png"
    return QIcon(str(fallback)) if fallback.is_file() else QIcon()


def _tray_trigger(app, prop: str) -> bool:
    """Flip a one-shot trigger property on the primary MonoCore root."""
    for w in app.allWindows() or []:
        if type(w).__name__ != "PanelWindow":
            continue
        root = getattr(w, "_root", None)
        if root is None:
            continue
        try:
            root.setProperty(prop, True)
            return True
        except Exception:
            return False
    return False


def _setup_tray(app):
    """System tray menu (macOS menu bar / Windows tray): mono actions + quit."""
    try:
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu, QSystemTrayIcon
    except Exception:
        return None
    try:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        icon = _tray_icon()
        tray = QSystemTrayIcon(icon, app)
        menu = QMenu()
        act_ask = menu.addAction("Ask Mono")
        act_ask.triggered.connect(lambda: _tray_trigger(app, "trayAskRequested"))
        act_settings = menu.addAction("Open settings")
        act_settings.triggered.connect(
            lambda: _tray_trigger(app, "traySettingsRequested"))
        act_add = menu.addAction("Add Mono")
        act_add.triggered.connect(lambda: _tray_trigger(app, "trayAddRequested"))
        menu.addSeparator()
        act_quit = menu.addAction("Quit Mono")
        act_quit.triggered.connect(app.quit)
        tray.setContextMenu(menu)
        tray.setToolTip("Mono — desktop assistant")
        if sys.platform != "darwin":
            # macOS opens the context menu on a status-item click by itself;
            # Windows/Linux need the left click forwarded to it
            def _on_activated(reason):
                if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                              QSystemTrayIcon.ActivationReason.DoubleClick):
                    menu.popup(QCursor.pos())
            tray.activated.connect(_on_activated)
        tray.show()
        return tray
    except Exception:
        return None


def _setup_hotkeys(app):
    """Optional global hotkeys via pynput (skipped when unavailable).

    Same chords as the Omarchy binds: <cmd>+<alt>+m shows/hides the overlay.
    """
    try:
        from pynput import keyboard
    except Exception:
        return None
    try:
        mapping = {
            "<cmd>+<alt>+m": lambda: _toggle_overlay(app),
        }
        hotkey_loop = keyboard.GlobalHotKeys(mapping)
        hotkey_loop.daemon = True
        hotkey_loop.start()
        return hotkey_loop
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Mono desktop overlay host")
    ap.add_argument("--no-backend", action="store_true",
                    help="do not start the local backend if it is down")
    ap.add_argument("--smoke", metavar="PNG",
                    help="render one frame headlessly to PNG, report QML errors and exit")
    ap.add_argument("--no-tray", action="store_true",
                    help="do not add the system tray icon")
    args = ap.parse_args()

    # MonoCore.qml switches its Linux-only shell helpers (Hyprland cursor
    # reader, wl-paste clipboard, ffprobe shell one-liners) to this host's
    # cross-platform equivalents when MONO_DESKTOP=1.
    os.environ["MONO_DESKTOP"] = "1"
    os.environ["MONO_HELPERS"] = str(DESKTOP / "helpers.py")
    os.environ["MONO_PYTHON"] = sys.executable

    backend_proc = None
    if not args.no_backend:
        backend_proc = _start_backend()
        if not _backend_ok(1.0):
            print("[mono-desktop] backend did not start (see desktop-backend.log)",
                  file=sys.stderr, flush=True)
            try:
                log_path = Path.home() / ".local" / "state" / "mono" / "desktop-backend.log"
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
                if tail.strip():
                    print(tail, file=sys.stderr, flush=True)
            except OSError:
                pass
            if backend_proc is not None:
                print(f"[mono-desktop] backend pid {backend_proc.pid} poll={backend_proc.poll()}",
                      file=sys.stderr, flush=True)
            _stop_backend(backend_proc)
            if args.smoke:
                return 1

    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtWidgets import QApplication

    # register the Quickshell-compatible QML types before importing the QML
    import qshim_core  # noqa: F401
    import qshim_io  # noqa: F401
    import qshim_wayland  # noqa: F401

    # QApplication (not QGuiApplication): the tray menu uses QSystemTrayIcon
    # and QMenu from QtWidgets, which abort the process under a bare
    # QGuiApplication (confirmed on Windows: BEX64 in Qt6Core on startup).
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Mono")
    try:
        app.setWindowIcon(_tray_icon())
    except Exception:
        pass

    engine = QQmlApplicationEngine()
    engine.addImportPath(str(DESKTOP / "qml"))

    warnings: list[str] = []

    def _on_warnings(ws):
        for w in ws:
            text = w.toString()
            warnings.append(text)
            print(f"[mono-desktop] QML: {text}", file=sys.stderr, flush=True)

    engine.warnings.connect(_on_warnings)
    engine.load(QUrl.fromLocalFile(str(ROOT / "plugin" / "vinosiix.mono" / "Mono.qml")))

    tray_icon = None
    hotkeys = None

    def _cleanup() -> None:
        _stop_backend(backend_proc)

    if args.smoke:
        out_png = Path(args.smoke)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        started = time.time()
        state = {"done": False}

        def _grab(win, path: Path) -> dict:
            img = win.grabWindow()
            ok = img.save(str(path))
            painted = 0
            try:
                for y in range(0, img.height(), 4):
                    for x in range(0, img.width(), 4):
                        if img.pixelColor(x, y).alpha() > 0:
                            painted += 1
            except Exception:
                painted = -1
            return {"size": [img.width(), img.height()], "saved": bool(ok),
                    "png": str(path), "painted_samples": painted}

        def _qml_bad() -> list[str]:
            keys = ("TypeError", "ReferenceError", "is not defined",
                    "Cannot assign", "Unable to assign", "Failed to load",
                    "is unavailable", "SyntaxError")
            return [w for w in warnings if any(k in w for k in keys)]

        def _finish(code: int) -> None:
            state["done"] = True
            _cleanup()
            app.exit(code)

        def _fail(msg: str) -> None:
            print(f"[mono-desktop] smoke: {msg}", file=sys.stderr, flush=True)
            _finish(1)

        def _shoot_open(win, root, first):
            opened = bool(root.property("textOpen"))
            open_png = out_png.with_name(out_png.stem + "-open" + out_png.suffix)
            second = _grab(win, open_png)
            # third stage: the settings card with the session picker, so the
            # row layout is checked headlessly too
            root.setProperty("settingsOpen", True)
            QTimer.singleShot(700, lambda: _shoot_settings(
                win, root, first, second, opened))

        def _shoot_settings(win, root, first, second, opened):
            set_png = out_png.with_name(
                out_png.stem + "-settings" + out_png.suffix)

            def _grab_settings():
                third = _grab(win, set_png)
                _finish_settings(win, root, first, second, opened, third)

            # the session column only renders while a mono row is picking;
            # enter picking so the rows themselves are checked
            root.setProperty("settingsSessionFor", "0")
            QTimer.singleShot(400, _grab_settings)

        def _finish_settings(win, root, first, second, opened, third):
            bad = _qml_bad()
            print(json.dumps({"closed": first, "open": second,
                              "settings": third, "textOpen": opened,
                              "qml_errors": bad[:5]}), flush=True)
            ok = (first["saved"] and first["painted_samples"] > 0
                  and second["saved"] and second["painted_samples"] > 0
                  and third["saved"] and third["painted_samples"] > 0
                  and opened and not bad)
            _finish(0 if ok else 1)

        def _shoot_closed(win, root, cx, cy):
            from PySide6.QtCore import QPoint, Qt
            from PySide6.QtTest import QTest

            first = _grab(win, out_png)
            QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, QPoint(int(cx), int(cy)))
            QTimer.singleShot(700, lambda: _shoot_open(win, root, first))

        def _poll():
            if state["done"]:
                return
            if time.time() - started > 10.0:
                _fail("overlay did not become ready")
                return
            wins = [w for w in app.allWindows() if w.isVisible()]
            if not wins:
                QTimer.singleShot(200, _poll)
                return
            win = wins[0]
            root = getattr(win, "_root", None)
            if root is None or not bool(root.property("stateLoaded")):
                QTimer.singleShot(200, _poll)
                return
            from PySide6.QtGui import QCursor

            cx = float(root.property("effIconX")) + 23.0
            cy = float(root.property("effIconY")) + 23.0
            # look away from the orb so the eyes are visibly tracking
            QCursor.setPos(int(win.x() + win.width() * 0.72),
                           int(win.y() + win.height() * 0.55))
            QTimer.singleShot(350, lambda: _shoot_closed(win, root, cx, cy))

        QTimer.singleShot(200, _poll)
    else:
        app.aboutToQuit.connect(_cleanup)
        if not args.no_tray:
            tray_icon = _setup_tray(app)
        hotkeys = _setup_hotkeys(app)
    code = app.exec()
    if hotkeys is not None:
        try:
            hotkeys.stop()
        except Exception:
            pass
    _cleanup()
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
