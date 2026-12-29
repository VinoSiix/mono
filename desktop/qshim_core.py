"""Quickshell shim for the standalone Qt desktop host (macOS / Windows / Linux).

Implements the small slice of Quickshell's API that MonoCore.qml and the
spawner need:

* ``Quickshell`` singleton: env(), screens, clipboardItems() (desktop-only
  helper used by MonoCore under MONO_DESKTOP=1).
* ``PanelWindow``: a frameless transparent always-on-top window covering
  the primary screen's available geometry. Quickshell's layer-shell input
  mask is replaced by a hit test against the same Region tree: while the
  pointer is outside every interactive region the window carries
  Qt.WindowTransparentForInput, so clicks fall through to the apps beneath;
  inside a region (the orb, capsule, menus, or the full-screen dismiss layer
  while typing) it accepts input normally.
* ``ExclusionMode`` singleton: enum values PanelWindow accepts.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import (
    Q_ARG, QMetaObject, QObject, Property, QPoint, Q_RETURN_ARG, QTimer, Qt, Signal, Slot,
)
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtQml import QmlElement, QmlSingleton
from PySide6.QtQuick import QQuickWindow

from helpers import write_paste

QML_IMPORT_NAME = "Quickshell"
QML_IMPORT_MAJOR_VERSION = 1


def _screens_payload():
    """Per-screen logical size for MonoCore's layout (available area).

    Uses availableGeometry so the orb sits below the macOS menu bar /
    Windows taskbar instead of hiding behind them; the window covers the
    same rectangle, so layout and pointer coordinates stay aligned.
    """
    app = QGuiApplication.instance()
    if app is None:
        return [{"width": 1280, "height": 720, "name": ""}]
    out = []
    primary = app.primaryScreen()
    screens = [primary] + [s for s in app.screens() if s is not primary]
    for s in screens:
        if s is None:
            continue
        g = s.availableGeometry()
        out.append({
            "width": g.width(),
            "height": g.height(),
            "name": s.name() or "",
        })
    return out or [{"width": 1280, "height": 720, "name": ""}]


@QmlElement
@QmlSingleton
class Quickshell(QObject):
    @Slot(str, result=str)
    def env(self, name: str) -> str:
        if name == "HOME":
            # Path.home() honours $HOME on POSIX and the real profile on
            # Windows (where Git Bash may export a POSIX-style HOME path);
            # forward slashes keep MonoCore's path joins uniform.
            return Path.home().as_posix()
        return os.environ.get(name, "")

    @Property("QVariantList", constant=True)
    def screens(self):
        return _screens_payload()

    @Slot(result="QVariantList")
    def clipboardItems(self):
        """Clipboard image/file list as ATTACH/URIF lines (desktop paste).

        MonoCore calls this instead of the Linux wl-paste Process when
        MONO_DESKTOP=1. Text paste stays native in the text field.
        """
        app = QGuiApplication.instance()
        out: list[str] = []
        if app is None:
            return out
        cb = app.clipboard()
        if cb is None:
            return out
        md = cb.mimeData()
        if md is None:
            return out
        try:
            if md.hasImage():
                img = cb.image()
                if not img.isNull():
                    d = Path.home() / ".local" / "state" / "mono"
                    d.mkdir(parents=True, exist_ok=True)
                    p = d / f"clip-{time.time_ns()}.png"
                    if img.save(str(p), "PNG"):
                        out.append("ATTACH " + p.as_posix())
        except Exception:
            pass
        try:
            if md.hasUrls():
                for u in md.urls():
                    if not u.isLocalFile():
                        continue
                    lp = u.toLocalFile()
                    if lp and os.path.exists(lp):
                        out.append("URIF file://" + Path(lp).as_posix())
        except Exception:
            pass
        return out

    @Slot(result=str)
    def clipboardText(self):
        """Plain clipboard text (desktop paste); empty when there is none."""
        app = QGuiApplication.instance()
        if app is None:
            return ""
        cb = app.clipboard()
        if cb is None:
            return ""
        md = cb.mimeData()
        if md is None or not md.hasText():
            return ""
        try:
            return str(md.text())
        except Exception:
            return ""

    @Slot(str, result=str)
    def savePaste(self, text: str) -> str:
        """Save a big pasted text block as a file the ask can reference."""
        try:
            return write_paste(str(text)).as_posix()
        except Exception:
            return ""


@QmlElement
@QmlSingleton
class ExclusionMode(QObject):
    @Property(int, constant=True)
    def Normal(self):
        return 0

    @Property(int, constant=True)
    def Ignore(self):
        return 1


class _Anchors(QObject):
    """Grouped `anchors` object so JS (`win.anchors.top = true`) works."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._v = {"top": False, "bottom": False, "left": False, "right": False}

    @Property(bool, notify=changed)
    def top(self):
        return self._v["top"]

    @top.setter
    def top(self, v):
        self._v["top"] = bool(v)
        self.changed.emit()

    @Property(bool, notify=changed)
    def bottom(self):
        return self._v["bottom"]

    @bottom.setter
    def bottom(self, v):
        self._v["bottom"] = bool(v)
        self.changed.emit()

    @Property(bool, notify=changed)
    def left(self):
        return self._v["left"]

    @left.setter
    def left(self, v):
        self._v["left"] = bool(v)
        self.changed.emit()

    @Property(bool, notify=changed)
    def right(self):
        return self._v["right"]

    @right.setter
    def right(self, v):
        self._v["right"] = bool(v)
        self.changed.emit()


