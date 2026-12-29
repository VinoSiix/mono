"""Safe undo of the last site change made through Mono.

Before a prompt is sent to an agent we snapshot the text files in the site's
served directory. When the turn finishes, only the files that actually changed
are recorded, with their pre-change content and post-change hash. Undo
restores them, but refuses if any of those files changed again since, so newer
edits (by the user or another agent) are never overwritten.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from config import UNDO_FILE
from sitewatch import IGNORED_DIRS, IGNORED_SUFFIXES, MAX_DEPTH, MAX_FILES

UNDO_LIMIT = 8
TEXT_SUFFIXES = {
    ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".json", ".svg", ".txt", ".md", ".xml", ".webmanifest",
}
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_RECORD_BYTES = 512 * 1024
COMMAND_LIMIT = 500

_UNDO_RE = re.compile(
    r"^(?:(?:please\s+)?(?:undo|revert|roll\s*back)"
    r"(?:\s+(?:that|this|it|"
    r"(?:the\s+|your\s+)?last\s+(?:change|edit|one|update|tweak)|"
    r"the\s+(?:change|edit|update|tweak)))?|"
    r"(?:put|change|set)\s+(?:that|it|this)\s+back)$",
    re.I,
)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_undo_command(text: str) -> bool:
    """True for short spoken/typed phrases that mean "undo the last change"."""
    s = " ".join((text or "").strip().split()).strip(" .!?,;:")
    return bool(s) and bool(_UNDO_RE.match(s))


def cwd_key(cwd: str | None) -> str:
    raw = str(cwd or "").strip()
    return os.path.normpath(raw) if raw else ""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def snapshot_text(root: str, max_depth: int = MAX_DEPTH, max_files: int = MAX_FILES,
                  max_file_bytes: int = MAX_FILE_BYTES,
                  max_total_bytes: int = MAX_TOTAL_BYTES) -> dict | None:
    """Return {relpath: {"sha": hex, "text": str}} for text files, or None."""
    if not root:
        return None
    base = Path(root)
    try:
        if not base.is_dir():
            return None
    except OSError:
        return None
    out: dict[str, dict] = {}
    total = 0
    stack: list[tuple[Path, int]] = [(base, 0)]
    while stack and len(out) < max_files and total < max_total_bytes:
        directory, level = stack.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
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
                if entry.is_dir():
                    if level + 1 < max_depth:
                        subdirs.append((entry, level + 1))
                    continue
                if not entry.is_file():
                    continue
                if name.endswith(IGNORED_SUFFIXES):
                    continue
                if entry.suffix.lower() not in TEXT_SUFFIXES:
                    continue
                size = entry.stat().st_size
                if size > max_file_bytes or total + size > max_total_bytes:
                    continue
                raw = entry.read_bytes()
            except OSError:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            total += len(raw)
            rel = entry.relative_to(base).as_posix()
            out[rel] = {"sha": _sha(raw), "text": text}
        stack.extend(reversed(subdirs))
    return out


def build_record(before: dict | None, after: dict | None, *, record_id: str = "",
                 cwd: str = "", site: str = "", command: str = "",
                 target: str = "") -> dict | None:
    """Record only the files that changed between two text snapshots."""
    if before is None or after is None:
        return None
    files: list[dict] = []
    stored_bytes = 0
    for path in sorted(set(before) | set(after)):
        b = before.get(path)
        a = after.get(path)
        bsha = b.get("sha") if isinstance(b, dict) else None
        asha = a.get("sha") if isinstance(a, dict) else None
        if bsha == asha:
            continue
        before_text = b.get("text") if isinstance(b, dict) else None
        if before_text is not None:
            stored_bytes += len(before_text.encode("utf-8"))
            if stored_bytes > MAX_RECORD_BYTES:
                return None
        files.append({"path": path, "before": before_text, "after_sha": asha})
    if not files:
        return None
    cmd = " ".join(str(command or "").split())
    if len(cmd) > COMMAND_LIMIT:
        cmd = cmd[:COMMAND_LIMIT - 1].rstrip() + "…"
    return {
        "id": str(record_id or uuid.uuid4().hex),
        "ts": utcnow(),
        "cwd": cwd_key(cwd),
        "site": str(site or ""),
        "command": cmd,
        "target": str(target or "")[:40],
        "files": files,
        "undone_at": "",
    }


def _safe_target(base_real: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/") or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    target = (base_real / rel).resolve()
    try:
        target.relative_to(base_real)
    except ValueError:
        return None
    return target


def _current_sha(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        return _sha(path.read_bytes())
    except OSError:
        return None


def restore_record(root: str, record: dict) -> dict:
    """Restore a record's files if they still match the post-change hashes."""
    if not root:
        return {"ok": False, "error": "The site folder is no longer available."}
    base = Path(root)
    try:
        if not base.is_dir():
            return {"ok": False, "error": "The site folder is no longer available."}
        base_real = base.resolve()
    except OSError:
        return {"ok": False, "error": "The site folder is no longer available."}
    files = record.get("files") if isinstance(record, dict) else None
    if not isinstance(files, list) or not files:
        return {"ok": False, "error": "Nothing to undo for that change."}
    planned: list[tuple[Path, dict]] = []
    conflicts: list[str] = []
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            return {"ok": False, "error": "This undo record is damaged."}
        rel = entry["path"]
        target = _safe_target(base_real, rel)
        if target is None:
            return {"ok": False, "error": "This undo record contains an unsafe path."}
        expected = entry.get("after_sha") or None
        if _current_sha(target) != expected:
            conflicts.append(Path(rel).name or rel)
            continue
        planned.append((target, entry))
    if conflicts:
        shown = ", ".join(conflicts[:2]) + (f" +{len(conflicts) - 2}" if len(conflicts) > 2 else "")
        return {"ok": False, "error": f"{shown} changed since — not undoing over newer edits."}
    restored: list[str] = []
    try:
        for target, entry in planned:
            before = entry.get("before")
            if before is None:
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
            else:
                if not isinstance(before, str):
                    return {"ok": False, "error": "This undo record is damaged."}
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.undo")
                tmp.write_bytes(before.encode("utf-8"))
                os.replace(tmp, target)
            restored.append(entry["path"])
    except OSError as exc:
        return {"ok": False, "error": f"Couldn't write the restored file: {exc}"}
    return {"ok": True, "files": restored}


