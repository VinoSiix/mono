#!/usr/bin/env python3
"""Mono backend: route typed asks by website → prompt the agent."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import signal
import socketserver
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (  # noqa: E402
    APP_DIR, BRIDGE_DIR, EVENTS_LOG, STATE_DIR, UI_DIR, load_config,
)
import history  # noqa: E402
import sessions as hs  # noqa: E402
import sitewatch  # noqa: E402
import tern  # noqa: E402
import undo  # noqa: E402

VERSION = "1.0.1"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


IDLE_STATUS = "Type what should change — dictate with your own tool if you like."


def clean_reply(text: str) -> str:
    """Strip Tern's trailing timing/usage footer from an agent reply."""
    s = (text or "").strip()
    s = re.sub(r"\s*·\s*\n?[^\n]*\btok this turn\s*$", "", s, flags=re.S | re.I)
    s = re.sub(r"\n\s*·\s*\n?[^\n]*$", "", s)
    return _concise_reply(s.strip())


def _concise_reply(s: str, limit: int = 110) -> str:
    """Squeeze an agent reply to one short line for the Mono bubble."""
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    for b in (". ", "! ", "? ", ", "):
        i = cut.rfind(b)
        if i > limit // 2:
            cut = cut[:i]
            break
    else:
        i = cut.rfind(" ")
        if i > limit // 2:
            cut = cut[:i]
    return cut.rstrip(" ,;:") + "…"


UI_ASSET_FILES = ("index.html", "app.js", "style.css", "favicon.svg")


def ui_version(ui_dir=None) -> str:
    """Fingerprint of the static UI assets so open viewers can self-reload."""
    base = Path(ui_dir or UI_DIR)
    h = hashlib.sha256()
    for name in UI_ASSET_FILES:
        h.update(name.encode() + b"\0")
        try:
            h.update((base / name).read_bytes())
        except OSError:
            h.update(b"missing")
        h.update(b"\0")
    return h.hexdigest()[:12]


class _MainFlow:
    """The single typed flow living in TernVoice.state. Lets the
    shared request worker talk to it the same way it talks to a mono flow."""

    def __init__(self, app: "TernVoice"):
        self.app = app

    def get(self, key: str, default=None):
        with self.app.lock:
            return self.app.state.get(key, default)

    def update(self, **kw) -> None:
        self.app.update(**kw)

    def stale(self, gen: int | None = None) -> bool:
        return self.app._request_stale(gen)

    def fail(self, message: str, gen: int | None = None) -> None:
        self.app.fail(message, gen=gen)

    def succeed(self, reply: str, elapsed: int, changed: list | None = None,
                gen: int | None = None) -> None:
        self.app.succeed(reply, elapsed, changed, gen=gen)

    @property
    def history_id(self) -> str:
        with self.app.lock:
            return getattr(self.app, "_history_entry_id", "")


class _MonoFlow:
    """One mono's own request. Different monos run at the same time and each
    publishes its state into TernVoice.state["monos"][vid] (snapshot only)."""

    def __init__(self, app: "TernVoice", vid: str):
        self.app = app
        self.vid = vid
        self.gen = 0
        self.cancelled = False
        self.busy = False
        self.history_id = ""
        self.idle_gen = 0
        self.state: dict = {"mode": "idle"}

    def get(self, key: str, default=None):
        with self.app.lock:
            return self.state.get(key, default)

    def update(self, **kw) -> None:
        with self.app.lock:
            self.state.update(kw)
            self.state["updated_at"] = utcnow()
        self.app.publish()

    def stale(self, gen: int | None = None) -> bool:
        with self.app.lock:
            if self.cancelled:
                return True
            return gen is not None and gen != self.gen

    def fail(self, message: str, gen: int | None = None) -> None:
        with self.app.lock:
            if self.stale(gen):
                self.app.log("request_cancelled", stage="fail", mono=self.vid)
                return
            self.busy = False
            started = self.state.get("started_at")
            elapsed = max(0, int(time.time() - started)) if started else 0
            target = self.state.get("target") or {}
            site = self.app.state.get("site") or {}
            self.state.update(
                mode="error",
                error=message,
                status="",
                activity="",
                changed=[],
                updated_at=utcnow(),
            )
            hid, self.history_id = self.history_id, ""
            self.app._history_finish_for(
                hid, "error", error=message, elapsed=elapsed,
                site=site.get("url") or "", target=target.get("label") or "",
            )
            self.idle_gen += 1
            idle_gen = self.idle_gen
            hold = int(self.app.config.get("error_hold_ms", 7000))
        self.app.publish()
        self.app.log("error", message=message, mono=self.vid)
        threading.Timer(hold / 1000.0, self.app._mono_idle_fire,
                        args=(self, idle_gen)).start()

    def succeed(self, reply: str, elapsed: int, changed: list | None = None,
                gen: int | None = None) -> None:
        cleaned = clean_reply(reply) or "Updated"
        changed_paths = history.clean_paths(changed)
        with self.app.lock:
            if self.stale(gen):
                self.app.log("request_cancelled", stage="succeed", mono=self.vid)
                return
            self.busy = False
            target = self.state.get("target") or {}
            site = self.app.state.get("site") or {}
            self.state.update(
                mode="done",
                reply=cleaned,
                error="",
                status="Updated",
                activity="",
                changed=changed_paths,
                elapsed=elapsed,
                reload_seq=int(self.state.get("reload_seq", 0)) + 1,
                updated_at=utcnow(),
            )
            hid, self.history_id = self.history_id, ""
            self.app._history_finish_for(
                hid, "done", reply=cleaned, elapsed=elapsed,
                site=site.get("url") or "", target=target.get("label") or "",
                changed=changed_paths,
            )
            self.idle_gen += 1
            idle_gen = self.idle_gen
            hold = int(self.app.config.get("done_hold_ms", 9000))
        self.app.publish()
        self.app.log("done", elapsed=elapsed, reply=(reply or "")[:400],
                     changed=len(changed_paths), mono=self.vid)
        threading.Timer(hold / 1000.0, self.app._mono_idle_fire,
                        args=(self, idle_gen)).start()


class _FlowRun:
    """A worker's handle on one flow at one generation: every write is
    dropped once the flow was cancelled or superseded."""

    def __init__(self, flow, gen: int | None):
        self.flow = flow
        self.gen = gen

    def get(self, key: str, default=None):
        return self.flow.get(key, default)

    def stale(self) -> bool:
        return self.flow.stale(self.gen)

    def update(self, **kw) -> None:
        if self.stale():
            return
        self.flow.update(**kw)

    def fail(self, message: str) -> None:
        self.flow.fail(message, self.gen)

    def succeed(self, reply: str, elapsed: int, changed: list | None = None) -> None:
        self.flow.succeed(reply, elapsed, changed, self.gen)

    @property
    def history_id(self) -> str:
        return self.flow.history_id


