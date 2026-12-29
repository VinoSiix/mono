#!/usr/bin/env python3
"""Mono desktop installer for macOS, Windows and Linux — one command.

    python3 desktop/install_desktop.py              # overlay only
    python3 desktop/install_desktop.py --dry-run    # print actions, change nothing

Sets up:
  desktop venv (~/.local/share/mono/desktop-venv) with PySide6 trimmed
    to the QML runtime the overlay loads (~80 MB; skipped with --no-deps:
    uses this Python)
  ~/.config/mono/config.json (copied from config.example.json once)
  launcher(s):
    macOS    ~/Applications/Mono.app  +  ~/.local/bin/mono-desktop
    Windows  %LOCALAPPDATA%\\Programs\\Mono\\mono-desktop.cmd
             (+ %LOCALAPPDATA%\\Microsoft\\WindowsApps\\mono-desktop.cmd)
    Linux    ~/.local/bin/mono-desktop
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DESKTOP_PACKAGES = ("PySide6-Essentials",)


def runtime_dir(home: Path | None = None, platform: str | None = None) -> Path:
    home = Path(home or Path.home())
    return home / ".local" / "share" / "mono"


def desktop_venv_dir(home: Path | None = None, platform: str | None = None) -> Path:
    return runtime_dir(home, platform) / "desktop-venv"


def venv_python(venv: Path, windows: bool) -> Path:
    if windows:
        return Path(venv) / "Scripts" / "python.exe"
    return Path(venv) / "bin" / "python"


def posix_launcher(python: Path, root: Path) -> str:
    def _posix(p: Path) -> str:
        return str(p).replace("\\", "/")

    return (
        "#!/bin/sh\n"
        "# Mono desktop overlay launcher (created by desktop/install_desktop.py)\n"
        f'exec "{_posix(python)}" "{_posix(root / "desktop" / "mono_desktop.py")}" "$@"\n'
    )


def windows_launcher(python: Path, root: Path) -> str:
    def _win(p: Path) -> str:
        return str(p).replace("/", "\\")

    # pythonw.exe (GUI subsystem) opens no console window and is not
    # attached to the terminal it was launched from, so closing that
    # terminal doesn't take Mono down with it
    exe = _win(python)
    head, _, base = exe.rpartition("\\")
    if base.lower() == "python.exe":
        exe = (head + "\\" if head else "") + "pythonw.exe"
    # `start ""` returns immediately: a batch file otherwise waits for the
    # GUI process, which kept the launching terminal (or a console window
    # opened by a shortcut) alive for Mono's whole lifetime
    return (
        "@echo off\r\n"
        f'start "" "{exe}" "{_win(root / "desktop" / "mono_desktop.py")}" %*\r\n'
    )


def _as_script(path: Path) -> str:
    """Escape a path for embedding in an AppleScript string literal."""
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def _say(msg: str, dry: bool = False) -> None:
    print(("[dry-run] " if dry else "") + msg, flush=True)


def _write(path: Path, text: str, dry: bool, executable: bool = False) -> None:
    _say(f"write {path}", dry)
    if dry:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    if executable and os.name != "nt":
        try:
            mode = path.stat().st_mode
            path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass


def _install_launchers(python: Path, root: Path, dry: bool,
                       home: Path | None = None, platform: str | None = None) -> list[Path]:
    home = Path(home or Path.home())
    plat = platform or sys.platform
    written: list[Path] = []
    if plat.startswith("win"):
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        cmd = windows_launcher(python, root)
        primary = local / "Programs" / "Mono" / "mono-desktop.cmd"
        _write(primary, cmd, dry)
        written.append(primary)
        # WindowsApps is on PATH by default, so a copy there makes
        # `mono-desktop` work from any terminal; some machines may not allow
        # writing there, so that copy is best-effort.
        wapps = local / "Microsoft" / "WindowsApps"
        if wapps.is_dir() or dry:
            extra = wapps / "mono-desktop.cmd"
            try:
                _write(extra, cmd, dry)
                written.append(extra)
            except OSError:
                pass
        return written
    # POSIX: ~/.local/bin/mono-desktop (macOS also gets a double-clickable app)
    launcher = home / ".local" / "bin" / "mono-desktop"
    _write(launcher, posix_launcher(python, root), dry, executable=True)
    written.append(launcher)
    if plat == "darwin":
        app = home / "Applications" / "Mono.app"
        # Launch Services refuses shell-script bundle executables (open fails
        # with error -10669), so the double-clickable app is an osacompile
        # applet (Mach-O universal) whose embedded script detaches the launcher.
        if dry:
            _say(f"write {app}", dry)
        else:
            shutil.rmtree(app, ignore_errors=True)
            script = (f'do shell script "{_as_script(launcher)} '
                      f'>/dev/null 2>&1 &"')
            res = subprocess.run(["osacompile", "-o", str(app), "-e", script],
                                 capture_output=True, text=True)
            if res.returncode != 0:
                print("install_desktop: osacompile failed; skipping the "
                      "double-clickable app — run mono-desktop instead: "
                      f"{res.stderr.strip()}", file=sys.stderr)
                return written
            subprocess.run(["/usr/libexec/PlistBuddy", "-c",
                            "Add :LSUIElement bool true",
                            str(app / "Contents" / "Info.plist")],
                           capture_output=True)
        written.append(app)
    return written


def _site_packages(venv: Path) -> Path | None:
    for cand in (venv / "Lib" / "site-packages", *venv.glob("lib/python*/site-packages")):
        if cand.is_dir():
            return cand
    return None


def _venv_has_pip(py: Path) -> bool:
    try:
        res = subprocess.run([str(py), "-m", "pip", "--version"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=30)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _drop_venv_pip(venv: Path) -> None:
    """The overlay never runs pip; removing it saves ~11 MB."""
    site = _site_packages(venv)
    if site is None:
        return
    for pat in ("pip", "pip-*.dist-info"):
        for p in site.glob(pat):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
    for p in list(venv.glob("bin/pip*")) + list(venv.glob("Scripts/pip*")):
        p.unlink(missing_ok=True)


def _ensure_desktop_deps(venv: Path, dry: bool, no_deps: bool) -> Path:
    """Create the desktop venv + pip deps; return the python for the launcher."""
    if no_deps:
        _say(f"using this Python (--no-deps): {sys.executable}", dry)
        return Path(sys.executable)
    py = venv_python(venv, os.name == "nt")
    fresh = not py.is_file()
    if not fresh and not dry and not _venv_has_pip(py):
        # the venv's pip is dropped after install to save ~11 MB, so
        # rebuilding the venv is the clean way to update packages
        shutil.rmtree(venv, ignore_errors=True)
        fresh = True
    if fresh:
        _say(f"create venv {venv}", dry)
        if not dry:
            venv.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    _say("install desktop packages: " + ", ".join(DESKTOP_PACKAGES), dry)
    if not dry:
        subprocess.run(
            [str(py), "-m", "pip", "install", "--disable-pip-version-check",
             "--quiet", "--upgrade", "pip"],
            check=False,
        )
        subprocess.run(
            [str(py), "-m", "pip", "install", "--disable-pip-version-check",
             "--quiet", *DESKTOP_PACKAGES],
            check=True,
        )
        _say("trim PySide6 to the modules Mono uses", dry)
        try:
            import pyside_slim

            pyside_slim.slim(venv, log=lambda msg: _say("  " + msg, dry))
        except Exception as exc:
            print(f"install_desktop: PySide6 trim skipped: {exc}", file=sys.stderr)
        _drop_venv_pip(venv)
    return py


_STANDALONE_PY = ("20261215", "3.12.16")  # pinned python-build-standalone release


def _bootstrap_python(argv: list[str]) -> bool:
    """Re-exec under a private self-contained CPython when system Python is < 3.11.

    Downloads nothing system-wide: the interpreter lands in the app's runtime
    dir and is reused on later runs. Returns False when no download is possible
    (Windows, unsupported arch, network failure); the caller then errors out.
    """
    if os.environ.get("MONO_BOOTSTRAP_DONE"):
        return False
    machine = {"arm64": "aarch64", "x86_64": "x86_64"}.get(platform.machine())
    plat = {"darwin": "apple-darwin", "linux": "unknown-linux-gnu"}.get(sys.platform)
    if machine is None or plat is None:
        return False
    tag, version = _STANDALONE_PY
    url = (f"https://github.com/astral-sh/python-build-standalone/releases/download/"
           f"{tag}/cpython-{version}%2B{tag}-{machine}-{plat}-install_only.tar.gz")
    dest = runtime_dir() / "python"
    py = dest / "bin" / f"python{version.rsplit('.', 1)[0]}"
    if not py.exists():
        print("install_desktop: system Python is older than 3.11 — fetching a "
              f"private CPython {version} into {dest} (nothing system-wide)",
              file=sys.stderr)
        dest.mkdir(parents=True, exist_ok=True)
        tarball = dest.parent / f"cpython-{version}.tar.gz"
        # a slow link can stall the stream for minutes: a short read
        # timeout aborts a download that was only ever slow, not dead
        last_exc: Exception | None = None
        resume_at = 0
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(url)
                if resume_at:
                    req.add_header("Range", f"bytes={resume_at}-")
                with urllib.request.urlopen(req, timeout=600) as resp:
                    if resume_at and resp.status != 206:
                        resume_at = 0  # server ignored Range: start over
                    started = time.time()
                    last = started
                    last_done = resume_at
                    done = resume_at
                    with tarball.open("ab" if resume_at else "wb") as fh:
                        while True:
                            chunk = resp.read(1 << 16)
                            if not chunk:
                                break
                            fh.write(chunk)
                            done += len(chunk)
                            now = time.time()
                            if now - last >= 5:
                                rate = (done - last_done) / max(now - last, 1e-6)
                                print(f"install_desktop: CPython download "
                                      f"{done / 1e6:.1f} MB "
                                      f"({rate / 1e3:.0f} KB/s)",
                                      file=sys.stderr, flush=True)
                                # a crawl under 5 KB/s will not finish in
                                # anyone's lifetime; a fresh connection
                                # usually lands on a better path
                                if rate < 5000 and attempt == 1:
                                    resume_at = done
                                    raise OSError("download crawling")
                                last = now
                                last_done = done
                last_exc = None
                break
            except OSError as exc:
                last_exc = exc
                if attempt == 1:
                    print("install_desktop: python download stalled; retrying",
                          file=sys.stderr)
        if last_exc is not None:
            print(f"install_desktop: python bootstrap failed: {last_exc}",
                  file=sys.stderr)
            tarball.unlink(missing_ok=True)
            return False
        try:
            with tarfile.open(tarball) as tf:  # archive root dir is python/
                tf.extractall(dest.parent)
        except (OSError, tarfile.TarError) as exc:
            print(f"install_desktop: python bootstrap failed: {exc}", file=sys.stderr)
            return False
        finally:
            tarball.unlink(missing_ok=True)
        if not py.exists():
            print("install_desktop: bootstrap produced no interpreter", file=sys.stderr)
            return False
    print(f"install_desktop: re-running under {py}", file=sys.stderr)
    env = dict(os.environ, MONO_BOOTSTRAP_DONE="1")
    os.execve(py, [str(py), str(Path(__file__).resolve()), *argv], env)


def _migrate_legacy_dirs() -> None:
    """Move once the runtime dirs that carried the old project name."""
    home = Path.home()
    for old, new in ((home / ".config" / "tern-voice", home / ".config" / "mono"),
                     (home / ".local" / "state" / "tern-voice",
                      home / ".local" / "state" / "mono")):
        if old.is_dir() and not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
    py_old = home / ".local" / "share" / "tern-voice" / "python"
    py_new = home / ".local" / "share" / "mono" / "python"
    if py_old.is_dir() and not py_new.exists():
        py_new.parent.mkdir(parents=True, exist_ok=True)
        py_old.rename(py_new)


def _drop_legacy_share() -> None:
    """Remove the old share dir once a new venv exists at the new path.

    Instances still running from the old (non-relocatable) venv are stopped
    first; the end of this install launches the fresh one.
    """
    old = Path.home() / ".local" / "share" / "tern-voice"
    if not old.is_dir() or not desktop_venv_dir().exists():
        return
    if sys.platform != "win32":
        subprocess.run(["pkill", "-f", "tern-voice/desktop-venv"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(old, ignore_errors=True)


def _overlay_running() -> bool:
    try:
        cfg = json.loads((Path.home() / ".config" / "mono" / "config.json")
                         .read_text(encoding="utf-8"))
        port = cfg.get("port") or 4182
    except (OSError, ValueError):
        port = 4182
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health",
                                    timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _launch_overlay() -> str:
    """Put the orb on screen at the end of a desktop install.

    Skips silently when an instance is already up; the installer should not
    stack a second orb on a running one.
    """
    if _overlay_running():
        return ""
    launcher = Path.home() / ".local" / "bin" / "mono-desktop"
    try:
        if sys.platform == "win32":
            cmd = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Mono" / "mono-desktop.cmd"
            subprocess.Popen(f'start "Mono" "" "{cmd}"', shell=True)
        else:
            app = Path.home() / "Applications" / "Mono.app"
            if sys.platform == "darwin" and app.is_dir():
                subprocess.Popen(["open", str(app)])
            else:
                subprocess.Popen([str(launcher)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return ""
    return "  launched:     Mono is starting in the background"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install Mono for the desktop (macOS/Windows/Linux)")
    ap.add_argument("--no-deps", action="store_true",
                    help="do not create the desktop venv; run with this Python")
    ap.add_argument("--dry-run", action="store_true",
                    help="print actions without changing anything")
    # a pasted trailing comment ("install_desktop.py # note") reaches the
    # script as an argument in shells without interactive_comments
    if argv is None:
        argv = sys.argv[1:]
    argv = [a for a in argv if not a.startswith("#")]
    args = ap.parse_args(argv)
    dry = args.dry_run

    if sys.version_info < (3, 11) and not dry:
        if not _bootstrap_python(argv if argv is not None else sys.argv[1:]):
            print("install_desktop: Python 3.11+ is required and the automatic",
                  file=sys.stderr)
            print("Python download failed; install 3.11-3.13 and re-run.",
                  file=sys.stderr)
            return 1

    _say(f"Mono desktop install from {ROOT}", dry)
    if not dry:
        _migrate_legacy_dirs()
    venv = desktop_venv_dir()
    try:
        python = _ensure_desktop_deps(venv, dry, args.no_deps)
    except (subprocess.CalledProcessError, OSError) as exc:
        print(f"install_desktop: desktop dependency install failed: {exc}",
              file=sys.stderr)
        print("  check network access and the Python version (3.11-3.13 for PySide6).",
              file=sys.stderr)
        return 1
    if not dry:
        _drop_legacy_share()

    # config (never overwrites an existing one)
    cfg_dir = Path.home() / ".config" / "mono"
    cfg = cfg_dir / "config.json"
    if cfg.exists():
        _say(f"keep existing {cfg}", dry)
    else:
        _say(f"create {cfg}", dry)
        if not dry:
            cfg_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "config.example.json", cfg)

    launchers = _install_launchers(python, ROOT, dry)
    for path in launchers:
        _say(f"launcher: {path}", dry)

    if not dry:
        launched = _launch_overlay()
        print()
        print("Mono is installed.")
        if launched:
            print(launched)
        print(f"  run:        {'mono-desktop' if os.name != 'nt' else str(launchers[0])}")
        print("  bind a session: click Mono's gear -> pick a session in the list")
        print("  hotkeys:    Super/Cmd+Alt+M hides/shows the overlay")
        print("  tray:       Mono menu icon has Quit")
        if sys.platform == "darwin":
            print("  macOS:      allow Accessibility (global hotkeys)")
            print("              open ~/Applications/Mono.app or run mono-desktop")
        if str(Path.home() / ".local" / "bin") not in (os.environ.get("PATH") or ""):
            rc = Path.home() / (".zprofile" if sys.platform == "darwin" else ".profile")
            # install.sh already added the line idempotently; don't repeat it
            if not (rc.exists() and ".local/bin" in rc.read_text(encoding="utf-8")):
                print("  PATH:       ~/.local/bin is not on PATH; to run `mono-desktop`:")
                print("              echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> " + str(rc))
    else:
        _say("dry run complete: nothing changed", dry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