class Store:
    """Newest-first, capped, atomically persisted list of undo records."""

    def __init__(self, path=None, limit: int = UNDO_LIMIT):
        self.path = Path(path or UNDO_FILE)
        self.limit = limit
        self.lock = threading.Lock()
        self._records: list[dict] | None = None

    def _load_locked(self) -> list[dict]:
        if self._records is not None:
            return self._records
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []
            records = [
                r for r in data
                if isinstance(r, dict) and r.get("id") and isinstance(r.get("files"), list)
            ] if isinstance(data, list) else []
        except Exception:
            records = []
        self._records = records[: self.limit]
        return self._records

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps(self._load_locked(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def records(self) -> list[dict]:
        with self.lock:
            return [json.loads(json.dumps(r)) for r in self._load_locked()]

    def get(self, record_id: str | None) -> dict | None:
        if not record_id:
            return None
        with self.lock:
            for r in self._load_locked():
                if r.get("id") == record_id:
                    return json.loads(json.dumps(r))
        return None

    def latest_for(self, cwd: str | None) -> dict | None:
        key = cwd_key(cwd)
        if not key:
            return None
        with self.lock:
            for r in self._load_locked():
                if cwd_key(r.get("cwd")) == key:
                    return json.loads(json.dumps(r))
        return None

    def add(self, record: dict) -> None:
        if not isinstance(record, dict) or not record.get("id"):
            return
        with self.lock:
            records = self._load_locked()
            records[:] = [r for r in records if r.get("id") != record["id"]]
            records.insert(0, record)
            del records[self.limit:]
            self._save_locked()

    def mark_undone(self, record_id: str) -> dict | None:
        with self.lock:
            for r in self._load_locked():
                if r.get("id") == record_id:
                    r["undone_at"] = utcnow()
                    self._save_locked()
                    return dict(r)
        return None
