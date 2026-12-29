#!/usr/bin/env python3
"""Cross-platform attachment probes for the Mono desktop host.

The Omarchy plugin runs these with shell tools (ffprobe/ffmpeg/stat/head).
On macOS and Windows MonoCore calls this script instead:

    dim <path> <kind>          -> "W,H" for images/videos, byte size otherwise
    thumb <src> <dst> <kind>   -> write a 96 px PNG preview, print "THUMB"
    preview <path>             -> first 400 bytes of a text file
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _qt_app():
    # QImageReader/QImage need a QtGui application (platform image plugins).
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        if not os.environ.get("DISPLAY") and sys.platform not in ("win32", "darwin"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QGuiApplication([])
    return app


def _image_size(path: str) -> tuple[int, int] | None:
    try:
        _qt_app()
        from PySide6.QtGui import QImageReader

        r = QImageReader(path)
        s = r.size()
        if s.isValid() and s.width() > 0 and s.height() > 0:
            return int(s.width()), int(s.height())
    except Exception:
        pass
    return None


def _ffprobe_size(path: str) -> tuple[int, int] | None:
    ff = shutil.which("ffprobe")
    if not ff:
        return None
    try:
        out = subprocess.run(
            [ff, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=8,
        )
        for line in (out.stdout or "").splitlines():
            parts = line.strip().split(",")
            if len(parts) >= 2:
                try:
                    return int(parts[0]), int(parts[1])
                except ValueError:
                    pass
    except Exception:
        pass
    return None


def cmd_dim(path: str, kind: str) -> int:
    if kind == "image":
        size = _image_size(path) or _ffprobe_size(path)
        if size:
            print(f"{size[0]},{size[1]}")
        return 0
    if kind == "video":
        size = _ffprobe_size(path)
        if size:
            print(f"{size[0]},{size[1]}")
        return 0
    try:
        print(os.path.getsize(path))
    except OSError:
        pass
    return 0


def _thumb_ffmpeg(src: str, dst: Path, kind: str) -> bool:
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    args = [ff, "-y", "-loglevel", "error"]
    if kind == "video":
        args += ["-ss", "0.5"]
    args += ["-i", src, "-frames:v", "1", "-vf", "scale=96:-1", str(dst)]
    try:
        subprocess.run(args, capture_output=True, timeout=20)
        return dst.exists() and dst.stat().st_size > 0
    except Exception:
        return False


def cmd_thumb(src: str, dst: str, kind: str = "") -> int:
    dstp = Path(dst)
    try:
        dstp.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0
    if dstp.exists() and dstp.stat().st_size > 0:
        print("THUMB")
        return 0
    if kind == "video" or not kind:
        if _thumb_ffmpeg(src, dstp, kind or "video"):
            print("THUMB")
            return 0
        if kind == "video":
            return 0
    try:
        _qt_app()
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage

        img = QImage(src)
        if img.isNull():
            return 0
        w = 96
        h = max(1, round(img.height() * (96.0 / max(1, img.width()))))
        scaled = img.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if scaled.save(str(dstp), "PNG"):
            print("THUMB")
    except Exception:
        pass
    return 0


def cmd_preview(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            data = fh.read(400)
        text = data.decode("utf-8", "replace")
        if text:
            sys.stdout.write(text)
            if not text.endswith("\n"):
                sys.stdout.write("\n")
    except OSError:
        pass
    return 0


def write_paste(text: str, home: Path | None = None) -> Path:
    """Save a big pasted text block to the runtime dir and return its path."""
    base = Path(home) if home is not None else Path.home()
    d = base / ".local" / "state" / "mono" / "pastes"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"paste-{time.time_ns()}.txt"
    p.write_text(text, encoding="utf-8")
    return p


def cmd_screen(path: str) -> int:
    """Capture the primary screen to a PNG (for an agent asked to look)."""
    try:
        app = _qt_app()
        screen = app.primaryScreen()
        if screen is None:
            return 1
        pix = screen.grabWindow(0)
        if pix.isNull():
            return 1
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if not pix.save(path, "PNG"):
            return 1
        print(path)
        return 0
    except Exception:
        return 1


def main(argv: list[str]) -> int:
    if not argv:
        return 2
    cmd = argv[0]
    if cmd == "screen" and len(argv) >= 2:
        return cmd_screen(argv[1])
    if cmd == "dim" and len(argv) >= 3:
        return cmd_dim(argv[1], argv[2])
    if cmd == "thumb" and len(argv) >= 3:
        return cmd_thumb(argv[1], argv[2], argv[3] if len(argv) > 3 else "")
    if cmd == "preview" and len(argv) >= 2:
        return cmd_preview(argv[1])
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
