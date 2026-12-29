"""Trim a desktop venv's PySide6 to only what Mono's overlay actually loads.

PySide6-Essentials unpacks to ~230 MB, but Mono's desktop host uses QtCore,
QtGui, QtWidgets, QtQml, QtQuick and the Basic Controls style. Designer and
QML command-line tools, translations, every extra Controls style, the virtual
keyboard, SQL drivers and the software OpenGL fallback are removed after
install.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

# Python bindings the overlay imports (QtTest is used by --self-test).
KEEP_PYD = ("QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "QtQml.pyd", "QtQuick.pyd",
            "QtNetwork.pyd", "QtOpenGL.pyd", "QtTest.pyd")

# Qt runtime libraries they pull in, plus the Basic Controls style and
# Qt's own C/C++ runtime DLLs.
KEEP_DLL = (
    "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Qml.dll", "Qt6Quick.dll",
    "Qt6QmlMeta.dll", "Qt6QmlModels.dll", "Qt6QmlWorkerScript.dll",
    "Qt6QuickControls2.dll", "Qt6QuickControls2Impl.dll",
    "Qt6QuickControls2Basic.dll", "Qt6QuickControls2BasicStyleImpl.dll",
    "Qt6QuickLayouts.dll", "Qt6QuickTemplates2.dll",
    "Qt6Network.dll", "Qt6OpenGL.dll", "Qt6Test.dll",
)
KEEP_DLL_PREFIXES = ("msvcp140", "vcruntime140", "concrt140", "vccorlib140",
                     "vcamp140", "vcomp140", "pyside6")

# Directories under PySide6/ that the overlay never reads.
DROP_DIRS = ("doc", "glue", "include", "lib", "metatypes", "resources", "scripts",
             "support", "translations", "typesystems", "__pycache__")

# QML module directories kept under PySide6/qml/QtQuick (everything else goes).
KEEP_QTQUICK = ("Controls", "Layouts", "Templates", "Window")
KEEP_CONTROLS = ("Basic", "impl", "qtquickcontrols2plugin.dll", "qmldir", "plugins.qmltypes")


def _size(path: Path) -> int:
    try:
        if path.is_file() or path.is_symlink():
            return path.stat().st_size
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    except OSError:
        return 0


def _rm(path: Path) -> int:
    n = _size(path)
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
    except OSError:
        pass
    return n


def _site_packages(venv: Path) -> Path | None:
    for cand in (venv / "Lib" / "site-packages", *venv.glob("lib/python*/site-packages")):
        if (cand / "PySide6").is_dir():
            return cand
    return None


def slim(venv: Path, log: callable | None = None) -> int:
    """Apply the trim to the PySide6 in ``venv``; return bytes removed."""
    pyside = None
    site = _site_packages(Path(venv))
    if site is not None:
        pyside = site / "PySide6"
    if pyside is None or not pyside.is_dir():
        return 0
    removed = 0

    for p in pyside.iterdir():
        name = p.name
        if p.is_dir():
            if name in DROP_DIRS:
                removed += _rm(p)
            continue
        if name.endswith(".pyi") or name.endswith(".exe"):
            removed += _rm(p)
        elif name.endswith(".pyd") and name not in KEEP_PYD:
            removed += _rm(p)
        elif name.startswith("Qt6") and name.endswith(".dll") and name not in KEEP_DLL:
            removed += _rm(p)
        elif name == "opengl32sw.dll":
            removed += _rm(p)
        elif name.endswith(".dll") and not name.startswith("Qt6") \
                and not any(name.startswith(pre) for pre in KEEP_DLL_PREFIXES):
            removed += _rm(p)

    plugins = pyside / "plugins"
    if plugins.is_dir():
        keep = {"platforms": {"qwindows.dll", "libqcocoa.dylib", "libqxcb.so"},
                "imageformats": {"qico.dll", "libqico.so", "libqico.dylib"},
                "styles": None, "platforminputcontexts": None}
        for p in plugins.iterdir():
            if p.name not in keep:
                removed += _rm(p)
                continue
            names = keep[p.name]
            if names is not None and p.is_dir():
                for q in p.iterdir():
                    if q.name not in names:
                        removed += _rm(q)

    qml = pyside / "qml"
    if qml.is_dir():
        for p in qml.iterdir():
            if p.name not in ("Qt", "QtCore", "QtQml", "QtQuick"):
                removed += _rm(p)
        qtquick = qml / "QtQuick"
        if qtquick.is_dir():
            for p in qtquick.iterdir():
                if p.is_dir() and p.name not in KEEP_QTQUICK:
                    removed += _rm(p)
            controls = qtquick / "Controls"
            if controls.is_dir():
                for p in controls.iterdir():
                    if p.name not in KEEP_CONTROLS:
                        removed += _rm(p)

    if log is not None:
        log(f"PySide6 trimmed: {removed / (1024 * 1024):.1f} MB removed")
    return removed


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: pyside_slim.py <desktop-venv>", file=sys.stderr)
        return 2
    removed = slim(Path(argv[1]), log=print)
    if not removed:
        print("pyside_slim: no PySide6 found in that venv", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
