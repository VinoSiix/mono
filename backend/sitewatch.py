"""Detect edits to the served website directory so viewers can refresh.

The site may change without a request (the user edits through Tern
directly, or another agent edits the files). We poll a cheap stat snapshot of
the site's served directory (two levels deep, bounded file count), debounce
until the writes settle, and report the changed paths once.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

MAX_DEPTH = 2  # root files + one subdirectory level (e.g. assets/*)
MAX_FILES = 400
IGNORED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".next", ".cache", ".parcel-cache", ".svelte-kit", ".nuxt",
}
IGNORED_SUFFIXES = (".swp", ".swo", ".tmp", ".log")


def snapshot(root: str, max_depth: int = MAX_DEPTH, max_files: int = MAX_FILES) -> dict | None:
    """Return {relpath: (mtime_ns, size)} for the directory, or None if gone."""
    if not root:
        return None
    try:
        base = Path(root)
        if not base.is_dir():
            return None
    except OSError:
        return None
    out: dict[str, tuple[int, int]] = {}
    stack: list[tuple[Path, int]] = [(base, 0)]
    while stack and len(out) < max_files:
        directory, level = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[tuple[Path, int]] = []
        for entry in entries:
            if len(out) >= max_files:
                break
            name = entry.name
            if name.startswith(".") or name in IGNORED_DIRS:
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if level + 1 < max_depth:
                        subdirs.append((Path(entry.path), level + 1))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if name.endswith(IGNORED_SUFFIXES):
                    continue
                st = entry.stat(follow_symlinks=False)
                rel = str(Path(entry.path).relative_to(base))
                out[rel] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
        stack.extend(reversed(subdirs))
    return out


def diff_paths(before: dict, after: dict) -> list[str]:
    """Paths added, removed or modified between two snapshots."""
    changed = [p for p, meta in after.items() if before.get(p) != meta]
    changed.extend(p for p in before if p not in after)
    return sorted(changed)


class SiteWatcher:
    """Debounced directory watcher: emits once writes have settled."""

    def __init__(self, debounce: float = 0.8, snapshot_fn=None):
        self.debounce = debounce
        self.snapshot_fn = snapshot_fn or snapshot
        self.root: str | None = None
        self.baseline: dict | None = None
        self.pending: dict | None = None
        self.pending_since = 0.0

    def reset(self) -> None:
        self.root = None
        self.baseline = None
        self.pending = None
        self.pending_since = 0.0

    def poll(self, root: str, now: float | None = None) -> list[str] | None:
        """Return changed paths when a change has settled, else None.

        The first poll for a directory seeds the baseline without reporting a
        change, so switching sites or starting the backend never reloads.
        """
        now = time.monotonic() if now is None else now
        snap = self.snapshot_fn(root) if root else None
        if snap is None:
            self.root = root or None
            self.baseline = None
            self.pending = None
            return None
        if root != self.root or self.baseline is None:
            self.root = root
            self.baseline = snap
            self.pending = None
            return None
        if snap == self.baseline:
            self.pending = None
            return None
        if self.pending != snap:
            self.pending = snap
            self.pending_since = now
            return None
        if now - self.pending_since < self.debounce:
            return None
        changed = diff_paths(self.baseline, snap)
        self.baseline = snap
        self.pending = None
        return changed or None