class TernVoice:
    def __init__(self):
        self.config = load_config()
        self.lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.clients: list[queue.Queue] = []
        # Overlay viewers (the Mono plugin) heartbeat instead of holding an
        # SSE stream: a fresh beat counts as a viewer while the overlay is
        # open, and goes cold ~VIEWER_BEAT_TTL s after.
        self.viewer_beats: dict[str, float] = {}
        self.clients_lock = threading.Lock()
        self.flow_busy = False
        # one concurrent flow per mono vid; the typed flow above is
        # still a single slot in state
        self.mono_flows: dict[str, _MonoFlow] = {}
        # Tern agent run state by pane id, refreshed by session_watch: a
        # mono bound to a running session shows the working state even when
        # the turn was started outside any mono flow (typed in Tern)
        self.sessions: dict[str, dict] = {}
        self._session_phases: dict[str, tuple[float, str]] = {}
        self._idle_gen = 0
        self._request_gen = 0
        self._site_user_locked = False
        self.tern_ok = None
        self.bridge_ok = None
        self.history = history.History()
        self.history_seq = 0
        self._history_entry_id = ""
        self.undo = undo.Store()
        try:
            recovered = self.history.recover()
            if recovered:
                self.log("history_recovered", count=recovered)
        except Exception:
            pass
        self.state: dict = {
            "mode": "idle",
            "site": {"url": "", "title": "", "project": "", "reachable": False, "cwd": ""},
            "target": None,
            # vid of the mono instance whose ask owns the current flow; empty
            # for typed asks so no single mono claims the reply
            "mono_id": "",
            "command": "",
            "reply": "",
            "error": "",
            "status": IDLE_STATUS,
            "activity": "",
            "changed": [],
            "elapsed": 0,
            "started_at": None,
            "reload_seq": 0,
            "site_seq": 0,
            "tern_ok": None,
            "version": VERSION,
            "ui_version": ui_version(),
            "history_seq": 0,
            "hud_active": False,
            "updated_at": utcnow(),
        }
        self.site_watch = sitewatch.SiteWatcher()

    # ---- logging & state ----------------------------------------------------
    def log(self, event: str, **fields) -> None:
        record = {"ts": utcnow(), "event": event, **fields}
        try:
            line = json.dumps(record, ensure_ascii=False, default=str)
        except Exception as exc:
            line = json.dumps({"ts": utcnow(), "event": event, "log_error": str(exc)})
        with self.log_lock:
            try:
                EVENTS_LOG.parent.mkdir(parents=True, exist_ok=True)
                if EVENTS_LOG.exists() and EVENTS_LOG.stat().st_size > 2_000_000:
                    EVENTS_LOG.replace(EVENTS_LOG.with_suffix(".log.1"))
                with EVENTS_LOG.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
                return
            except Exception as exc:
                # Never swallow a failed log write silently: surface it on
                # stderr so a stalled events.log shows up in the journal.
                try:
                    sys.stderr.write(
                        f"mono: events log write failed ({exc}): {line}\n"
                    )
                    sys.stderr.flush()
                except Exception:
                    pass

    def snapshot(self) -> dict:
        with self.lock:
            snap = dict(self.state)
            snap["site"] = dict(self.state["site"])
            snap["target"] = dict(self.state["target"]) if self.state["target"] else None
            # per-mono flow slots: each mono reads its own vid's entry
            snap["monos"] = {vid: dict(f.state)
                             for vid, f in getattr(self, "mono_flows", {}).items()}
            # per-session run state: a mono bound to a pane reads its entry
            snap["sessions"] = {pane: dict(s)
                                for pane, s in getattr(self, "sessions", {}).items()}
            snap["hud_active"] = self.viewer_fresh()
            return snap

    VIEWER_BEAT_TTL = 10.0

    def viewer_fresh(self) -> bool:
        with self.clients_lock:
            now = time.time()
            self.viewer_beats = {
                k: v for k, v in self.viewer_beats.items()
                if now - v <= self.VIEWER_BEAT_TTL
            }
            return any(now - v <= self.VIEWER_BEAT_TTL
                       for v in self.viewer_beats.values())

    def sse_active(self) -> bool:
        """A live SSE viewer is watching; the session cache stays warm for it."""
        with self.clients_lock:
            return bool(self.clients)

    def beat_viewer(self, vid: str) -> None:
        with self.clients_lock:
            self.viewer_beats[vid] = time.time()

    def publish(self) -> None:
        with self.clients_lock:
            clients = list(self.clients)
        if not clients:
            return
        data = json.dumps(self.snapshot(), ensure_ascii=False)
        for q in clients:
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait(data)
            except Exception:
                pass

    def update(self, **kw) -> None:
        with self.lock:
            self.state.update(kw)
            self.state["updated_at"] = utcnow()
        self.publish()

    def add_client(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=64)
        with self.clients_lock:
            self.clients.append(q)
        return q

    def remove_client(self, q: queue.Queue) -> None:
        with self.clients_lock:
            if q in self.clients:
                self.clients.remove(q)

    def _set_tern_ok(self, ok: bool, detail: str = "") -> None:
        ok = bool(ok)
        if ok == self.tern_ok:
            return
        self.tern_ok = ok
        with self.lock:
            self.state["tern_ok"] = ok
            self.state["updated_at"] = utcnow()
        self.publish()
        fields = {"ok": ok}
        if not ok and detail:
            fields["error"] = detail[:200]
        self.log("tern_health", **fields)

    def _request_stale(self, gen: int | None) -> bool:
        """True when a newer request started or the user cancelled this one."""
        if gen is None:
            return False
        with self.lock:
            return gen != getattr(self, "_request_gen", 0)

    def cancel_pending(self) -> None:
        cancelled_command = None
        with self.lock:
            mode = self.state["mode"]
            if mode == "sending":
                # Pre-send wait (routing / busy agent): abort before any prompt
                # reaches Tern. Bumping the generation makes the worker stop at
                # its next checkpoint without touching this reset state.
                self._request_gen = getattr(self, "_request_gen", 0) + 1
                self._idle_gen += 1
                self.flow_busy = False
                cancelled_command = self.state.get("command") or ""
                started = self.state.get("started_at")
                elapsed = max(0, int(time.time() - started)) if started else 0
                target = self.state.get("target") or {}
                site = self.state.get("site") or {}
                self.state.update(
                    mode="idle",
                    command="",
                    reply="",
                    error="",
                    status=IDLE_STATUS,
                    activity="",
                    changed=[],
                    elapsed=0,
                    started_at=None,
                    updated_at=utcnow(),
                )
                self._history_finish_locked(
                    "cancelled", elapsed=elapsed,
                    site=site.get("url") or "", target=target.get("label") or "",
                )
            # each mono flow in its pre-send wait aborts the same way; a
            # turn already running on an agent cannot be recalled
            for mflow in getattr(self, "mono_flows", {}).values():
                if not mflow.busy or mflow.state.get("mode") != "sending":
                    continue
                mflow.cancelled = True
                mflow.busy = False
                mflow.gen += 1
                mflow.idle_gen += 1
                cancelled_command = cancelled_command or (mflow.state.get("command") or "")
                m_started = mflow.state.get("started_at")
                m_elapsed = max(0, int(time.time() - m_started)) if m_started else 0
                m_target = mflow.state.get("target") or {}
                m_site = self.state.get("site") or {}
                hid, mflow.history_id = mflow.history_id, ""
                self._history_finish_for(
                    hid, "cancelled", elapsed=m_elapsed,
                    site=m_site.get("url") or "",
                    target=m_target.get("label") or "",
                )
                mflow.state.update(
                    mode="idle",
                    command="",
                    reply="",
                    error="",
                    status="",
                    activity="",
                    changed=[],
                    elapsed=0,
                    started_at=None,
                    updated_at=utcnow(),
                )
        self.publish()
        if cancelled_command is not None:
            self.log("request_cancelled", stage="user", command=cancelled_command[:200])

    # ---- request flow -------------------------------------------------------
    def start_request(self, command: str, source: str = "typed",
                      undo_id: str | None = None,
                      mono_session: str | None = None,
                      mono_id: str | None = None,
                      force: bool = False) -> dict:
        command = " ".join((command or "").split())
        if undo_id is not None and not command:
            command = "undo last change"
        if not command:
            return {"ok": False, "error": "empty command"}
        undo_mode = undo_id is not None or undo.is_undo_command(command)
        if source == "mono" and not undo_mode:
            return self._start_mono_request(command, mono_session, mono_id, force=force)
        with self.lock:
            if self.flow_busy:
                return {"ok": False, "error": "busy"}
            if source == "mono":
                # replies are attributed by vid so each mono only shows the
                # answer to the ask it sent
                self.state["mono_id"] = str(mono_id or "")
            self.flow_busy = True
            self._idle_gen += 1
            self._request_gen = getattr(self, "_request_gen", 0) + 1
            gen = self._request_gen
            self.state.update(
                mode="sending",
                command=command,
                reply="",
                error="",
                status="Undoing last change…" if undo_mode else "Finding the right agent…",
                activity="",
                changed=[],
                elapsed=0,
                started_at=time.time(),
                updated_at=utcnow(),
            )
            self._history_start_locked(command, source)
        self.publish()
        self.log("send", source=source, command=command, undo=undo_mode)
        target = self._undo_worker if undo_mode else self._request_worker
        args = ((undo_id, gen) if undo_mode
                else (command, gen, source, mono_session, _MainFlow(self)))
        threading.Thread(target=target, args=args, daemon=True).start()
        return {"ok": True}

    def _start_mono_request(self, command: str, mono_session: str | None,
                            mono_id: str | None, force: bool = False) -> dict:
        """Start (or refuse) one mono's own ask. Other monos' flows do not
        block it: only a second ask on the same mono does — unless it is a
        quick-send (``force``), which supersedes the running turn so the
        agent can be interrupted and the new ask delivered at once."""
        vid = str(mono_id or "")
        key = vid or "mono"
        old_hid = ""
        old_elapsed = 0
        with self.lock:
            flows = getattr(self, "mono_flows", None)
            if flows is None:
                flows = self.mono_flows = {}
            flow = flows.get(key)
            if flow is not None and flow.busy:
                if not force:
                    return {"ok": False, "error": "busy"}
                # quick-send: the old worker sees a stale gen on its next
                # check (a harness child is terminated by its cancel hook),
                # and its history row is closed as cancelled
                old_hid = flow.history_id
                flow.history_id = ""
                started = flow.state.get("started_at")
                old_elapsed = max(0, int(time.time() - started)) if started else 0
                flow.gen += 1
                flow.idle_gen += 1
            if flow is None:
                flow = _MonoFlow(self, key)
                flows[key] = flow
            flow.gen += 1
            gen = flow.gen
            flow.cancelled = False
            flow.busy = True
            flow.idle_gen += 1
            flow.state.update(
                mode="sending",
                command=command,
                target=None,
                reply="",
                error="",
                status="Sending now…" if force else "Finding the right agent…",
                activity="",
                changed=[],
                elapsed=0,
                started_at=time.time(),
                updated_at=utcnow(),
            )
            flow.history_id = self._history_start_for(command, "mono")
            if old_hid:
                self._history_finish_for(old_hid, "cancelled", elapsed=old_elapsed)
        self.publish()
        self.log("send", source="mono", command=command, undo=False,
                 mono=vid, force=bool(force))
        threading.Thread(
            target=self._request_worker,
            args=(command, gen, "mono", mono_session, flow, force),
            daemon=True).start()
        return {"ok": True}

    def _mono_idle_fire(self, flow: "_MonoFlow", idle_gen: int) -> None:
        """After a mono's done/error hold, its slot settles to idle so the
        frontend stops treating the last answer as fresh."""
        with self.lock:
            if flow.idle_gen != idle_gen or flow.busy:
                return
            if flow.state.get("mode") not in ("done", "error"):
                return
            flow.state.update(
                mode="idle",
                command="",
                reply="",
                error="",
                status="",
                activity="",
                changed=[],
                elapsed=0,
                started_at=None,
                updated_at=utcnow(),
            )
        self.publish()

    # ---- request history ----------------------------------------------------
    def _bump_history_seq_locked(self) -> None:
        self.history_seq = int(getattr(self, "history_seq", 0)) + 1
        if isinstance(getattr(self, "state", None), dict):
            self.state["history_seq"] = self.history_seq

    def _history_start_for(self, command: str, source: str) -> str:
        store = getattr(self, "history", None)
        if store is None:
            return ""
        try:
            entry = store.start(command, source=source)
        except Exception:
            return ""
        if entry and entry.get("id"):
            self._bump_history_seq_locked()
            return entry["id"]
        return ""

    def _history_finish_for(self, entry_id: str, status: str, **fields) -> None:
        store = getattr(self, "history", None)
        if store is None or not entry_id:
            return
        try:
            updated = store.finish(entry_id, status, **fields)
        except Exception:
            return
        if updated is not None:
            self._bump_history_seq_locked()

    def _history_start_locked(self, command: str, source: str) -> None:
        self._history_entry_id = self._history_start_for(command, source)

    def _history_finish_locked(self, status: str, **fields) -> None:
        entry_id = getattr(self, "_history_entry_id", "")
        self._history_entry_id = ""
        self._history_finish_for(entry_id, status, **fields)

    def _annotate_undo_locked(self, entries: list[dict]) -> None:
        ustore = getattr(self, "undo", None)
        if ustore is None or not entries:
            return
        try:
            records = ustore.records()
        except Exception:
            return
        by_id = {r.get("id"): r for r in records if isinstance(r, dict)}
        latest_by_cwd: dict[str, str] = {}
        for r in records:  # newest-first
            if not isinstance(r, dict):
                continue
            cwd = undo.cwd_key(r.get("cwd"))
            if cwd and cwd not in latest_by_cwd:
                latest_by_cwd[cwd] = str(r.get("id") or "")
        for e in entries:
            rec = by_id.get(e.get("id"))
            if rec is None:
                continue
            if rec.get("undone_at"):
                e["undone"] = True
            elif latest_by_cwd.get(undo.cwd_key(rec.get("cwd"))) == str(rec.get("id")):
                e["can_undo"] = True

    def history_snapshot(self) -> dict:
        store = getattr(self, "history", None)
        try:
            entries = store.entries() if store is not None else []
        except Exception:
            entries = []
        self._annotate_undo_locked(entries)
        with self.lock:
            seq = int(getattr(self, "history_seq", 0))
        return {"ok": True, "seq": seq, "entries": entries}

    def _capture_undo(self, before: dict | None, cwd: str, site_url: str,
                      command: str, target_label: str,
                      record_id: str | None = None) -> list[str]:
        """Record the turn's undo entry and return the changed relative paths."""
        store = getattr(self, "undo", None)
        if store is None or not before or not cwd:
            return []
        try:
            after = undo.snapshot_text(cwd)
            if record_id is None:
                with self.lock:
                    record_id = getattr(self, "_history_entry_id", "")
            entry_id = record_id
            rec = undo.build_record(
                before, after, record_id=entry_id, cwd=cwd, site=site_url,
                command=command, target=target_label,
            )
            if rec is None:
                return []
            store.add(rec)
            paths = [str(f.get("path") or "") for f in rec.get("files", []) if isinstance(f, dict)]
            paths = [p for p in paths if p]
            self.log("undo_saved", id=rec["id"], files=paths)
            return paths
        except Exception as exc:
            self.log("undo_capture_error", error=str(exc))
            return []

    def _undo_worker(self, record_id: str | None = None, gen: int | None = None) -> None:
        try:
            if self._request_stale(gen):
                self.log("request_cancelled", stage="undo")
                return
            started = self.state.get("started_at") or time.time()
            with self.lock:
                cwd = (self.state.get("site") or {}).get("cwd") or ""
            store = getattr(self, "undo", None)
            if store is None:
                self.fail("Undo isn't available right now.", gen=gen)
                return
            if record_id:
                rec = store.get(str(record_id))
                if rec is None:
                    self.fail("Nothing to undo for that change.", gen=gen)
                    return
            else:
                if not cwd:
                    self.fail("No website is open to undo changes on.", gen=gen)
                    return
                rec = store.latest_for(cwd)
                if rec is None:
                    self.fail("Nothing to undo yet — no site change has been recorded.", gen=gen)
                    return
            if rec.get("undone_at"):
                self.fail("The last change was already undone — nothing else to undo.", gen=gen)
                return
            root = rec.get("cwd") or cwd
            res = undo.restore_record(root, rec)
            if not res.get("ok"):
                self.fail(res.get("error") or "Couldn't undo the last change.", gen=gen)
                return
            store.mark_undone(str(rec.get("id") or ""))
            if self._request_stale(gen):
                self.log("request_cancelled", stage="undo-restored")
                return
            paths = res.get("files") or []
            names = ", ".join(Path(p).name for p in paths[:3])
            if len(paths) > 3:
                names += f" +{len(paths) - 3}"
            if len(paths) == 1:
                reply = f"Undid the last change — reverted {names}."
            else:
                reply = f"Undid the last change — reverted {len(paths)} files ({names})."
            elapsed = max(0, int(time.time() - started))
            self.log("undo", id=rec.get("id"), files=paths, root=root)
            self.succeed(reply, elapsed, gen=gen)
        except Exception as exc:
            self.log("crash", error=str(exc), trace=traceback.format_exc()[-2000:])
            self.fail(f"Something went wrong: {exc}", gen=gen)

    def clear_history(self) -> dict:
        store = getattr(self, "history", None)
        if store is not None:
            try:
                store.clear()
            except Exception:
                pass
        with self.lock:
            self._history_entry_id = ""
            self._bump_history_seq_locked()
            self.state["updated_at"] = utcnow()
        self.publish()
        self.log("history_clear")
        return {"ok": True}

    def fail(self, message: str, gen: int | None = None) -> None:
        with self.lock:
            if gen is not None and gen != getattr(self, "_request_gen", 0):
                stale = True
            else:
                stale = False
                self.flow_busy = False
                started = self.state.get("started_at")
                elapsed = max(0, int(time.time() - started)) if started else 0
                target = self.state.get("target") or {}
                site = self.state.get("site") or {}
                self.state.update(
                    mode="error",
                    error=message,
                    status="",
                    activity="",
                    changed=[],
                    updated_at=utcnow(),
                )
                self._history_finish_locked(
                    "error", error=message, elapsed=elapsed,
                    site=site.get("url") or "", target=target.get("label") or "",
                )
        if stale:
            self.log("request_cancelled", stage="fail")
            return
        self.publish()
        self.log("error", message=message)
        self._schedule_idle(int(self.config.get("error_hold_ms", 7000)))

    def succeed(self, reply: str, elapsed: int, changed: list | None = None,
                gen: int | None = None) -> None:
        cleaned = clean_reply(reply) or "Updated"
        changed_paths = history.clean_paths(changed)
        with self.lock:
            if gen is not None and gen != getattr(self, "_request_gen", 0):
                stale = True
            else:
                stale = False
                self.flow_busy = False
                target = self.state.get("target") or {}
                site = self.state.get("site") or {}
                self.state.update(
                    mode="done",
                    reply=cleaned,
                    error="",
                    status="Updated",
                    activity="",
                    changed=changed_paths,
                    elapsed=elapsed,
                    reload_seq=int(self.state.get("reload_seq", 0)) + 1,
                    updated_at=utcnow(),
                )
                self._history_finish_locked(
                    "done", reply=cleaned, elapsed=elapsed,
                    site=site.get("url") or "", target=target.get("label") or "",
                    changed=changed_paths,
                )
        if stale:
            self.log("request_cancelled", stage="succeed")
            return
        self.publish()
        self.log("done", elapsed=elapsed, reply=(reply or "")[:400], changed=len(changed_paths))
        self._schedule_idle(int(self.config.get("done_hold_ms", 9000)))

    def _schedule_idle(self, ms: int) -> None:
        with self.lock:
            self._idle_gen += 1
            gen = self._idle_gen
        threading.Timer(max(0, ms) / 1000.0, self._idle_fire, args=(gen,)).start()

    def _idle_fire(self, gen: int) -> None:
        with self.lock:
            if gen != self._idle_gen or self.flow_busy:
                return
            if self.state["mode"] not in ("done", "error"):
                return
            self.state.update(
                mode="idle",
                command="",
                reply="",
                error="",
                status=IDLE_STATUS,
                activity="",
                changed=[],
                elapsed=0,
                started_at=None,
                updated_at=utcnow(),
            )
        self.publish()

    def _resolve_site(self) -> tuple[str, dict]:
        with self.lock:
            url = self.state["site"].get("url") or ""
            user_set = self._site_user_locked
        if not url or not user_set:
            agents = tern.list_agents()
            fresh = tern.discover_site_url(agents, self.config)
            if fresh and not user_set:
                url = fresh
        if not url:
            return "", {}
        ctx = tern.site_context(url)
        return url, ctx

    def _request_worker(self, command: str, gen: int | None = None,
                        caller: str = "typed",
                        mono_session: str | None = None,
                        flow=None, force: bool = False) -> None:
        # the typed flow lives in state; each mono has its own slot so
        # two monos can work at the same time
        run = _FlowRun(flow if flow is not None else _MainFlow(self), gen)

        def cancelled(stage: str) -> bool:
            if run.stale():
                self.log("request_cancelled", stage=stage)
                return True
            return False

        try:
            if cancelled("start"):
                return
            mono = caller == "mono"
            # routing source: mono never scores or remembers a site target,
            # the typed path reassigns this from _route_site below
            source = "mono_session" if mono else caller
            site_url, ctx = self._resolve_site()
            if cancelled("resolve-site"):
                return
            with self.lock:
                self.state["site"] = {
                    "url": site_url,
                    "title": ctx.get("title", ""),
                    "project": ctx.get("project", ""),
                    "reachable": bool(ctx.get("reachable")),
                    "cwd": ctx.get("cwd") or "",
                }
            if mono:
                # Mono is tied to its own session, not to whatever site the
                # browser happens to show: route by the mono_session binding
                # and skip the site gates entirely.
                pinned = str(mono_session or "").strip()
                if not pinned:
                    # "new": an unbound Mono starts a brand-new session for
                    # this ask and binds to it. The legacy config pin never
                    # swallows a Mono ask: its pill says "new", so the send
                    # must land in a fresh session, not a pinned pane.
                    self._run_auto_session(run, command, ctx, site_url, cancelled)
                    return
                agents = tern.list_agents()
                if cancelled("list-agents"):
                    return
                chosen = self._mono_agent(agents, override=mono_session)
                self.log("route", site=site_url,
                         chosen=(chosen or {}).get("pane"),
                         session=(chosen or {}).get("ref") or "",
                         source="mono_session" if mono_session else "auto",
                         scores=[])
                if chosen is None:
                    if mono_session:
                        run.fail(f"This Mono's session ({mono_session}) no longer exists. Pick another one from its settings (gear).")
                    else:
                        run.fail("No sessions found to connect to automatically. Start a harness session or pick one from the settings (gear).")
                    return
                target = self._target_payload(chosen, ctx, "mono_session")
                run.update(target=target, status="Waiting for agent…")
                # A session without a live Tern pane (an omp session resumed
                # from disk, or another harness like opencode) runs on its own.
                if not chosen.get("live") or chosen.get("harness") == "opencode":
                    self._run_harness_session(run, chosen, command, ctx, site_url, cancelled)
                    return
            else:
                # With a known site, fail fast on an unreachable preview before
                # asking Tern (or anything else) for agents.
                if site_url:
                    tern.save_last_site(site_url)
                    if cancelled("site"):
                        return
                    if not ctx.get("reachable"):
                        run.fail(f"Can't reach {site_url} — is its dev server running?")
                        return
                agents = tern.list_agents()
                if cancelled("list-agents"):
                    return
                if not agents:
                    # No Tern (macOS/Windows desktop, or Tern is closed):
                    # typed asks drive a harness session directly —
                    # the binding on the primary Mono (or config), else the
                    # session working in the site's project directory.
                    chosen, source = self._route_harness_session(ctx)
                    self.log("route", site=site_url,
                             chosen=(chosen or {}).get("ref"),
                             session=(chosen or {}).get("ref") or "",
                             source=source, scores=[])
                    if chosen is None:
                        run.fail("No session is bound to Mono. Pick a session in Mono's settings (gear) to send asks.")
                        return
                    target = self._target_payload(chosen, ctx, source)
                    run.update(target=target, status="Waiting for agent…")
                    self._run_harness_session(run, chosen, command, ctx, site_url,
                                              cancelled, mono=False)
                    return
                if not site_url:
                    run.fail("No website found to view yet. Open the site you're building, or set site_url in ~/.config/mono/config.json.")
                    return
                run.update(status="Finding the right agent…")
                chosen, scores, source, stored = self._route_site(ctx, agents)
                if cancelled("route"):
                    return
                self.log("route", site=site_url, chosen=(chosen or {}).get("pane"), source=source, scores=scores)
                if chosen is None:
                    top = scores[0]["title"] if scores else "none"
                    run.fail(f"No agent seems to be working on {ctx.get('project') or site_url} (closest: {top}).")
                    return
                target = self._target_payload(chosen, ctx, source)
            run.update(target=target, status="Waiting for agent…")

            # Wait for a busy or waiting agent to become idle before sending.
            pane = target["pane"]
            window = target.get("window") or ""
            current = chosen
            waited_input = False
            st = tern.agent_state(current)
            # quick-send: stop the running turn now so the new ask goes in
            # right away instead of queueing behind it (Tern's send-now)
            last_kick = 0.0
            force_kicks = 0
            if force and mono:
                if st in ("working", "waiting_input"):
                    run.update(status="Interrupting agent…")
                    last_kick = time.time()
                    try:
                        ok_kick = tern.interrupt_pane(pane, window=window)
                    except Exception as exc:
                        ok_kick = False
                        self.log("interrupt_error", error=str(exc))
                    force_kicks += 1
                    self.log("interrupt", pane=pane, state=st, ok=bool(ok_kick), via="bridge")
                    time.sleep(0.2)
                    current = tern.find_agent(tern.list_agents(), pane) or current
                    st = tern.agent_state(current)
                deadline = time.time() + 45
            else:
                deadline = time.time() + 240
            while st in ("working", "waiting_input") and time.time() < deadline:
                if cancelled("waiting-agent"):
                    return
                started_wait = run.get("started_at")
                elapsed_wait = int(time.time() - started_wait) if started_wait else 0
                if force and mono and time.time() - last_kick >= 4.0:
                    # an interrupt can be missed while the pane is mid-step;
                    # keep asking until it stops (or the wait deadline), and
                    # alternate the bridge call with a raw Escape keypress
                    last_kick = time.time()
                    try:
                        if force_kicks % 2 == 0:
                            ok_kick = tern.press_escape(pane, window=window)
                        else:
                            ok_kick = tern.interrupt_pane(pane, window=window)
                    except Exception as exc:
                        ok_kick = False
                        self.log("interrupt_error", error=str(exc))
                    force_kicks += 1
                    self.log("interrupt", pane=pane, state=st, ok=bool(ok_kick),
                             via="escape" if (force_kicks - 1) % 2 == 0 else "bridge",
                             retry=True)
                if force:
                    run.update(mode="sending", reply="",
                               status="Interrupting agent…" if elapsed_wait < 10
                               else "Waiting for agent…",
                               activity="", elapsed=elapsed_wait)
                elif st == "waiting_input":
                    waited_input = True
                    run.update(
                        mode="needs_input",
                        reply=clean_reply(current.get("last_message")) or "The agent needs your input.",
                        status="Agent needs your answer in Tern — waiting…",
                        activity="",
                        elapsed=elapsed_wait,
                    )
                elif run.get("mode") == "needs_input":
                    run.update(
                        mode="sending",
                        reply="",
                        status="Agent is continuing — waiting…",
                        elapsed=elapsed_wait,
                    )
                else:
                    run.update(status="Agent is busy — waiting…", elapsed=elapsed_wait)
                time.sleep(1.0)
                if cancelled("waiting-agent"):
                    return
                row = tern.find_agent(tern.list_agents(), pane)
                if row is None:
                    run.fail("The agent closed before the change could be sent.")
                    return
                current = row
                st = tern.agent_state(current)
            if cancelled("waiting-agent"):
                return
            if st == "waiting_input":
                run.fail("The agent is still waiting for your answer.")
                return
            if st == "exited":
                run.fail("The agent has exited.")
                return
            if waited_input:
                run.update(
                    mode="sending",
                    reply="",
                    status="Waiting for agent…",
                )
                self.log("waiting_input_resumed", pane=pane)

            if not (force and st in ("working", "waiting_input")):
                try:
                    tern.ensure_thinking_medium(pane, ctx.get("cwd") or "")
                except Exception as exc:
                    self.log("effort_error", error=str(exc))
            prompt = self._build_prompt(command, mono, ctx, site_url)
            # undo snapshots must come from the target session's project, not
            # from whichever site the browser showed
            site_cwd = (chosen.get("cwd") if mono else ctx.get("cwd")) or ""
            before_snapshot = None
            # Tern's admission status decides what happened:
            #   accepted - dispatched into the agent
            #   queued   - held until the pane is "ready"
            #   busy     - NOT retained (a pending prompt already exists)
            # "queued"/"busy" leave the agent idle at its prompt while every
            # later ask is dropped, so when the pane shows no live turn
            # deliver the ask straight into the pane like typing would.
            response = None
            delivery = ""
            admit_deadline = time.time() + 30
            while time.time() < admit_deadline:
                if cancelled("pre-send"):
                    return
                if site_cwd and before_snapshot is None:
                    before_snapshot = undo.snapshot_text(site_cwd)
                response = tern.bridge_ask(pane, prompt)
                if cancelled("after-ask"):
                    return
                if not response or not response.get("ok"):
                    # omp panes the user started in a shell (not Tern agent
                    # blocks) are listed by our session discovery but are
                    # unknown to cx.agents: type the ask in like a person
                    err = str((response or {}).get("error") or "")
                    if "pane runs no agent" in err:
                        if tern.type_into_pane(pane, prompt, window=window):
                            self.log("ask_typed", pane=pane,
                                     tern_status="no-agent-block")
                            delivery = "typed"
                            response = {"ok": True, "status": "typed"}
                        else:
                            response = dict(response or {},
                                            error="This session's pane cannot receive messages from Tern.")
                    break
                status = str(response.get("status") or "accepted")
                if status == "accepted":
                    delivery = status
                    break
                row = tern.find_agent(tern.list_agents(), pane)
                idle_now = (row is not None and not row.get("busy")
                            and tern.agent_state(row) != "working")
                if idle_now:
                    time.sleep(0.5)
                    row = tern.find_agent(tern.list_agents(), pane)
                    idle_now = (row is not None and not row.get("busy")
                                and tern.agent_state(row) != "working")
                if idle_now and tern.type_into_pane(pane, prompt, window=window):
                    self.log("ask_typed", pane=pane, tern_status=status)
                    delivery = "typed"
                    response = dict(response, status="typed")
                    break
                before_snapshot = None
                time.sleep(1.0)
            self.log("ask", pane=pane, response=response)
            if not response or not response.get("ok") or not delivery:
                if response and response.get("status") == "busy":
                    run.fail("The agent is still busy with another turn.")
                elif response and response.get("ok"):
                    run.fail("The bridge kept the message pending and the agent never started.")
                else:
                    err = (response or {}).get("error") or "The bridge did not accept the prompt."
                    run.fail(err)
                return
            if source == "score":
                tern.remember_target(site_url, chosen)
                self.log("target_remember", site=site_url, pane=chosen.get("pane"), source="send")
                target = self._target_payload(chosen, ctx, "sticky")
                run.update(target=target)

            baseline = current.get("last_message")
            session_file = str(chosen.get("omp_session_file") or "")
            baseline_done = tern.session_done_count(session_file) if session_file else 0
            started = time.time()
            saw_working = False
            if run.stale():
                self.log("request_cancelled", stage="handoff")
                return
            run.update(
                mode="working",
                status="Thinking…",
                elapsed=0,
                started_at=started,
            )
            self.log("working", pane=pane, panel=target.get("label"), project=ctx.get("project"))
            first_poll = 0.35
            activity = ""
            phase = ""
            last_activity_poll = 0.0
            last_agent_poll = 0.0
            agents_cache: list[dict] = []
            while True:
                time.sleep(first_poll)
                first_poll = 1.0
                now = time.time()
                elapsed = int(now - started)
                if now - last_agent_poll >= 1.0:
                    last_agent_poll = now
                    agents_cache = tern.list_agents()
                row = tern.find_agent(agents_cache, pane)
                if row is None:
                    # Re-check once before declaring the agent gone (a watcher can close it).
                    row = tern.find_agent(tern.list_agents(), pane)
                if row is None:
                    run.fail("The agent closed while working.")
                    return
                st = tern.agent_state(row)
                if st == "working":
                    saw_working = True
                    if now - last_activity_poll >= 1.0:
                        last_activity_poll = now
                        try:
                            messages = tern.get_transcript(
                                pane, last=8, window=window, timeout=4,
                                session_file=str(row.get("omp_session_file") or session_file),
                            )
                        except Exception:
                            messages = []
                        found = tern.latest_activity(messages)
                        if found:
                            activity = found
                        phase = tern.latest_phase(messages) or phase
                    run.update(
                        mode="working",
                        elapsed=elapsed,
                        status=tern.PHASE_WORDS.get(phase, "Thinking…"),
                        activity=activity,
                    )
                elif st == "waiting_input":
                    saw_working = True
                    run.update(
                        mode="needs_input",
                        elapsed=elapsed,
                        activity="",
                        reply=clean_reply(row.get("last_message")) or "The agent needs your input.",
                        status="Needs input",
                    )
                elif st == "exited":
                    run.fail("The agent exited while working on the change.")
                    return
                elif st == "idle":
                    row_sf = str(row.get("omp_session_file") or session_file)
                    reply = row.get("last_message") or ""
                    # The agents list reports idle a beat before any reply and
                    # its last_message is usually empty; the omp session file
                    # already holds the answer (a fast turn can finish before
                    # a single working poll ever lands). A turn is done when
                    # the session gained a final assistant message since the
                    # ask was delivered.
                    done_now = tern.session_done_count(row_sf) if row_sf else 0
                    new_done = bool(row_sf) and done_now > baseline_done
                    fresh = ""
                    if (not reply) or new_done or (reply == baseline):
                        fresh = tern.latest_reply(
                            tern.get_transcript(pane, last=6, window=window, timeout=4,
                                                session_file=row_sf)
                        )
                    new_reply = bool(reply) and reply != baseline
                    new_fresh = bool(fresh) and (
                        clean_reply(fresh) != clean_reply(baseline or "")
                        or new_done
                    )
                    if (saw_working or new_reply or new_fresh) and elapsed >= 1:
                        if not new_reply:
                            reply = fresh
                        changed = self._capture_undo(
                            before_snapshot, site_cwd, site_url, command,
                            target.get("label") or "",
                            record_id=run.history_id,
                        )
                        run.succeed(reply or "Updated", elapsed, changed)
                        return
                    if not saw_working and elapsed > 25:
                        run.fail("The agent didn't start working. Check its window for a question or error.")
                        return
                    if elapsed > 900:
                        run.fail("Timed out waiting for the agent (15 minutes).")
                        return
        except Exception as exc:
            self.log("crash", error=str(exc), trace=traceback.format_exc()[-2000:])
            run.fail(f"Something went wrong: {exc}")

    # ---- site discovery -----------------------------------------------------
    def init_site(self) -> None:
        cfg_url = self.config.get("site_url")
        if cfg_url:
            self.set_site(cfg_url, user=False)
        else:
            threading.Thread(target=self._discover_site_once, daemon=True).start()

    def _discover_site_once(self) -> None:
        try:
            agents = tern.list_agents()
            url = tern.discover_site_url(agents, self.config)
            if url:
                self.set_site(url, user=False)
                self.log("site_discovered", url=url)
        except Exception as exc:
            self.log("site_discover_error", error=str(exc))

    def set_site(self, url: str, user: bool = True) -> dict:
        url = (url or "").strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return {"ok": False, "error": "site URL must start with http:// or https://"}
        ctx = tern.site_context(url)
        with self.lock:
            self._site_user_locked = bool(user)
            self.state["site"] = {
                "url": url,
                "title": ctx.get("title", ""),
                "project": ctx.get("project", ""),
                "reachable": bool(ctx.get("reachable")),
                "cwd": ctx.get("cwd") or "",
            }
            self.state["updated_at"] = utcnow()
        self.publish()
        tern.save_last_site(url)
        self.log("site_set", url=url, title=ctx.get("title"), project=ctx.get("project"), user=user)
        threading.Thread(target=self.preview_target, daemon=True).start()
        return {"ok": True, "site": self.snapshot()["site"]}

    def _route_site(self, ctx: dict, agents: list[dict]):
        """Route a site using its persisted target (pin/sticky) before scoring."""
        url = ctx.get("url") or ""
        stored = tern.get_site_target(url) if url else None
        chosen, scores = tern.route_agent(
            ctx, agents, config=self.config, target=stored, score_all=False
        )
        source = "score"
        if chosen is not None:
            for e in scores:
                if str(e.get("pane")) == str(chosen.get("pane")):
                    source = e.get("chosen_by") or "score"
                    break
        if stored and agents and tern.find_target_agent(stored, agents) is None:
            tern.clear_site_target(url)
            self.log("target_cleared", site=url, pane=stored.get("pane"), pinned=bool(stored.get("pinned")))
            stored = None
        used = stored if source in ("pinned", "sticky") else None
        return chosen, scores, source, used

    def _mono_agent(self, agents: list[dict],
                    override: str | None = None) -> dict | None:
        """The session a mono is bounded to.

        `override` is the per-mono binding sent with the ask: a session ref
        (`omp:<uuid>`, `opencode:<id>`), or a legacy Tern pane id / title
        substring. Refs survive Tern restarts: an omp session without a
        live pane resolves from its file and runs headless. An empty
        binding ("auto") is handled before this (a fresh session is started,
        see _run_auto_session); a configured `mono_session` still applies.
        """
        binding = str(override or self.config.get("mono_session") or "").strip()
        if not binding:
            return None
        return hs.resolve(binding, agents)

    def _target_payload(self, chosen: dict, ctx: dict, source: str) -> dict:
        info = tern.target_info(chosen, ctx, pinned=(source == "pinned"))
        info["ref"] = chosen.get("ref") or ""
        info["harness"] = chosen.get("harness") or (
            "omp" if chosen.get("omp_session_file") else "")
        info["live"] = bool(chosen.get("live", chosen.get("pane") is not None))
        info["sticky"] = source in ("pinned", "sticky")
        return info

    def _route_harness_session(self, ctx: dict) -> tuple[dict | None, str]:
        """Where a typed ask goes when no Tern agent is available.

        1. ``mono_session`` from config (explicit override)
        2. the session bound to the primary Mono (first bound entry in the
           mono-instance list) — the desktop app's normal binding
        3. the most recent harness session whose cwd/project matches the
           site being viewed, when a site URL is known
        """
        refs: list[tuple[str, str]] = []
        cfg_binding = str(self.config.get("mono_session") or "").strip()
        if cfg_binding:
            refs.append((cfg_binding, "mono_session"))
        for binding in self._primary_mono_bindings():
            refs.append((binding, "mono_binding"))
        for ref, source in refs:
            try:
                row = hs.resolve(ref, [])
            except Exception:
                row = None
            if row is not None:
                return row, source
        site_cwd = str(ctx.get("cwd") or "").strip()
        project = str(ctx.get("project") or "").strip().lower()
        if site_cwd or project:
            try:
                rows = hs.catalog([])
            except Exception:
                rows = []
            cwd_l = site_cwd.replace("\\", "/").rstrip("/").lower()
            for row in rows:
                rcwd = str(row.get("cwd") or "").replace("\\", "/").rstrip("/").lower()
                if cwd_l and rcwd == cwd_l:
                    return row, "site_cwd"
                leaf = rcwd.rsplit("/", 1)[-1] if rcwd else ""
                if project and (project == leaf or project in str(row.get("label") or "").lower()):
                    return row, "site_project"
        return None, ""

    def _primary_mono_bindings(self) -> list[str]:
        """Session refs bound to Mono instances, in list order (primary first)."""
        try:
            data = json.loads((STATE_DIR / "mono-list.json").read_text(encoding="utf-8"))
        except Exception:
            return []
        out: list[str] = []
        if isinstance(data, list):
            for row in data:
                if isinstance(row, dict):
                    sess = str(row.get("session") or "").strip()
                    if sess:
                        out.append(sess)
        return out

    def _build_prompt(self, command: str, mono: bool, ctx: dict, site_url: str) -> str:
        if mono or not site_url:
            # the site template would stamp the browser's site onto a
            # request meant for mono's own project (or onto no site at all
            # when Mono runs standalone on the desktop): pass the ask through
            prompt = command
        else:
            prompt = self.config.get("prompt_template", "{command}").format(
                site_url=site_url, command=command, project=ctx.get("project") or "",
            )
        prompt += ("\n\nAnswer in one short sentence (18 words or fewer). "
                   "No markdown, no file names, no coordinates.")
        return prompt

    def _auto_prompt(self, command: str, ctx: dict, site_url: str) -> str:
        """First message for a brand-new session started by Mono's auto
        binding: it has no prior context, gets what the user is looking at,
        and learns how to look at the screen when the request is unclear."""
        lines = ["Mono just started this new session for you — there is no earlier conversation."]
        bits = []
        if site_url:
            bits.append(f"site: {site_url}")
        if ctx.get("title"):
            bits.append(f"window title: {ctx.get('title')}")
        if ctx.get("project"):
            bits.append(f"project: {ctx.get('project')}")
        if ctx.get("cwd"):
            bits.append(f"project directory: {ctx.get('cwd')}")
        if bits:
            lines.append("What the user currently has open — " + "; ".join(bits) + ".")
        how = []
        shot = hs.screen_command()
        if shot:
            how.append(f"take a screenshot and read it (`{shot}`)")
        how.append("inspect the active window and open apps with shell commands")
        lines.append("If you don't know what the user is referring to, look at the "
                     "screen first: " + "; ".join(how) + ".")
        lines.append("")
        lines.append("User's request: " + command)
        return "\n".join(lines) + (
            "\n\nAnswer in one short sentence (18 words or fewer). "
            "No markdown, no file names, no coordinates. Reply with only "
            "the final answer - no planning or preamble before it.")

    def _run_auto_session(self, run, command: str, ctx: dict,
                          site_url: str, cancelled) -> None:
        """Mono's "auto" binding: start a brand-new session for this ask.

        The new session is told it has no prior context, what the user is
        looking at and how to screenshot the screen; once created its ref
        is published so Mono binds to it and the chat continues there."""
        prompt = self._auto_prompt(command, ctx, site_url)
        started = time.time()
        run.update(mode="working", status="Thinking…", elapsed=0, started_at=started)
        cwd = str(ctx.get("cwd") or "").strip()
        if not cwd or not Path(cwd).is_dir():
            cwd = str(Path.home())
        before = undo.snapshot_text(cwd) if cwd else None
        self.log("auto_session", cwd=cwd)

        def on_tick(elapsed: float) -> None:
            run.update(mode="working", elapsed=int(elapsed), status="Thinking…")

        row, reply, err = hs.new_session(
            prompt, cwd=cwd, name=hs.session_name_from_command(command),
            cancel=lambda: run.stale(), on_tick=on_tick)
        if run.stale():
            self.log("request_cancelled", stage="auto-session")
            return
        if err or row is None:
            run.fail(err or "Could not start a new session.")
            return
        ref = str(row.get("ref") or "")
        hs.record_auto_session(ref)
        harness = row.get("harness") or ""
        label = row.get("label") or ""
        target = self._target_payload(row, ctx, "auto")
        self.log("route", site=site_url, chosen=None, session=ref,
                 source="auto_new", scores=[])
        self.log("working", pane=None, panel=label,
                 project=ctx.get("project"), harness=harness, session=ref)
        elapsed = int(time.time() - started)
        changed = self._capture_undo(before, cwd, site_url, command, label,
                                     record_id=run.history_id)
        # publish the new binding before succeeding so MonoCore binds this
        # mono to the fresh session (pill updates; the next ask stays there)
        run.update(auto_session=ref, target=target)
        run.succeed(clean_reply(reply) or "Updated", elapsed, changed)

    def _run_harness_session(self, run, chosen: dict, command: str, ctx: dict,
                             site_url: str, cancelled, mono: bool = True) -> None:
        """Deliver a mono's ask to a session with no live Tern pane.

        omp sessions are resumed headless for one turn (`omp -p --session`),
        opencode sessions run through `opencode run --session`. Either way
        the session answers in its own conversation, so a binding never
        goes stale when its Tern pane closes or Tern restarts.
        """
        prompt = self._build_prompt(command, mono, ctx, site_url)
        harness = chosen.get("harness") or "omp"
        label = chosen.get("label") or ""
        session_file = str(chosen.get("omp_session_file") or "")
        started = time.time()
        run.update(mode="working", status="Thinking…", elapsed=0, started_at=started)
        self.log("working", pane=chosen.get("pane"), panel=label,
                 project=ctx.get("project"), harness=harness,
                 session=chosen.get("ref") or "")
        site_cwd = chosen.get("cwd") or (ctx.get("cwd") if not chosen.get("cwd") else "")
        before = undo.snapshot_text(chosen.get("cwd") or site_cwd) if (chosen.get("cwd") or site_cwd) else None

        def on_tick(elapsed: float) -> None:
            status = "Thinking…"
            if session_file:
                try:
                    phase = tern.latest_phase(tern.session_messages(session_file, last=8))
                    if phase:
                        status = tern.PHASE_WORDS.get(phase, "Thinking…")
                except Exception:
                    pass
            run.update(mode="working", elapsed=int(elapsed), status=status)

        reply, err = hs.send(chosen, prompt, cancel=lambda: run.stale(), on_tick=on_tick)
        if run.stale():
            self.log("request_cancelled", stage="harness-session")
            return
        if err:
            run.fail(err)
            return
        elapsed = int(time.time() - started)
        changed = self._capture_undo(before, chosen.get("cwd") or site_cwd, site_url,
                                     command, label, record_id=run.history_id)
        run.succeed(clean_reply(reply) or "Updated", elapsed, changed)

    def preview_target(self) -> None:
        """Route once while idle so the HUD can show which agent will receive commands."""
        try:
            with self.lock:
                url = self.state["site"].get("url") or ""
                busy = self.flow_busy
            if not url or busy:
                return
            ctx = tern.site_context(url)
            agents = tern.list_agents()
            if not agents:
                return
            chosen, scores, source, stored = self._route_site(ctx, agents)
            self.log("preview_route", chosen=(chosen or {}).get("pane"), source=source, scores=scores)
            if chosen is None:
                with self.lock:
                    if self.flow_busy:
                        return
                    had = bool(self.state.get("target"))
                    if had:
                        self.state["target"] = None
                        self.state["updated_at"] = utcnow()
                if had:
                    self.publish()
                return
            if source == "score":
                tern.remember_target(url, chosen)
                self.log("target_remember", site=url, pane=chosen.get("pane"), source="preview")
                source = "sticky"
            info = self._target_payload(chosen, ctx, source)
            with self.lock:
                if self.flow_busy:
                    return
                cur = self.state.get("target") or {}
                if (cur.get("pane") != info["pane"] or bool(cur.get("pinned")) != bool(info["pinned"])
                        or bool(cur.get("sticky")) != bool(info["sticky"])):
                    self.state["target"] = info
                    self.state["updated_at"] = utcnow()
            self.publish()
        except Exception as exc:
            self.log("preview_route_error", error=str(exc))

    def pin_target(self, pane) -> dict:
        """Pin an agent to the current site, or clear the pin with pane=None."""
        with self.lock:
            url = self.state["site"].get("url") or ""
        if not url:
            return {"ok": False, "error": "No website is open yet."}
        ctx = tern.site_context(url)
        agents = tern.list_agents()
        if not agents:
            return {"ok": False, "error": "No agents are reachable. Is the bridge running?"}
        auto = pane is None or pane == "" or pane == "auto"
        if auto:
            tern.clear_site_target(url)
            self.log("target_auto", site=url)
            chosen, scores, source, stored = self._route_site(ctx, agents)
            if chosen is None:
                with self.lock:
                    if not self.flow_busy:
                        self.state["target"] = None
                        self.state["updated_at"] = utcnow()
                self.publish()
                return {"ok": True, "target": None, "source": "none"}
            if source == "score":
                tern.remember_target(url, chosen)
                self.log("target_remember", site=url, pane=chosen.get("pane"), source="auto")
                source = "sticky"
            info = self._target_payload(chosen, ctx, source)
        else:
            agent = tern.find_agent(tern.routable_agents(agents), pane)
            if agent is None:
                return {"ok": False, "error": "That agent is no longer available."}
            if str(agent.get("state")) == "exited":
                return {"ok": False, "error": "That agent has exited."}
            tern.remember_target(url, agent, pinned=True)
            self.log("target_pin", site=url, pane=agent.get("pane"), title=agent.get("title"))
            info = self._target_payload(agent, ctx, "pinned")
            source = "pinned"
        with self.lock:
            if not self.flow_busy:
                self.state["target"] = info
                self.state["updated_at"] = utcnow()
        self.publish()
        return {"ok": True, "target": info, "source": source, "pinned": bool(info.get("pinned"))}

    def agents_snapshot(self) -> dict:
        """Agents with routing scores for the target picker."""
        with self.lock:
            site = dict(self.state["site"])
        url = site.get("url") or ""
        agents = tern.list_agents()
        ctx = tern.site_context(url) if url else None
        stored = tern.get_site_target(url) if url else None
        chosen, scores = (
            tern.route_agent(ctx, agents, config=self.config, target=stored) if ctx else (None, [])
        )
        by_pane = {str(e.get("pane")): e for e in scores}
        out = []
        for a in agents:
            info = tern.target_info(a, ctx)
            e = by_pane.get(str(a.get("pane")), {})
            info.update({
                "routable": a.get("program") == "omp" or a.get("kind") == "agent",
                "score": e.get("score"),
                "reasons": e.get("reasons") or [],
                "chosen_by": e.get("chosen_by"),
                "current": bool(chosen is not None and str(chosen.get("pane")) == str(a.get("pane"))),
                "pinned": bool(stored and stored.get("pinned") and str(stored.get("pane")) == str(a.get("pane"))),
            })
            out.append(info)
        return {
            "ok": True,
            "site": {k: site.get(k, "") for k in ("url", "title", "project")},
            "agents": out,
        }

    def focus_target(self) -> dict:
        """Bring the current target agent's window to the front."""
        with self.lock:
            target = dict(self.state["target"]) if self.state.get("target") else None
        if not target or target.get("pane") is None:
            return {"ok": False, "error": "No target agent to open yet."}
        try:
            tern.run_tern(
                ["focus", str(target["pane"])],
                timeout=5,
                window=target.get("window") or None,
            )
        except Exception as exc:
            self.log("focus_error", pane=target.get("pane"), error=str(exc))
            return {"ok": False, "error": "Couldn't open that agent window. Is the bridge running?"}
        self.log("focus", pane=target.get("pane"), label=target.get("label"))
        return {"ok": True}

    SESSION_PHASE_TTL = 2.0

    def _bound_refs(self) -> list[str]:
        """Session refs the monos are bound to (from mono-list.json)."""
        refs: list[str] = []
        try:
            data = json.loads((STATE_DIR / "mono-list.json").read_text(encoding="utf-8"))
        except Exception:
            return refs
        if isinstance(data, list):
            for m in data:
                if not isinstance(m, dict):
                    continue
                b = str(m.get("session") or "").strip()
                if b and b not in refs:
                    refs.append(b)
        return refs

    def poll_sessions_once(self, now: float | None = None) -> dict:
        """Mirror run state per session ref for the overlay.

        Each mono looks up the session it is bound to (`omp:<uuid>` or
        `opencode:<id>`), so its character shows the loading state whenever
        that session is running — typed in Tern directly, or by another
        mono — not only while its own request flow is active.
        Live Tern panes are mirrored under their pane id (for the auto /
        unbound path) and under their session ref; a bound ref whose
        session is not live in Tern is read from its omp session file.
        Working sessions carry the phase word (Thinking…/Implementing…/
        Applying…); the transcript read is cached for SESSION_PHASE_TTL.
        """
        now = time.time() if now is None else now
        agents = tern.list_agents()
        phases = getattr(self, "_session_phases", None)
        if phases is None:
            phases = self._session_phases = {}
        out: dict[str, dict] = {}

        def phase_for(key: str, session_file: str, window: str | None = None) -> str:
            prev = phases.get(key)
            if prev and now - prev[0] < self.SESSION_PHASE_TTL:
                return prev[1]
            try:
                messages = tern.get_transcript(
                    key, last=8, window=window, timeout=4,
                    session_file=session_file or None)
            except Exception:
                messages = []
            phase = tern.latest_phase(messages)
            phases[key] = (now, phase)
            return phase

        def working_entry(key: str, session_file: str, window: str | None = None) -> dict:
            phase = phase_for(key, session_file, window)
            return {"state": "working", "status": tern.PHASE_WORDS.get(phase, "Working…")}

        for a in agents:
            pane = str(a.get("pane") or "")
            if not pane:
                continue
            sf = str(a.get("omp_session_file") or "")
            ref = f"omp:{hs.session_id_from_file(sf)}" if sf else ""
            key = ref or pane
            state = tern.agent_state(a)
            entry: dict = {"state": state}
            if state == "working":
                entry = working_entry(key, sf, window=a.get("window") or None)
            out[pane] = entry
            if ref:
                out[ref] = entry
            if state != "working":
                phases.pop(key, None)

        for ref in self._bound_refs():
            if ref in out:
                continue
            harness, sid = hs.parse_ref(ref)
            if harness != "omp":
                continue  # legacy pane ids are above; opencode is flow-tracked
            path = hs.find_omp_file(sid)
            if path is None:
                out[ref] = {"state": "idle"}
                continue
            running = tern.session_is_running(str(path))
            if running:
                out[ref] = working_entry(ref, str(path))
            else:
                out[ref] = {"state": "idle"}
                phases.pop(ref, None)

        for key in list(phases):
            if out.get(key, {}).get("state") != "working":
                phases.pop(key, None)
        with self.lock:
            self.sessions = out
        return out

    def session_watch(self) -> None:
        """Keep the per-session run state fresh while a Mono overlay is live."""
        while True:
            time.sleep(1.0)
            try:
                if not (self.viewer_fresh() or self.sse_active()) \
                        and not getattr(self, "mono_flows", None):
                    with self.lock:
                        if getattr(self, "sessions", None):
                            self.sessions = {}
                            self._session_phases = {}
                    continue
                self.poll_sessions_once()
            except Exception:
                continue

    def tern_watch_once(self) -> bool:
        ok, detail = tern.reachable()
        self._set_tern_ok(ok, detail)
        return ok

    def tern_watch(self) -> None:
        while True:
            try:
                self.tern_watch_once()
            except Exception as exc:
                self.log("tern_health_error", error=str(exc))
            time.sleep(8)

    def watch_ui_once(self) -> bool:
        """Publish a new ui_version if the static UI files changed."""
        ver = ui_version()
        with self.lock:
            if self.state.get("ui_version") == ver:
                return False
            self.state["ui_version"] = ver
            self.state["updated_at"] = utcnow()
        self.publish()
        self.log("ui_version", version=ver)
        return True

    def ui_watch(self) -> None:
        while True:
            time.sleep(1.0)
            try:
                self.watch_ui_once()
            except Exception:
                pass

    def watch_site_once(self, now: float | None = None) -> bool:
        """Bump site_seq when the served site directory has settled edits."""
        with self.lock:
            cwd = (self.state.get("site") or {}).get("cwd") or ""
        changed = self.site_watch.poll(cwd, now=now)
        if not changed:
            return False
        with self.lock:
            if ((self.state.get("site") or {}).get("cwd") or "") != cwd:
                return False  # site switched while scanning; next poll reseeds
            self.state["site_seq"] = int(self.state.get("site_seq") or 0) + 1
            seq = self.state["site_seq"]
            self.state["updated_at"] = utcnow()
        self.publish()
        self.log("site_changed", seq=seq, count=len(changed), files=changed[:8])
        return True

    def site_watch_loop(self) -> None:
        while True:
            time.sleep(1.0)
            try:
                self.watch_site_once()
            except Exception:
                pass

    def debug_route(self) -> dict:
        with self.lock:
            url = self.state["site"].get("url") or ""
        if not url:
            return {"ok": False, "error": "no site"}
        ctx = tern.site_context(url)
        agents = tern.list_agents()
        stored = tern.get_site_target(url)
        chosen, scores = tern.route_agent(ctx, agents, config=self.config, target=stored)
        source = "score"
        if chosen is not None:
            for e in scores:
                if str(e.get("pane")) == str(chosen.get("pane")):
                    source = e.get("chosen_by") or "score"
                    break
        return {
            "ok": True,
            "site": {k: ctx.get(k) for k in ("url", "title", "cwd", "project", "hostport", "port", "path", "reachable")},
            "agents": [
                {"pane": a.get("pane"), "title": a.get("title"), "cwd": a.get("cwd"), "state": a.get("state")}
                for a in agents
            ],
            "scores": scores,
            "source": source,
            "site_target": stored,
            "chosen": tern.target_info(chosen, ctx, pinned=(source == "pinned")) if chosen else None,
        }

    def _migrate_mono_refs(self) -> None:
        """Turn legacy pane-id pins in mono-list.json into session refs.

        Pane ids die when Tern restarts; the session ref (`omp:<uuid>`)
        keeps pointing at the same conversation. Unresolvable pins are left
        alone (they may still resolve once that pane's session is live).
        """
        path = STATE_DIR / "mono-list.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, list):
            return
        agents = tern.list_agents()
        changed = False
        out = []
        for m in data:
            if not isinstance(m, dict):
                out.append(m)
                continue
            sess = str(m.get("session") or "").strip()
            if sess and hs.parse_ref(sess)[0] == "":
                row = hs.resolve(sess, agents)
                if row and row.get("ref") and ":" in str(row["ref"]):
                    m = dict(m, session=row["ref"])
                    changed = True
            out.append(m)
        if not changed:
            return
        try:
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            tmp.replace(path)
            self.log("mono_refs_migrated", refs=[m.get("session") for m in out if isinstance(m, dict)])
        except OSError:
            pass

    def start(self) -> None:
        self.log("server_start", version=VERSION)
        try:
            self._migrate_mono_refs()
        except Exception as exc:
            self.log("mono_refs_migrate_error", error=str(exc))
        threading.Thread(target=self.tern_watch, daemon=True).start()
        threading.Thread(target=self.session_watch, daemon=True).start()
        threading.Thread(target=self.ui_watch, daemon=True).start()
        threading.Thread(target=self.site_watch_loop, daemon=True).start()
        self.init_site()
        with self.lock:
            self.state["mode"] = "idle"
            self.state["status"] = IDLE_STATUS
            self.state["updated_at"] = utcnow()
        self.publish()


