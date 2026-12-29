"""Persisted history of recent change requests shown in the HUD."""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from config import HISTORY_FILE

HISTORY_LIMIT = 20
COMMAND_LIMIT = 500
REPLY_LIMIT = 800
ERROR_LIMIT = 400
CHANGED_LIMIT = 8
CHANGED_PATH_LIMIT = 160
SOURCES = ("typed",)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean(text, limit: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > limit:
        s = s[:limit - 1].rstrip() + "…"
    return s


def clean_paths(paths, limit: int = CHANGED_LIMIT) -> list[str]:
    """Normalise a list of changed file paths for state/history storage."""
    out: list[str] = []
    if not isinstance(paths, (list, tuple)):
        return out
    for p in paths:
        if not isinstance(p, str):
            continue
        s = _clean(p, CHANGED_PATH_LIMIT)
        if not s or s in out:
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


class History:
    """Newest-first, capped, atomically persisted list of change requests."""

    def __init__(self, path=None, limit: int = HISTORY_LIMIT):
        self.path = Path(path or HISTORY_FILE)
        self.limit = max(1, int(limit))
        self.lock = threading.RLock()
        self._entries: list[dict] | None = None

    # -- internals ------------------------------------------------------------
    def _load_locked(self) -> list[dict]:
        if self._entries is not None:
            return self._entries
        entries: list[dict] = []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if isinstance(raw, list):
            for e in raw:
                if isinstance(e, dict) and e.get("command"):
                    entries.append(dict(e))
        self._entries = entries[: self.limit]
        return self._entries

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps(self._entries or [], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    # -- public API -----------------------------------------------------------
    def entries(self) -> list[dict]:
        with self.lock:
            return [dict(e) for e in self._load_locked()]

    def start(self, command: str, *, source: str = "typed") -> dict:
        entry = {
            "id": uuid.uuid4().hex[:12],
            "ts": utcnow(),
            "command": _clean(command, COMMAND_LIMIT),
            "source": source if source in SOURCES else "typed",
            "status": "running",
            "site": "",
            "target": "",
            "elapsed": 0,
            "reply": "",
            "error": "",
            "changed": [],
        }
        with self.lock:
            entries = self._load_locked()
            entries.insert(0, entry)
            del entries[self.limit:]
            self._save_locked()
        return dict(entry)

    def finish(self, entry_id: str, status: str, *, reply: str = "", error: str = "",
               elapsed: int = 0, site: str = "", target: str = "",
               changed: list | None = None) -> dict | None:
        """Complete a still-running entry; finished entries are never rewritten."""
        if status not in ("done", "error", "cancelled"):
            return None
        with self.lock:
            entries = self._load_locked()
            for e in entries:
                if e.get("id") == entry_id and e.get("status") == "running":
                    e["status"] = status
                    e["elapsed"] = max(0, int(elapsed or 0))
                    if status == "done":
                        e["reply"] = _clean(reply, REPLY_LIMIT)
                        e["error"] = ""
                        e["changed"] = clean_paths(changed)
                    elif status == "cancelled":
                        e["reply"] = ""
                        e["error"] = ""
                        e["changed"] = []
                    else:
                        e["error"] = _clean(error, ERROR_LIMIT)
                        e["reply"] = ""
                        e["changed"] = []
                    if site:
                        e["site"] = str(site)
                    if target:
                        e["target"] = _clean(target, 40)
                    self._save_locked()
                    return dict(e)
        return None

    def recover(self) -> int:
        """Mark requests that were still running when the server stopped."""
        with self.lock:
            entries = self._load_locked()
            count = 0
            for e in entries:
                if e.get("status") == "running":
                    e["status"] = "error"
                    e["reply"] = ""
                    e["error"] = "Interrupted when Mono restarted."
                    count += 1
            if count:
                self._save_locked()
            return count

    def clear(self) -> None:
        with self.lock:
            self._entries = []
            self._save_locked()
