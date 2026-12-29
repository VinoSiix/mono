"""Quickshell.Wayland shim for the standalone Qt desktop host.

MonoCore.qml sets WrlLayershell.* attached properties on its window and uses
the WlrLayer / WlrKeyboardFocus enums. On macOS/Windows there is no Wayland
layer shell; the attached values are accepted and remembered, and the
keyboardFocus value is forwarded to the real window (it drives keyboard
activation when the capsule opens).
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Property, Signal
from PySide6.QtQml import QmlAttached, QmlElement, QmlSingleton

QML_IMPORT_NAME = "Quickshell.Wayland"
QML_IMPORT_MAJOR_VERSION = 1


class WlrLayershellAttached(QObject):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._namespace = ""
        self._layer = 0
        self._keyboard_focus = 0

    @Property(str, notify=changed)
    def namespace(self):
        return self._namespace

    @namespace.setter
    def namespace(self, v):
        self._namespace = str(v)
        self.changed.emit()

    @Property(int, notify=changed)
    def layer(self):
        return self._layer

    @layer.setter
    def layer(self, v):
        self._layer = int(v)
        self.changed.emit()

    @Property(int, notify=changed)
    def keyboardFocus(self):
        return self._keyboard_focus

    @keyboardFocus.setter
    def keyboardFocus(self, v):
        self._keyboard_focus = int(v)
        self.changed.emit()
        win = self.parent()
        hook = getattr(win, "_on_keyboard_focus", None)
        if callable(hook):
            hook(self._keyboard_focus)


@QmlElement
@QmlAttached(WlrLayershellAttached)
class WlrLayershell(QObject):
    @staticmethod
    def qmlAttachedProperties(self, o):
        return WlrLayershellAttached(o)


@QmlElement
@QmlSingleton
class WlrLayer(QObject):
    @Property(int, constant=True)
    def Background(self):
        return 0

    @Property(int, constant=True)
    def Bottom(self):
        return 1

    @Property(int, constant=True)
    def Top(self):
        return 2

    @Property(int, constant=True)
    def Overlay(self):
        return 3


# WlrKeyboardFocus has an enum member literally called "None", which is a
# Python keyword. Building the type with type() lets the property keep the
# QML name while staying a normal Python-defined QObject singleton.
def _focus_value(value: int):
    def getter(self):
        return value

    getter.__name__ = "None" if value == 0 else "Exclusive"
    return getter


def _make_keyboard_focus():
    none_get = _focus_value(0)
    none_get.__name__ = "None"
    excl_get = _focus_value(1)
    excl_get.__name__ = "Exclusive"
    ondemand_get = _focus_value(2)
    ondemand_get.__name__ = "OnDemand"
    cls = type("WlrKeyboardFocus", (QObject,), {
        "None": Property(int, constant=True)(none_get),
        "Exclusive": Property(int, constant=True)(excl_get),
        "OnDemand": Property(int, constant=True)(ondemand_get),
    })
    cls.__module__ = __name__
    return QmlElement(QmlSingleton(cls))


WlrKeyboardFocus = _make_keyboard_focus()