# ---- HTTP / SSE ---------------------------------------------------------------

SERVER: TernVoice | None = None
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep stderr quiet
        return

    @property
    def app(self) -> TernVoice:
        assert SERVER is not None
        return SERVER

    def _json(self, obj, status: int = 200) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _file(self, rel: str) -> None:
        base = UI_DIR.resolve()
        target = (base / rel).resolve()
        if not str(target).startswith(str(base) + os.sep) and target != base:
            self.send_error(403)
            return
        if not target.is_file():
            self.send_error(404)
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES.get(target.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 1_000_000:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/health":
            snap = self.app.snapshot()
            self._json({
                "ok": True,
                "pid": os.getpid(),
                "version": VERSION,
                "mode": snap["mode"],
                "tern_ok": snap.get("tern_ok"),
                "hud_active": snap.get("hud_active", False),
                "site": snap["site"].get("url", ""),
            })
            return
        if path == "/api/state":
            self._json(self.app.snapshot())
            return
        if path == "/api/events":
            self._sse()
            return
        if path == "/api/debug/route":
            self._json(self.app.debug_route())
            return
        if path == "/api/agents":
            self._json(self.app.agents_snapshot())
            return
        if path == "/api/sessions":
            self._json({"ok": True, "sessions": hs.catalog(),
                        "new_harness": hs.new_session_harness()})
            return
        if path == "/api/history":
            self._json(self.app.history_snapshot())
            return
        if path in ("/", "/index.html"):
            self._file("index.html")
            return
        if path == "/favicon.ico":
            self._file("favicon.svg")
            return
        rel = path.lstrip("/")
        if ".." in rel:
            self.send_error(403)
            return
        self._file(rel)

    def do_POST(self):
        path = urlsplit(self.path).path
        body = self._read_json()
        if path == "/api/cancel":
            self.app.cancel_pending()
            self._json({"ok": True, "state": self.app.snapshot()})
            return
        if path == "/api/command":
            text = str(body.get("text", ""))
            res = self.app.start_request(text, source="typed")
            if not res.get("ok"):
                self._json(res, status=409 if res.get("error") == "busy" else 400)
            else:
                self._json(res)
            return
        if path == "/api/site":
            res = self.app.set_site(str(body.get("url", "")))
            self._json(res, status=200 if res.get("ok") else 400)
            return
        if path == "/api/target":
            if body.get("auto"):
                res = self.app.pin_target(None)
            else:
                res = self.app.pin_target(body.get("pane"))
            self._json(res, status=200 if res.get("ok") else 400)
            return
        if path == "/api/focus":
            res = self.app.focus_target()
            self._json(res, status=200 if res.get("ok") else 400)
            return
        if path == "/api/history/clear":
            self._json(self.app.clear_history())
            return
        if path == "/api/mono":
            text = str(body.get("text", ""))
            res = self.app.start_request(
                text, source="mono",
                mono_session=body.get("session"),
                mono_id=body.get("id"),
                force=bool(body.get("now") or body.get("force")),
            )
            if not res.get("ok"):
                self._json(res, status=409 if res.get("error") == "busy" else 400)
            else:
                self._json(res)
            return
        if path == "/api/mono/beat":
            self.app.beat_viewer(str(body.get("id", "")))
            self._json({"ok": True})
            return
        if path == "/api/undo":
            rid = body.get("id")
            res = self.app.start_request(
                "undo last change", source="typed",
                undo_id=(str(rid) if rid not in (None, "") else None),
            )
            if not res.get("ok"):
                self._json(res, status=409 if res.get("error") == "busy" else 400)
            else:
                self._json(res)
            return
        self._json({"ok": False, "error": "unknown endpoint"}, status=404)

    def _sse(self) -> None:
        q = self.app.add_client()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            initial = json.dumps(self.app.snapshot(), ensure_ascii=False)
            self.wfile.write(f"data: {initial}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    data = q.get(timeout=1.0)
                    self.wfile.write(f"data: {data}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.app.remove_client(q)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        # HTTPServer.server_bind() calls socket.getfqdn(host), a reverse-DNS
        # lookup that can block for 10+ s on some networks (seen on macOS CI
        # runners), delaying the first response. The server only talks to
        # loopback, so keep the bind address as the server name.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def main() -> None:
    global SERVER
    config = load_config()
    host = str(config.get("host", "127.0.0.1"))
    port = int(config.get("port", 4182))
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    app = TernVoice()
    SERVER = app
    try:
        httpd = Server((host, port), Handler)
    except OSError as exc:
        print(f"mono: cannot bind {host}:{port}: {exc}", file=sys.stderr)
        sys.exit(1)
    pid_file = STATE_DIR / "server.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    def shutdown(*_args):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    app.start()
    print(f"mono listening on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        try:
            pid_file.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