@QmlElement
class PanelWindow(QQuickWindow):
    """Frameless transparent overlay window with mask-driven click-through."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._anchors = _Anchors(self)
        self._mask = None
        self._screen = None
        self._exclusion = 0
        self._root = None
        self._interactive = False
        self._last_cursor = (None, None)
        self._last_icon = (None, None)
        self._want_focus = False
        self._rects_cache_t = 0.0
        self._rects_cache = []
        # boot hold: the saved orb position is read by an async helper, so
        # the first frames would show the default spot and then jump (and
        # on mac the never-cleared present would smear the jump on screen).
        # Swallow show requests until the state lands or the hold expires.
        self._boot_hold = True
        self._boot_t = 0

        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput
        if os.name == "nt":
            flags |= Qt.Tool  # stay out of the taskbar
        self.setFlags(flags)
        self.setColor(Qt.transparent)

        app = QGuiApplication.instance()
        if app is not None and app.primaryScreen() is not None:
            g = app.primaryScreen().availableGeometry()
            self.setGeometry(g)

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 Hz: cursor feed + mask hit test
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # -- Quickshell surface -------------------------------------------------
    @Property(QObject, constant=True)
    def anchors(self):
        return self._anchors

    @Property("QVariant", notify=Signal())
    def screen(self):
        return self._screen

    @screen.setter
    def screen(self, v):
        self._screen = v

    @Property(int, notify=Signal())
    def exclusionMode(self):
        return self._exclusion

    @exclusionMode.setter
    def exclusionMode(self, v):
        self._exclusion = int(v or 0)

    @Property("QVariant", notify=Signal())
    def mask(self):
        return self._mask

    @mask.setter
    def mask(self, v):
        if hasattr(v, "toVariant"):
            v = v.toVariant()
        self._mask = v
        self._rects_cache_t = 0.0

    # -- internals ----------------------------------------------------------
    @Slot(QObject)
    def attachDesktop(self, obj) -> None:
        """MonoCore hands us its root Item (cursor feed + focus state)."""
        self._root = obj

    def _on_keyboard_focus(self, value: int) -> None:
        """WlrLayershell.keyboardFocus from MonoCore: 0 none, 1 exclusive."""
        if value:
            self._grab_keyboard()

    def _grab_keyboard(self) -> None:
        """Make this overlay the foreground window so QML text fields get
        key events. requestActivate() alone is not reliable on Windows when
        another overlay window was foreground; SetForegroundWindow on our
        HWND (allowed right after the click that asked for focus) is."""
        self.raise_()
        self.requestActivate()
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
            except Exception:
                pass

    def _find_root(self):
        o = self.parent()
        depth = 0
        while o is not None and depth < 10:
            try:
                mo = o.metaObject()
                if mo.indexOfProperty("cursorX") >= 0 and mo.indexOfProperty("screenW") >= 0:
                    return o
            except Exception:
                pass
            o = o.parent()
            depth += 1
        return None

    def _mask_rects(self):
        mask = self._mask
        if mask is None:
            return []
        try:
            res = QMetaObject.invokeMethod(
                mask, "rects", Qt.DirectConnection, Q_RETURN_ARG("QVariant"))
            if hasattr(res, "toVariant"):
                res = res.toVariant()
            if isinstance(res, list):
                out = []
                for r in res:
                    if isinstance(r, (list, tuple)) and len(r) >= 4:
                        try:
                            out.append((float(r[0]), float(r[1]), float(r[2]), float(r[3])))
                        except (TypeError, ValueError):
                            pass
                return out
        except Exception:
            pass
        return []

    def _set_interactive(self, want: bool) -> None:
        if want == self._interactive:
            return
        self._interactive = want
        self.setFlag(Qt.WindowTransparentForInput, not want)

    def setVisible(self, visible: bool) -> None:
        if getattr(self, "_boot_hold", False) and visible:
            return
        super().setVisible(visible)

    def _tick(self) -> None:
        if self._boot_hold:
            self._boot_t += 1
            if self._root is None:
                self._root = self._find_root()
            ready = self._root is not None and bool(
                self._root.property("stateLoaded"))
            if ready or self._boot_t > 45:
                self._boot_hold = False
                super().setVisible(True)
            elif self.isVisible():
                super().setVisible(False)
            return
        if not self.isVisible():
            return
        if self._root is None:
            self._root = self._find_root()
        pt = self.mapFromGlobal(QCursor.pos())
        x, y = float(pt.x()), float(pt.y())

        root = self._root
        if root is not None:
            if (x, y) != self._last_cursor:
                self._last_cursor = (x, y)
                # the cursor just landed somewhere new: recompute the hit
                # rects now instead of reusing a cache measured up to 80 ms
                # ago, so a click that follows within one frame of moving
                # onto the orb isn't passed through to the desktop
                self._rects_cache_t = 0.0
                try:
                    root.setProperty("cursorX", x)
                    root.setProperty("cursorY", y)
                except Exception:
                    pass

        root_wants = False
        if root is not None:
            try:
                root_wants = bool(root.property("textOpen")) or bool(root.property("nameEditing"))
            except Exception:
                root_wants = False
        if root_wants and not self._want_focus:
            self._want_focus = True
            self._grab_keyboard()
        elif not root_wants:
            self._want_focus = False

        now = time.monotonic()
        if now - self._rects_cache_t > 0.08:
            self._rects_cache = self._mask_rects()
            self._rects_cache_t = now
        hit = False
        for rx, ry, rw, rh in self._rects_cache:
            if rw > 0 and rh > 0 and rx <= x <= rx + rw and ry <= y <= ry + rh:
                hit = True
                break
        # do not flip the click-through flag mid-gesture: a press in flight
        # (a drag that started on the orb) would lose the window under the
        # cursor. Defer the flip until the icon is at rest.
        moving_now = False
        if root is not None:
            try:
                icon = (float(root.property("effIconX")),
                        float(root.property("effIconY")))
            except (TypeError, ValueError):
                icon = None
            moving_now = bool(root.property("iconDragging")) or bool(
                root.property("iconSettling"))
            if icon is not None and icon != self._last_icon:
                self._last_icon = icon
                moving_now = True
            if moving_now:
                # mac presents by blending the frame over the previous one
                # and never clears, so pixels an item leaves behind survive
                # forever (drag leaves a ghost of the orb). Reallocate the
                # surface every frame of the motion so the stale frame is
                # dropped; the 1 px resize is invisible and was confirmed
                # smooth and ghost-free by hand on mac.
                g = self.geometry()
                self.setGeometry(g.x(), g.y(), g.width(), g.height() + 1)
                self.setGeometry(g.x(), g.y(), g.width(), g.height())
        if hit != self._interactive and not moving_now:
            self._set_interactive(hit)
