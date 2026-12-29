"""Harness session catalogue and delivery.

A Mono is bound to a session ref ``<harness>:<session-id>`` instead of a
Tern pane id: pane ids are volatile (they change when Tern restarts or a
tab moves), while the session id names the agent's conversation wherever
it lives. Delivery is by harness:

* ``omp:<uuid>`` — an omp session. When a Tern pane is running it, the ask
  goes into that pane like a typed prompt; otherwise the session is resumed
  headless for one turn (``omp -p --session <file>``), so a bind never goes
  stale when its pane is gone.
* ``opencode:<session-id>`` — an opencode session from its own store, sent
  with ``opencode run --session <id> --format json``.
* ``claude:<uuid>`` — a Claude Code transcript under ~/.claude/projects,
  continued with ``claude -p --resume <id>``.
* ``codex:<uuid>`` — a Codex CLI rollout under $CODEX_HOME/sessions,
  continued with ``codex exec resume <id>``.
* ``agy:<conversation-id>`` — an Antigravity CLI conversation, continued
  with ``agy -p --conversation <id>``.
 * ``grok:<uuid>`` — a Grok Build session under $GROK_HOME/sessions,
  continued with ``grok -p --resume <id>``.
* ``gemini:<uuid>`` — a Gemini CLI chat under ~/.gemini/tmp/<proj>/chats,
  continued with ``gemini -p --resume <id>``.
* ``qwen:<id>`` — a Qwen Code session under ~/.qwen/projects|tmp, continued
  with ``qwen --resume <id> -p``.
* ``cursor:<chat-id>`` — a Cursor Agent transcript under ~/.cursor/projects,
  continued with ``cursor-agent -p --resume <id>``.
* ``droid:<uuid>`` — a Factory Droid transcript under ~/.factory/sessions,
  continued with ``droid exec --session-id <id>``.
* ``goose:<session-id>`` — a Goose session in sessions.db, continued with
  ``goose run --resume --session-id <id>``.
* ``crush:<uuid>`` — a Crush session in the project's crush.db, continued
  with ``crush run --session <id>``.
* ``copilot:<uuid>`` — a GitHub Copilot CLI session-state log, continued
  with ``copilot -p --resume=<id>``.
* ``cline:<id>`` — a Cline CLI session, continued with ``cline --id <id>``.
* ``openhands:<id>`` — an OpenHands conversation, continued with
  ``openhands --headless --resume <id> -t``.

Legacy bindings (a bare Tern pane id, or a title substring for the
config binding) still resolve.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import tern

HOME = Path.home()
OMP_ROOT = HOME / ".omp" / "agent" / "sessions"
OPENCODE_DB = HOME / ".local" / "share" / "opencode" / "opencode.db"

OMP_SESSION_LIMIT = 60
SESSION_NAMES_PATH = HOME / ".local" / "state" / "mono" / "session-names.json"
# refs of sessions Mono opened itself; they must not vote in "which
# harness did the user last work in" (otherwise Mono's own auto-chats
# pin the new-session harness to wherever Mono last chatted)
AUTO_SESSIONS_PATH = HOME / ".local" / "state" / "mono" / "auto-sessions.json"
OPENCODE_SESSION_LIMIT = 25
CLAUDE_SESSION_LIMIT = 40
CODEX_SESSION_LIMIT = 40
AGY_SESSION_LIMIT = 40
GROK_SESSION_LIMIT = 40
GEMINI_SESSION_LIMIT = 40
QWEN_SESSION_LIMIT = 40
CURSOR_SESSION_LIMIT = 40
DROID_SESSION_LIMIT = 40
GOOSE_SESSION_LIMIT = 40
CRUSH_SESSION_LIMIT = 40
COPILOT_SESSION_LIMIT = 40
CLINE_SESSION_LIMIT = 40
OPENHANDS_SESSION_LIMIT = 40


_TERNS_OMP = HOME / ".local" / "share" / "tern" / "omp" / "bin" / "omp"


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _app_support() -> Path:
    """Per-user config/data root: XDG config, Application Support, %APPDATA%."""
    env = os.environ.get("XDG_CONFIG_HOME")
    if env:
        return Path(env).expanduser()
    if _is_windows():
        return Path(os.environ.get("APPDATA") or (HOME / "AppData" / "Roaming")).expanduser()
    if sys.platform == "darwin":
        return HOME / "Library" / "Application Support"
    return HOME / ".config"


def _local_data() -> Path:
    """Per-user machine data root: XDG data, Application Support, %LOCALAPPDATA%."""
    env = os.environ.get("XDG_DATA_HOME")
    if env:
        return Path(env).expanduser()
    if _is_windows():
        return Path(os.environ.get("LOCALAPPDATA") or (HOME / "AppData" / "Local")).expanduser()
    if sys.platform == "darwin":
        return HOME / "Library" / "Application Support"
    return HOME / ".local" / "share"


def _bin_dirs() -> list[Path]:
    """Typical install locations CLIs land in outside the inherited PATH."""
    dirs = [HOME / ".local" / "bin", HOME / "bin"]
    if _is_windows():
        appdata = os.environ.get("APPDATA")
        local = os.environ.get("LOCALAPPDATA")
        if appdata:
            dirs.append(Path(appdata) / "npm")
        if local:
            dirs += [Path(local) / "Programs",
                     Path(local) / "Microsoft" / "WindowsApps",
                     Path(local) / "Microsoft" / "WinGet" / "Links"]
        dirs += [HOME / "AppData" / "Roaming" / "npm", HOME / "scoop" / "shims"]
    elif sys.platform == "darwin":
        dirs += [Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    else:
        dirs.append(Path("/usr/local/bin"))
    gobin = os.environ.get("GOBIN")
    if gobin:
        dirs.append(Path(gobin))
    dirs.append(HOME / "go" / "bin")
    return dirs


def _find_bin(name: str, *aliases: str, extra: tuple[Path, ...] = ()) -> str:
    """Locate a CLI on PATH or in its usual install directories."""
    names = [name] + [a for a in aliases if a]
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    exts = [""]
    if _is_windows():
        raw = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        for ext in raw.split(";"):
            ext = ext.strip().lower()
            if ext and ext not in exts:
                exts.append(ext)
        for ext in (".exe", ".cmd", ".bat"):
            if ext not in exts:
                exts.append(ext)
    for d in list(extra) + _bin_dirs():
        try:
            if not d.is_dir():
                continue
        except OSError:
            continue
        for n in names:
            for ext in exts:
                p = d / (n + ext)
                try:
                    if p.is_file():
                        return str(p)
                except OSError:
                    continue
    return ""


def _omp_bin() -> str:
    found = _find_bin("omp")
    if found:
        return found
    if _TERNS_OMP.exists():
        return str(_TERNS_OMP)
    return "omp"


def _opencode_bin() -> str:
    # The official installer drops opencode(.exe) in ~/.opencode/bin; an
    # older npm-global opencode-ai shim on PATH speaks a different session
    # store, so prefer the official binary when both exist.
    for n in ("opencode.exe", "opencode"):
        p = HOME / ".opencode" / "bin" / n
        try:
            if p.is_file():
                return str(p)
        except OSError:
            pass
    return _find_bin("opencode", extra=(HOME / ".opencode" / "bin",)) or "opencode"


def _claude_bin() -> str:
    return _find_bin("claude") or "claude"


def _codex_bin() -> str:
    return _find_bin("codex") or "codex"


def _agy_bin() -> str:
    return _find_bin("agy") or "agy"


def _grok_bin() -> str:
    return _find_bin("grok", extra=(HOME / ".grok" / "bin",)) or "grok"


def _gemini_bin() -> str:
    return _find_bin("gemini") or "gemini"


def _qwen_bin() -> str:
    return _find_bin("qwen") or "qwen"


def _cursor_bin() -> str:
    return _find_bin("cursor-agent", "agent") or "cursor-agent"


def _droid_bin() -> str:
    return _find_bin("droid") or "droid"


def _goose_bin() -> str:
    return _find_bin("goose") or "goose"


def _crush_bin() -> str:
    return _find_bin("crush") or "crush"


def _copilot_bin() -> str:
    return _find_bin("copilot") or "copilot"


def _cline_bin() -> str:
    return _find_bin("cline") or "cline"


def _openhands_bin() -> str:
    return _find_bin("openhands") or "openhands"


# ---- identity helpers --------------------------------------------------------


def session_id_from_file(path) -> str:
    """The omp session uuid: header id, else the ``<ts>_<uuid>.jsonl`` name."""
    p = Path(str(path or ""))
    stem = p.stem
    if "_" in stem:
        tail = stem.rsplit("_", 1)[-1]
        if len(tail) >= 8:
            return tail
    return stem


def parse_ref(ref) -> tuple[str, str]:
    s = str(ref or "").strip()
    if not s:
        return "", ""
    if ":" in s:
        harness, _, sid = s.partition(":")
        return harness.strip().lower(), sid.strip()
    return "", s


def _clean_title(title: str) -> str:
    # titles can be a raw first user prompt with newlines/tabs (an omp
    # session without a title event); the picker draws one line per row,
    # so collapse whitespace first
    t = " ".join(str(title or "").split())
    return re.sub(r"^[^A-Za-z0-9]+", "", t).strip() or t


def _label(clean_title: str) -> str:
    if ":" in clean_title:
        return clean_title.split(":", 1)[0].strip()[:24] or "Session"
    return clean_title[:24] or "Session"


def _project(cwd: str) -> str:
    try:
        name = Path(cwd).name
    except Exception:
        name = ""
    return "" if name in ("", "home", "root") else name


# ---- omp sessions on disk ----------------------------------------------------


def _omp_meta(path: Path) -> dict:
    """Session id, cwd and title from the head of an omp session file."""
    sid = ""
    cwd = ""
    title = ""
    first_user = ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 80:
                    break
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                t = row.get("type")
                if t == "session" and not sid:
                    sid = str(row.get("id") or "")
                    cwd = str(row.get("cwd") or "")
                elif t in ("title", "title_change") and not title:
                    v = row.get("title") or row.get("v")
                    if isinstance(v, str):
                        title = v.strip()
                elif t == "message" and not first_user:
                    msg = row.get("message") or {}
                    if msg.get("role") == "user":
                        content = msg.get("content")
                        if isinstance(content, str):
                            first_user = content.strip()
                        elif isinstance(content, list):
                            first_user = " ".join(
                                str(c.get("text") or "")
                                for c in content if isinstance(c, dict)
                            ).strip()
                if sid and (title or first_user):
                    break
    except OSError:
        pass
    if not sid:
        sid = session_id_from_file(path)
    return {"id": sid, "cwd": cwd, "title": (title or first_user).strip()}


def find_omp_file(sid: str) -> Path | None:
    """Locate a session file by uuid across every project directory."""
    if not sid:
        return None
    try:
        hits = sorted(OMP_ROOT.glob(f"*/*{sid}.jsonl"),
                      key=lambda p: -p.stat().st_mtime)
    except OSError:
        hits = []
    for p in hits:
        if p.stem.endswith(sid):
            return p
    return None


def list_omp_sessions(limit: int = OMP_SESSION_LIMIT) -> list[dict]:
    try:
        files = list(OMP_ROOT.glob("*/*.jsonl"))
    except OSError:
        return []
    files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    out: list[dict] = []
    for f in files[:limit]:
        meta = _omp_meta(f)
        if not meta["id"]:
            continue
        clean = _clean_title(meta["title"]) or meta["id"][:8]
        try:
            updated = f.stat().st_mtime
        except OSError:
            updated = 0
        state = "working" if tern.session_is_running(str(f)) else "idle"
        out.append({
            "ref": f"omp:{meta['id']}",
            "harness": "omp",
            "id": meta["id"],
            "title": clean,
            "label": _label(clean),
            "project": _project(meta["cwd"]),
            "cwd": meta["cwd"],
            "state": state,
            "live": False,
            "pane": None,
            "updated": updated,
            "omp_session_file": str(f),
        })
    return out


# ---- opencode sessions -------------------------------------------------------


def _opencode_dbs() -> list[Path]:
    cands: list[Path] = [OPENCODE_DB]
    env = os.environ.get("OPENCODE_DATA_DIR")
    if env:
        cands.append(Path(env).expanduser() / "opencode.db")
    cands += [
        _local_data() / "opencode" / "opencode.db",
        _app_support() / "opencode" / "opencode.db",
        HOME / ".local" / "share" / "opencode" / "opencode.db",
        HOME / "Library" / "Application Support" / "opencode" / "opencode.db",
        HOME / ".opencode" / "opencode.db",
    ]
    out: list[Path] = []
    for c in cands:
        if c not in out:
            out.append(c)
    return out


def _opencode_query(sql: str, args: tuple = ()) -> list[tuple]:
    for db in _opencode_dbs():
        if not db.exists():
            continue
        try:
            conn = sqlite3.connect(_sqlite_uri(db), uri=True, timeout=1.5)
            try:
                rows = conn.execute(sql, args).fetchall()
                if rows:
                    return rows
            finally:
                conn.close()
        except Exception:
            continue
    return []


def list_opencode_sessions(limit: int = OPENCODE_SESSION_LIMIT) -> list[dict]:
    rows = _opencode_query(
        "select id, title, directory, time_updated from session_v2 "
        "where parent_id is null and time_archived is null "
        "order by time_updated desc limit ?",
        (int(limit),),
    )
    out: list[dict] = []
    for sid, title, directory, updated in rows:
        clean = _clean_title(title or "") or str(sid)
        out.append({
            "ref": f"opencode:{sid}",
            "harness": "opencode",
            "id": str(sid),
            "title": clean,
            "label": _label(clean),
            "project": _project(directory or ""),
            "cwd": directory or "",
            "state": "idle",
            "live": False,
            "pane": None,
            "updated": (updated or 0) / 1000.0,
            "omp_session_file": None,
        })
    return out


def opencode_info(sid: str) -> dict | None:
    rows = _opencode_query(
        "select id, title, directory, time_updated from session_v2 where id = ?",
        (str(sid),),
    )
    if not rows:
        return None
    sid, title, directory, updated = rows[0]
    clean = _clean_title(title or "") or str(sid)
    return {
        "id": str(sid),
        "title": clean,
        "label": _label(clean),
        "cwd": directory or "",
        "project": _project(directory or ""),
        "updated": (updated or 0) / 1000.0,
    }


# ---- shared harness helpers --------------------------------------------------


def _file_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _squash(text, limit: int = 140) -> str:
    return " ".join(str(text or "").split())[:limit].rstrip()


def _iso_epoch(value) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        if v <= 0:
            return 0.0
        return v / 1000.0 if v > 1e11 else v
    s = str(value or "").strip()
    if not s:
        return 0.0
    if s.isdigit():
        return _iso_epoch(int(s))
    try:
        s = s.replace("Z", "+00:00")
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)
        parsed = datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return parsed.timestamp()
    except Exception:
        return 0.0


def _text_from(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(p for p in (_text_from(v) for v in value) if p)
    if isinstance(value, dict):
        for key in ("text", "content", "message", "prompt"):
            t = _text_from(value.get(key))
            if t.strip():
                return t
    return ""


def _have_bin(path: str) -> bool:
    return bool(path) and bool(shutil.which(path) or Path(path).is_file())


def _lines_from(path: Path, max_lines: int | None = None):
    """Lines of a plain or Zstandard-compressed JSONL file."""
    if path.name.endswith(".zst"):
        zstd = _find_bin("zstd")
        if not zstd:
            return
        proc = None
        try:
            proc = subprocess.Popen([zstd, "-dc", str(path)],
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True,
                                    encoding="utf-8", errors="replace")
            for i, line in enumerate(proc.stdout or ()):
                if max_lines is not None and i >= max_lines:
                    break
                yield line
        except OSError:
            return
        finally:
            if proc is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        return
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if max_lines is not None and i >= max_lines:
                    break
                yield line
    except OSError:
        return


def _last_json(text: str):
    """The JSON object a CLI printed, whole or on a line of its own."""
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            return json.loads(line)
        except Exception:
            continue
    return None


def _safe_json(text: str):
    try:
        return json.loads(text)
    except Exception:
        return None


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def _json_events(text: str) -> list[dict]:
    """Every JSON object a CLI printed, one per line or in one array."""
    raw = (text or "").strip()
    if not raw:
        return []
    whole = _safe_json(raw)
    if isinstance(whole, list):
        return [x for x in whole if isinstance(x, dict)]
    if isinstance(whole, dict):
        return [whole]
    out: list[dict] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        obj = _safe_json(line)
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _blocks_text(value) -> str:
    """Text of a string, a list of content blocks, or a dict payload."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                kind = str(item.get("type") or "")
                if kind in ("thinking", "reasoning", "tool_use", "tool_result", "image"):
                    continue
                text = item.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
                elif "content" in item:
                    nested = _blocks_text(item.get("content"))
                    if nested:
                        parts.append(nested)
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        if "content" in value:
            return _blocks_text(value.get("content"))
    return ""


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text or "")


def _cwd_from_encoded(name: str) -> str:
    """Best-effort cwd from a Claude-style encoded project folder name."""
    if not name:
        return ""
    drive = re.match(r"^([A-Za-z])--(.+)$", name)
    if drive:
        guess = f"{drive.group(1)}:/" + drive.group(2).replace("-", "/")
        if Path(guess).is_dir():
            return str(Path(guess))
    if not name.startswith("-"):
        return ""
    guess = "/" + name[1:].replace("-", "/")
    return guess if Path(guess).is_dir() else ""


def _sqlite_uri(db_path: Path, params: str = "mode=ro") -> str:
    """file: URI for a SQLite database that also works with Windows drives."""
    p = Path(db_path).expanduser()
    try:
        base = p.resolve().as_uri()
    except Exception:
        base = "file:" + str(p).replace("\\", "/")
    return f"{base}?{params}"


def _sqlite_rows(db_path: Path, sql: str, args: tuple = ()) -> list[tuple]:
    if not Path(db_path).is_file():
        return []
    try:
        conn = sqlite3.connect(_sqlite_uri(Path(db_path)), uri=True, timeout=1.5)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()
    except Exception:
        return []


def _sqlite_cols(db_path: Path, table: str) -> set[str]:
    rows = _sqlite_rows(db_path, f"PRAGMA table_info({table})")
    return {str(r[1]) for r in rows if len(r) > 1}


def _first_user_text(rows) -> str:
    for msg in rows:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or msg.get("type") or "").lower()
        if role not in ("user", "human"):
            continue
        text = _blocks_text(msg.get("content") if "content" in msg else msg.get("parts"))
        if text.strip():
            return _squash(text)
    return ""


def _harness_entry(harness: str, sid: str, title: str, cwd: str,
                   updated: float, **extra) -> dict:
    """One catalogue row for a session that is not a live Tern pane."""
    clean = _clean_title(_squash(title)) or str(sid)[:8]
    row = {
        "ref": f"{harness}:{sid}",
        "harness": harness,
        "id": sid,
        "session_id": sid,
        "title": clean,
        "label": _label(clean),
        "project": _project(cwd or ""),
        "cwd": cwd or "",
        "state": "idle",
        "live": False,
        "pane": None,
        "updated": float(updated or 0),
        "omp_session_file": None,
        "program": harness,
        "kind": "agent",
        "model": None,
        "window": "",
    }
    row.update(extra)
    return row


# ---- Claude Code sessions ----------------------------------------------------


def _claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (HOME / ".claude")).expanduser()


def _claude_user_text(row: dict) -> str:
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    return _text_from(message.get("content"))


def _claude_parse(path: Path) -> dict | None:
    """Session id, cwd and title from a Claude Code transcript."""
    sid = path.stem
    cwd = ""
    first_user = ""
    summary = ""
    custom_title = ""
    ai_title = ""
    saw_row = False
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= 120:
                    break
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                saw_row = True
                kind = row.get("type")
                if kind == "custom-title":
                    text = row.get("customTitle") or row.get("custom_title")
                    if isinstance(text, str) and text.strip():
                        custom_title = text.strip()
                    continue
                if kind == "ai-title":
                    text = row.get("aiTitle") or row.get("ai_title")
                    if isinstance(text, str) and text.strip():
                        ai_title = text.strip()
                    continue
                if kind == "summary":
                    text = row.get("summary")
                    if isinstance(text, str) and text.strip():
                        summary = text.strip()
                    continue
                if not cwd and isinstance(row.get("cwd"), str):
                    cwd = row["cwd"]
                if isinstance(row.get("sessionId"), str) and row["sessionId"]:
                    sid = row["sessionId"]
                if (not first_user and kind == "user" and not row.get("isMeta")
                        and not row.get("isSidechain") and not row.get("isCompactSummary")):
                    text = _claude_user_text(row)
                    if text.strip() and not text.lstrip().startswith(
                            ("<local-command-", "<task-notification>", "[Request interrupted")):
                        first_user = text
                if cwd and first_user and summary:
                    break
    except OSError:
        return None
    if not saw_row:
        return None
    if not (summary and ai_title and custom_title):
        # Claude writes its summary, AI title and renames when a session
        # compacts, closes or is renamed, so the latest can sit at the end.
        try:
            size = path.stat().st_size
            with open(path, "rb") as fh:
                fh.seek(max(0, size - 65536))
                tail = fh.read().decode("utf-8", "replace").splitlines()
            for line in reversed(tail):
                if ('"summary"' not in line and '"customTitle"' not in line
                        and '"aiTitle"' not in line):
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                kind = row.get("type")
                if kind == "summary" and not summary:
                    text = row.get("summary")
                    if isinstance(text, str) and text.strip():
                        summary = text.strip()
                elif kind == "ai-title" and not ai_title:
                    text = row.get("aiTitle") or row.get("ai_title")
                    if isinstance(text, str) and text.strip():
                        ai_title = text.strip()
                elif kind == "custom-title" and not custom_title:
                    text = row.get("customTitle") or row.get("custom_title")
                    if isinstance(text, str) and text.strip():
                        custom_title = text.strip()
                if summary and ai_title and custom_title:
                    break
        except OSError:
            pass
    if not sid:
        return None
    title = custom_title or ai_title or summary or _squash(first_user)
    return {"id": sid, "cwd": cwd, "title": title}


def find_claude_file(sid: str) -> Path | None:
    if not sid:
        return None
    projects = _claude_dir() / "projects"
    if not projects.is_dir():
        return None
    try:
        hits = sorted(projects.glob(f"*/{sid}.jsonl"), key=_file_mtime, reverse=True)
    except (OSError, ValueError):
        hits = []
    for hit in hits:
        if hit.is_file():
            return hit
    return None


def list_claude_sessions(limit: int = CLAUDE_SESSION_LIMIT) -> list[dict]:
    projects = _claude_dir() / "projects"
    if not projects.is_dir():
        return []
    try:
        files = [p for p in projects.glob("*/*.jsonl") if p.is_file()]
    except OSError:
        return []
    files.sort(key=_file_mtime, reverse=True)
    out: list[dict] = []
    seen: set[str] = set()
    for f in files[:limit * 2]:
        meta = _claude_parse(f)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("claude", meta["id"], meta["title"], meta["cwd"],
                                  _file_mtime(f), session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def _claude_resolve(sid: str) -> dict | None:
    path = find_claude_file(sid)
    if path is None:
        return None
    meta = _claude_parse(path)
    if not meta:
        return None
    return _harness_entry("claude", sid, meta["title"], meta["cwd"],
                          _file_mtime(path), session_file=str(path))


# ---- Codex CLI sessions ------------------------------------------------------

_CODEX_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or (HOME / ".codex")).expanduser()


def _codex_id_from_name(name: str) -> str:
    hits = _CODEX_UUID.findall(name.lower())
    return hits[-1] if hits else ""


def _codex_text(payload: dict) -> str:
    for key in ("message", "text", "content", "prompt"):
        if key in payload:
            t = _text_from(payload.get(key))
            if t.strip():
                return t
    item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
    for key in ("text", "message", "content"):
        if key in item:
            t = _text_from(item.get(key))
            if t.strip():
                return t
    return ""


def _codex_names() -> dict[str, str]:
    """Session id -> thread name from Codex's session_index.jsonl."""
    path = _codex_home() / "session_index.jsonl"
    names: dict[str, str] = {}
    if not path.is_file():
        return names
    try:
        for line in _lines_from(path):
            if '"thread_name"' not in line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            sid = str(row.get("id") or "").strip()
            name = row.get("thread_name")
            if sid and isinstance(name, str) and name.strip():
                names[sid] = name.strip()
    except OSError:
        pass
    return names


def _codex_parse(path: Path, names: dict[str, str] | None = None) -> dict | None:
    """Session id, cwd and title from a Codex CLI rollout."""
    meta: dict = {}
    first_user = ""
    title = ""
    saw_meta = False
    for line in _lines_from(path, 200):
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "session_meta" and not saw_meta:
            payload = row.get("payload")
            if isinstance(payload, dict):
                meta = payload
            saw_meta = True
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        kind = payload.get("type")
        if kind in ("thread_name", "thread_name_updated", "thread_title"):
            name = payload.get("thread_name") or payload.get("title") or payload.get("name")
            if isinstance(name, str) and name.strip():
                title = name.strip()
        if row.get("type") == "event_msg":
            if kind == "user_message" and payload.get("kind") in (None, "plain") and not first_user:
                first_user = _codex_text(payload)
            elif kind == "item_completed" and not first_user:
                item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
                if item.get("type") == "UserMessage":
                    first_user = _codex_text(item)
        if saw_meta and (first_user or title) and meta.get("id"):
            break
    sid = str(meta.get("id") or "").strip() or _codex_id_from_name(path.name)
    if not sid:
        return None
    source = meta.get("source")
    if isinstance(source, dict) and ("subagent" in source or "internal" in source):
        return None
    if isinstance(source, str) and source.lower() in ("subagent", "internal"):
        return None
    cwd = str(meta.get("cwd") or "")
    indexed = (names or {}).get(sid) or ""
    return {"id": sid, "cwd": cwd, "title": indexed or title or _squash(first_user)}


def _codex_rollout_files() -> list[Path]:
    home = _codex_home()
    files: list[Path] = []
    for base in (home / "sessions", home / "archived_sessions"):
        if not base.is_dir():
            continue
        try:
            files.extend(p for p in base.rglob("*.jsonl") if p.is_file())
            files.extend(p for p in base.rglob("*.jsonl.zst") if p.is_file())
        except OSError:
            continue
    plain = {str(p) for p in files if not p.name.endswith(".zst")}
    files = [p for p in files if not (p.name.endswith(".zst") and str(p)[:-4] in plain)]
    files.sort(key=_file_mtime, reverse=True)
    return files


def list_codex_sessions(limit: int = CODEX_SESSION_LIMIT) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    names = _codex_names()
    for f in _codex_rollout_files()[:limit * 3]:
        meta = _codex_parse(f, names)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("codex", meta["id"], meta["title"], meta["cwd"],
                                  _file_mtime(f), session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def find_codex_file(sid: str) -> Path | None:
    if not sid:
        return None
    files = _codex_rollout_files()
    low = sid.lower()
    for f in files:
        if low in f.name.lower():
            meta = _codex_parse(f)
            if meta and meta["id"] == sid:
                return f
    for f in files[:200]:
        meta = _codex_parse(f)
        if meta and meta["id"] == sid:
            return f
    return None


def _codex_resolve(sid: str) -> dict | None:
    path = find_codex_file(sid)
    if path is None:
        return None
    meta = _codex_parse(path, _codex_names())
    if not meta:
        return None
    return _harness_entry("codex", sid, meta["title"], meta["cwd"],
                          _file_mtime(path), session_file=str(path))


# ---- Grok Build sessions -----------------------------------------------------


def _grok_home() -> Path:
    return Path(os.environ.get("GROK_HOME") or (HOME / ".grok")).expanduser()


def _grok_first_prompt(session_dir: Path) -> str:
    for name in ("updates.jsonl", "chat_history.jsonl"):
        path = session_dir / name
        if not path.is_file():
            continue
        for line in _lines_from(path, 80):
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("method") == "session/update":
                params = row.get("params") if isinstance(row.get("params"), dict) else {}
                update = params.get("update") if isinstance(params.get("update"), dict) else {}
                if update.get("sessionUpdate") == "user_message_chunk":
                    text = _text_from(update.get("content"))
                    if text.strip():
                        return text
            if name == "chat_history.jsonl" and row.get("type") == "user":
                text = _text_from(row.get("content"))
                if text.strip():
                    return text
    return ""


def _grok_parse(session_dir: Path) -> dict | None:
    summary_path = session_dir / "summary.json"
    summary: dict = {}
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            summary = data
    except Exception:
        summary = {}
    kind = str(summary.get("session_kind") or "")
    if kind.startswith("subagent"):
        return None
    info = summary.get("info") if isinstance(summary.get("info"), dict) else {}
    sid = str(info.get("id") or session_dir.name)
    cwd = str(info.get("cwd") or "")
    group = session_dir.parent
    if not cwd:
        try:
            marker = group / ".cwd"
            if marker.is_file():
                cwd = marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            cwd = ""
    if not cwd:
        cwd = unquote(group.name)
    title = ""
    for key in ("title", "custom_title", "session_title", "generated_title", "session_summary"):
        val = summary.get(key)
        if isinstance(val, str) and val.strip():
            title = val.strip()
            break
    if not title:
        title = _squash(_grok_first_prompt(session_dir))
    updated = _iso_epoch(summary.get("last_active_at") or summary.get("updated_at"))
    if not updated:
        updated = _file_mtime(summary_path)
    count = summary.get("num_messages")
    if isinstance(count, int) and count <= 0 and not title:
        return None
    return {"id": sid, "cwd": cwd, "title": title, "updated": updated}


def list_grok_sessions(limit: int = GROK_SESSION_LIMIT) -> list[dict]:
    root = _grok_home() / "sessions"
    if not root.is_dir():
        return []
    try:
        dirs = [p for p in root.glob("*/*") if p.is_dir()]
    except OSError:
        return []
    dirs.sort(key=lambda p: _file_mtime(p / "summary.json"), reverse=True)
    out: list[dict] = []
    seen: set[str] = set()
    for d in dirs[:limit * 2]:
        meta = _grok_parse(d)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("grok", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(d / "summary.json")))
        if len(out) >= limit:
            break
    return out


def find_grok_dir(sid: str) -> Path | None:
    if not sid:
        return None
    root = _grok_home() / "sessions"
    if not root.is_dir():
        return None
    try:
        hits = [p for p in root.glob(f"*/{sid}") if p.is_dir()]
    except (OSError, ValueError):
        return None
    return hits[0] if hits else None


def _grok_resolve(sid: str) -> dict | None:
    session_dir = find_grok_dir(sid)
    if session_dir is None:
        return None
    meta = _grok_parse(session_dir)
    if not meta:
        return None
    return _harness_entry("grok", sid, meta["title"], meta["cwd"], meta["updated"],
                          session_file=str(session_dir / "summary.json"))


# ---- Antigravity CLI (agy) sessions ------------------------------------------


def _agy_home() -> Path:
    return Path(os.environ.get("AGY_DIR") or (HOME / ".gemini" / "antigravity-cli")).expanduser()


def _agy_workspace(value) -> str:
    items = value
    if isinstance(value, str):
        try:
            items = json.loads(value)
        except Exception:
            items = [value]
    if not isinstance(items, list):
        return ""
    for item in items:
        if not isinstance(item, str):
            continue
        try:
            parts = urlsplit(item)
            if parts.scheme == "file" and parts.path:
                return unquote(parts.path)
        except Exception:
            pass
        if item.startswith("/"):
            return item
    return ""


def _agy_summaries(root: Path) -> list[dict]:
    db = root / "conversation_summaries.db"
    if not db.is_file():
        return []
    conn = None
    for suffix in ("mode=ro", "mode=ro&immutable=1"):
        try:
            conn = sqlite3.connect(_sqlite_uri(db, suffix), uri=True, timeout=1.5)
            break
        except Exception:
            conn = None
    if conn is None:
        return []
    try:
        cur = conn.execute("SELECT * FROM conversation_summaries")
        cols = [d[0] for d in (cur.description or [])]
        return [dict(zip(cols, raw)) for raw in cur.fetchall()]
    except Exception:
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _agy_prompt_and_cwd(root: Path, cid: str) -> tuple[str, str]:
    path = root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    prompt = ""
    cwd = ""
    for line in _lines_from(path, 150):
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict):
            continue
        if not cwd:
            for key in ("cwd", "workspace", "workspace_dir", "workspace_path", "root_dir"):
                val = row.get(key)
                if isinstance(val, str) and val.startswith("/"):
                    cwd = val
                    break
        if not prompt and row.get("type") == "USER_INPUT":
            text = str(row.get("content") or "")
            match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", text, re.S)
            text = match.group(1) if match else text
            if text.strip():
                prompt = text
        if prompt and cwd:
            break
    return prompt, cwd


def list_agy_sessions(limit: int = AGY_SESSION_LIMIT) -> list[dict]:
    root = _agy_home()
    if not root.is_dir():
        return []
    by_id: dict[str, dict] = {}
    for row in _agy_summaries(root):
        cid = str(row.get("conversation_id") or row.get("id") or "").strip()
        if not cid:
            continue
        if row.get("parent_conversation_id"):
            continue  # a subagent's conversation belongs to its parent
        by_id[cid] = {
            "id": cid,
            "title": str(row.get("title") or row.get("preview") or ""),
            "cwd": _agy_workspace(row.get("workspace_uris") or row.get("workspace_uri") or ""),
            "updated": _iso_epoch(row.get("last_modified_time")),
        }
    brain = root / "brain"
    if brain.is_dir():
        try:
            for d in brain.iterdir():
                if not d.is_dir() or d.name in by_id:
                    continue
                transcript = d / ".system_generated" / "logs" / "transcript.jsonl"
                by_id[d.name] = {"id": d.name, "title": "", "cwd": "",
                                 "updated": _file_mtime(transcript)}
        except OSError:
            pass
    entries = sorted(by_id.values(), key=lambda e: -(float(e.get("updated") or 0)))
    out: list[dict] = []
    for meta in entries[:limit * 2]:
        title = str(meta.get("title") or "")
        cwd = str(meta.get("cwd") or "")
        if not title or not cwd:
            prompt, step_cwd = _agy_prompt_and_cwd(root, meta["id"])
            title = title or prompt
            cwd = cwd or step_cwd
        out.append(_harness_entry("agy", meta["id"], title, cwd, meta.get("updated") or 0))
        if len(out) >= limit:
            break
    return out


def _agy_resolve(sid: str) -> dict | None:
    root = _agy_home()
    if not sid or not root.is_dir():
        return None
    title = ""
    cwd = ""
    updated = 0.0
    found = False
    for row in _agy_summaries(root):
        cid = str(row.get("conversation_id") or row.get("id") or "").strip()
        if cid != sid:
            continue
        found = True
        title = str(row.get("title") or row.get("preview") or "")
        cwd = _agy_workspace(row.get("workspace_uris") or row.get("workspace_uri") or "")
        updated = _iso_epoch(row.get("last_modified_time"))
        break
    transcript = root / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    if not found and not transcript.exists():
        return None
    if not title or not cwd:
        prompt, step_cwd = _agy_prompt_and_cwd(root, sid)
        title = title or prompt
        cwd = cwd or step_cwd
    if not updated:
        updated = _file_mtime(transcript)
    return _harness_entry("agy", sid, title, cwd, updated,
                          session_file=str(transcript) if transcript.exists() else None)


# ---- Gemini CLI --------------------------------------------------------------


def _gemini_home() -> Path:
    env = os.environ.get("GEMINI_CLI_HOME")
    if env:
        return Path(env).expanduser() / ".gemini"
    return HOME / ".gemini"


def _gemini_cwds(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    data = _read_json(root / "projects.json")
    entries = data.get("projects") if isinstance(data, dict) else data
    if isinstance(entries, dict):
        for path, ident in entries.items():
            if isinstance(ident, str) and ident:
                out.setdefault(ident, str(path))
    elif isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            ident = item.get("id") or item.get("hash") or item.get("projectId")
            path = item.get("path") or item.get("root") or item.get("cwd")
            if ident and path:
                out.setdefault(str(ident), str(path))
    try:
        for d in (root / "tmp").iterdir():
            if not d.is_dir() or d.name in out:
                continue
            marker = d / ".project_root"
            if marker.is_file():
                text = marker.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    out[d.name] = text
    except OSError:
        pass
    return out


def _gemini_parse(path: Path, cwds: dict[str, str] | None = None) -> dict | None:
    sid = ""
    title = ""
    updated = 0.0
    msgs: list = []
    if path.suffix == ".json":
        data = _read_json(path)
        if not isinstance(data, dict):
            return None
        sid = str(data.get("sessionId") or "")
        updated = _iso_epoch(data.get("lastUpdated")) or _iso_epoch(data.get("startTime"))
        if isinstance(data.get("messages"), list):
            msgs = data["messages"]
    else:
        for line in _lines_from(path, 400):
            row = _safe_json(line)
            if not isinstance(row, dict):
                continue
            if not sid and row.get("sessionId"):
                sid = str(row["sessionId"])
            if isinstance(row.get("$set"), dict):
                updated = max(updated, _iso_epoch(row["$set"].get("lastUpdated")))
            ts = _iso_epoch(row.get("lastUpdated") or row.get("timestamp"))
            if ts:
                updated = max(updated, ts)
            if row.get("type") in ("user", "gemini", "model"):
                msgs.append(row)
    if not sid:
        return None
    for msg in msgs:
        if not isinstance(msg, dict):
            continue
        ts = _iso_epoch(msg.get("timestamp"))
        if ts:
            updated = max(updated, ts)
        if not title and str(msg.get("type") or "") == "user":
            text = _blocks_text(msg.get("content")) or _blocks_text(msg.get("parts"))
            if text.strip():
                title = _squash(text)
    if not updated:
        updated = _file_mtime(path)
    cwd = ""
    if cwds:
        # tmp/<project-id>/chats/<file>
        try:
            proj = path.parents[1].name
        except IndexError:
            proj = ""
        cwd = cwds.get(proj, "")
    return {"id": sid, "title": title or sid[:8], "cwd": cwd, "updated": updated}


def _gemini_files(root: Path) -> list[Path]:
    tmp = root / "tmp"
    if not tmp.is_dir():
        return []
    files: list[Path] = []
    try:
        for p in tmp.glob("*/chats/*"):
            if p.is_file() and p.suffix in (".json", ".jsonl"):
                files.append(p)
    except OSError:
        return []
    files.sort(key=_file_mtime, reverse=True)
    return files


def list_gemini_sessions(limit: int = GEMINI_SESSION_LIMIT) -> list[dict]:
    root = _gemini_home()
    files = _gemini_files(root)
    if not files:
        return []
    cwds = _gemini_cwds(root)
    out: list[dict] = []
    seen: set[str] = set()
    for f in files[:limit * 3]:
        meta = _gemini_parse(f, cwds)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("gemini", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def find_gemini_file(sid: str) -> Path | None:
    if not sid:
        return None
    root = _gemini_home()
    short = sid[:8]
    for f in _gemini_files(root):
        if short not in f.name:
            continue
        meta = _gemini_parse(f)
        if meta and meta["id"] == sid:
            return f
    return None


def _gemini_resolve(sid: str) -> dict | None:
    path = find_gemini_file(sid)
    if path is None:
        return None
    meta = _gemini_parse(path, _gemini_cwds(_gemini_home()))
    if not meta:
        return None
    return _harness_entry("gemini", sid, meta["title"], meta["cwd"],
                          meta["updated"], session_file=str(path))


# ---- Qwen Code ---------------------------------------------------------------


def _qwen_home() -> Path:
    env = os.environ.get("QWEN_HOME") or os.environ.get("QWEN_CONFIG_DIR")
    if env:
        return Path(env).expanduser()
    return HOME / ".qwen"


def _qwen_parse(path: Path) -> dict | None:
    sid = path.stem
    cwd = ""
    title = ""
    updated = 0.0
    saw = False
    for line in _lines_from(path, 200):
        row = _safe_json(line)
        if not isinstance(row, dict):
            continue
        saw = True
        ts = _iso_epoch(row.get("timestamp"))
        if ts:
            updated = max(updated, ts)
        if not cwd and isinstance(row.get("cwd"), str) and row.get("cwd"):
            cwd = row["cwd"]
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        role = str(msg.get("role") or row.get("type") or "").lower()
        if role in ("user", "human") and not title:
            parts = msg.get("parts") if "parts" in msg else msg.get("content")
            text = ""
            if isinstance(parts, list):
                text = "\n".join(str(p.get("text") or "") for p in parts
                                 if isinstance(p, dict) and not p.get("thought")
                                 and isinstance(p.get("text"), str))
            else:
                text = _blocks_text(parts)
            if text.strip():
                title = _squash(text)
        if title and cwd:
            break
    if not saw:
        return None
    if not cwd:
        # ~/.qwen/projects/<encoded>/chats/<id>.jsonl or tmp/<hash>/chats
        try:
            folder = path.parents[2]
            if folder.parent.name == "projects":
                cwd = _cwd_from_encoded(folder.name)
        except IndexError:
            pass
    if not updated:
        updated = _file_mtime(path)
    return {"id": sid, "cwd": cwd, "title": title or sid[:8], "updated": updated}


def _qwen_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for sub in ("projects", "tmp"):
        d = root / sub
        if not d.is_dir():
            continue
        try:
            for p in d.glob("*/chats/*"):
                if p.is_file() and p.suffix in (".jsonl", ".json"):
                    files.append(p)
        except OSError:
            continue
    files.sort(key=_file_mtime, reverse=True)
    return files


def list_qwen_sessions(limit: int = QWEN_SESSION_LIMIT) -> list[dict]:
    files = _qwen_files(_qwen_home())
    out: list[dict] = []
    seen: set[str] = set()
    for f in files[:limit * 2]:
        meta = _qwen_parse(f)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("qwen", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def _qwen_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    for f in _qwen_files(_qwen_home()):
        if f.stem != sid and sid not in f.name:
            continue
        meta = _qwen_parse(f)
        if meta and meta["id"] == sid:
            return _harness_entry("qwen", sid, meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f))
    return None


# ---- Cursor Agent ------------------------------------------------------------


def _cursor_home() -> Path:
    return Path(os.environ.get("CURSOR_CONFIG_DIR") or (HOME / ".cursor")).expanduser()


def _cursor_cwd(root: Path, sid: str) -> str:
    try:
        for meta_path in (root / "chats").glob(f"*/{sid}/meta.json"):
            data = _read_json(meta_path)
            if isinstance(data, dict):
                for key in ("cwd", "workspacePath", "workspace"):
                    val = data.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    except OSError:
        pass
    return ""


_CURSOR_TS = re.compile(r"^\s*<timestamp>.*?</timestamp>\s*", re.S)


def _cursor_user_text(text: str) -> str:
    return _CURSOR_TS.sub("", text or "").strip()


def _cursor_parse(path: Path, root: Path) -> dict | None:
    sid = path.stem
    title = ""
    saw = False
    for line in _lines_from(path, 80):
        row = _safe_json(line)
        if not isinstance(row, dict):
            continue
        role = str(row.get("role") or row.get("type") or "").lower()
        if not role:
            continue
        saw = True
        if role == "user" and not title:
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            text = _blocks_text(msg.get("content") if "content" in msg else row.get("content"))
            text = _cursor_user_text(text)
            if text:
                title = _squash(text)
        if title:
            break
    if not saw:
        return None
    cwd = _cursor_cwd(root, sid)
    if not cwd:
        # ~/.cursor/projects/<encoded>/agent-transcripts/<sid>/<sid>.jsonl
        try:
            cwd = _cwd_from_encoded(path.parents[2].name)
        except IndexError:
            pass
    return {"id": sid, "title": title or sid[:8], "cwd": cwd, "updated": _file_mtime(path)}


def _cursor_files(root: Path) -> list[Path]:
    proj = root / "projects"
    if not proj.is_dir():
        return []
    files: list[Path] = []
    try:
        for p in proj.glob("*/agent-transcripts/*/*.jsonl"):
            if p.is_file():
                files.append(p)
    except OSError:
        return []
    files.sort(key=_file_mtime, reverse=True)
    return files


def list_cursor_sessions(limit: int = CURSOR_SESSION_LIMIT) -> list[dict]:
    root = _cursor_home()
    out: list[dict] = []
    seen: set[str] = set()
    for f in _cursor_files(root)[:limit * 2]:
        meta = _cursor_parse(f, root)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("cursor", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def _cursor_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    root = _cursor_home()
    for f in _cursor_files(root):
        if f.stem != sid:
            continue
        meta = _cursor_parse(f, root)
        if meta:
            return _harness_entry("cursor", sid, meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f))
    return None


# ---- Factory Droid -----------------------------------------------------------


def _droid_home() -> Path:
    base = os.environ.get("FACTORY_HOME_OVERRIDE")
    return (Path(base).expanduser() if base else HOME) / ".factory"


def _droid_parse(path: Path) -> dict | None:
    sid = ""
    cwd = ""
    title = ""
    first_user = ""
    updated = 0.0
    calling = ""
    saw = False
    for i, line in enumerate(_lines_from(path, 300)):
        row = _safe_json(line)
        if not isinstance(row, dict):
            continue
        saw = True
        if i == 0 and row.get("type") == "session_start":
            sid = str(row.get("id") or "")
            cwd = str(row.get("cwd") or row.get("lastCwd") or "")
            title = str(row.get("title") or "")
            calling = str(row.get("callingSessionId") or "")
            updated = max(updated, _iso_epoch(row.get("timestamp")))
            continue
        if row.get("type") == "message":
            ts = _iso_epoch(row.get("timestamp"))
            if ts:
                updated = max(updated, ts)
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            if not first_user and str(msg.get("role") or "") == "user":
                text = _blocks_text(msg.get("content"))
                if text.strip():
                    first_user = _squash(text)
    if not saw:
        return None
    if not sid:
        sid = path.stem
    if calling and calling != sid:
        return None  # subagent or /btw side question
    if not title.strip() or title.strip().lower() in ("new session", "untitled"):
        title = first_user
    if not updated:
        updated = _file_mtime(path)
    return {"id": sid, "cwd": cwd, "title": title or sid[:8], "updated": updated}


def _droid_files(root: Path) -> list[Path]:
    sessions = root / "sessions"
    if not sessions.is_dir():
        return []
    files: list[Path] = []
    try:
        files += [p for p in sessions.glob("*.jsonl") if p.is_file()]
        for d in sessions.iterdir():
            if d.is_dir() and d.name != "btw":
                files += [p for p in d.glob("*.jsonl") if p.is_file()]
    except OSError:
        return []
    files.sort(key=_file_mtime, reverse=True)
    return files


def list_droid_sessions(limit: int = DROID_SESSION_LIMIT) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for f in _droid_files(_droid_home())[:limit * 2]:
        meta = _droid_parse(f)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("droid", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def _droid_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    for f in _droid_files(_droid_home()):
        if f.stem != sid:
            continue
        meta = _droid_parse(f)
        if meta:
            return _harness_entry("droid", sid, meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f))
    return None


# ---- Goose -------------------------------------------------------------------


def _goose_homes() -> list[Path]:
    """Every place Goose keeps its data dir on this OS."""
    root = os.environ.get("GOOSE_PATH_ROOT")
    if root:
        base = Path(root).expanduser()
        return [base / "data"]
    cands = [
        _local_data() / "goose",
        HOME / ".local" / "share" / "goose",
        HOME / "Library" / "Application Support" / "goose",
        HOME / "Library" / "Application Support" / "Block" / "goose" / "data",
        _app_support() / "Block" / "goose" / "data",
        _local_data() / "Block" / "goose" / "data",
    ]
    out: list[Path] = []
    for c in cands:
        if c not in out:
            out.append(c)
    return out


def _goose_dbs() -> list[Path]:
    return [h / "sessions" / "sessions.db" for h in _goose_homes()
            if (h / "sessions" / "sessions.db").is_file()]


def _goose_first_prompt(db: Path, sid: str) -> str:
    cols = _sqlite_cols(db, "messages")
    if "content_json" not in cols:
        return ""
    order = "created_timestamp" if "created_timestamp" in cols else "rowid"
    rows = _sqlite_rows(
        db, f"select content_json from messages where session_id = ? and role = 'user' "
            f"order by {order} asc limit 1", (sid,))
    if not rows:
        return ""
    raw = rows[0][0]
    parsed = _safe_json(raw) if isinstance(raw, str) else raw
    text = _blocks_text(parsed)
    if not text:
        text = _text_from(parsed)
    return _squash(text)


def list_goose_sessions(limit: int = GOOSE_SESSION_LIMIT) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for db in _goose_dbs():
        if len(out) >= limit:
            break
        cols = _sqlite_cols(db, "sessions")
        if "id" not in cols:
            continue
        want = ("id", "name", "description", "working_dir", "created_at",
                "updated_at", "parent_session_id", "archived_at")
        sel = ", ".join(c if c in cols else f"NULL as {c}" for c in want)
        rows = _sqlite_rows(
            db, f"select {sel} from sessions order by updated_at desc limit ?",
            (int(limit * 2),))
        for sid, name, desc, cwd, created, updated, parent, archived in rows:
            if not sid or archived:
                continue
            if parent and str(parent).strip():
                continue
            sid_s = str(sid)
            if sid_s in seen:
                continue
            title = str(name or "").strip() or str(desc or "").strip()
            if not title:
                title = _goose_first_prompt(db, sid_s)
            upd = _iso_epoch(updated) or _iso_epoch(created)
            seen.add(sid_s)
            out.append(_harness_entry("goose", sid_s, title, str(cwd or ""),
                                      upd, session_file=str(db)))
            if len(out) >= limit:
                break
    # legacy pre-1.10 .jsonl sessions
    legacy: list[Path] = []
    for home in _goose_homes():
        sessions_dir = home / "sessions"
        try:
            legacy += [p for p in sessions_dir.glob("*.jsonl") if p.is_file()]
        except OSError:
            continue
    legacy.sort(key=_file_mtime, reverse=True)
    for f in legacy:
        if len(out) >= limit:
            break
        header = _safe_json(next(_lines_from(f, 1), ""))
        if not isinstance(header, dict):
            continue
        sid = str(header.get("id") or f.stem)
        if sid in seen:
            continue
        seen.add(sid)
        title = str(header.get("description") or "").strip()
        upd = _iso_epoch(header.get("updated_at")) or _file_mtime(f)
        out.append(_harness_entry("goose", sid, title, str(header.get("working_dir") or ""),
                                  upd, session_file=str(f)))
    return out


def _goose_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    for row in list_goose_sessions(GOOSE_SESSION_LIMIT):
        if row["id"] == sid:
            return row
    return None


# ---- Crush -------------------------------------------------------------------


def _crush_config_dirs() -> list[Path]:
    cands: list[Path] = []
    env = os.environ.get("XDG_CONFIG_HOME")
    if env:
        cands.append(Path(env).expanduser() / "crush")
    cands += [
        _app_support() / "crush",
        HOME / ".config" / "crush",
        HOME / "Library" / "Application Support" / "crush",
    ]
    out: list[Path] = []
    for c in cands:
        try:
            key = str(c)
        except Exception:
            key = ""
        if key and c not in out:
            out.append(c)
    return out


def _crush_data_dirs() -> list[Path]:
    cands = [
        _local_data() / "crush",
        HOME / ".local" / "share" / "crush",
        HOME / "Library" / "Application Support" / "crush",
    ]
    out: list[Path] = []
    for c in cands:
        if c not in out:
            out.append(c)
    return out


def _crush_dbs() -> list[tuple[str, Path]]:
    """(cwd, crush.db) for every project Crush has tracked."""
    out: list[tuple[str, Path]] = []
    seen_dirs: set[str] = set()
    for cfg_dir in _crush_config_dirs():
        data = _read_json(cfg_dir / "projects.json")
        items = data.get("projects") if isinstance(data, dict) else data
        for it in items or []:
            if not isinstance(it, dict):
                continue
            path = str(it.get("path") or "")
            dd = str(it.get("data_dir") or "")
            if not dd:
                continue
            d = Path(dd).expanduser()
            if not d.is_absolute() and path:
                d = Path(path) / d
            if str(d) in seen_dirs:
                continue
            seen_dirs.add(str(d))
            if (d / "crush.db").is_file():
                out.append((path, d / "crush.db"))
    # also the data directories projects may live under
    for base in _crush_data_dirs():
        if (base / "crush.db").is_file() and str(base) not in seen_dirs:
            seen_dirs.add(str(base))
            out.append(("", base / "crush.db"))
        try:
            for db in base.glob("projects/*/crush.db"):
                if db.is_file() and str(db.parent) not in seen_dirs:
                    seen_dirs.add(str(db.parent))
                    out.append(("", db))
        except OSError:
            pass
    return out


def _crush_parse_db(cwd: str, db: Path) -> list[dict]:
    cols = _sqlite_cols(db, "sessions")
    if "id" not in cols:
        return []
    want = ("id", "parent_session_id", "title", "updated_at", "created_at")
    sel = ", ".join(c if c in cols else f"NULL as {c}" for c in want)
    rows = _sqlite_rows(db, f"select {sel} from sessions order by updated_at desc", ())
    out: list[dict] = []
    for sid, parent, title, updated, created in rows:
        if not sid or (parent and str(parent).strip()):
            continue
        upd = _iso_epoch(updated) or _iso_epoch(created)
        out.append({"id": str(sid), "title": str(title or "").strip(),
                    "cwd": cwd, "updated": upd, "db": str(db)})
    return out


def list_crush_sessions(limit: int = CRUSH_SESSION_LIMIT) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for cwd, db in _crush_dbs():
        for meta in _crush_parse_db(cwd, db):
            if meta["id"] in seen:
                continue
            seen.add(meta["id"])
            out.append(_harness_entry("crush", meta["id"], meta["title"], meta["cwd"],
                                      meta["updated"], session_file=meta["db"]))
    out.sort(key=lambda e: -float(e.get("updated") or 0))
    return out[:limit]


def _crush_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    for cwd, db in _crush_dbs():
        for meta in _crush_parse_db(cwd, db):
            if meta["id"] == sid or meta["id"].startswith(sid):
                return _harness_entry("crush", meta["id"], meta["title"], meta["cwd"],
                                      meta["updated"], session_file=meta["db"])
    return None


# ---- GitHub Copilot CLI ------------------------------------------------------


def _copilot_home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or (HOME / ".copilot")).expanduser()


def _copilot_workspace_cwd(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:80]:
            if line.startswith("cwd:"):
                return line.split(":", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


def _copilot_parse(path: Path, sid: str) -> dict | None:
    title = ""
    cwd = ""
    updated = 0.0
    saw = False
    for line in _lines_from(path, 400):
        row = _safe_json(line)
        if not isinstance(row, dict):
            continue
        saw = True
        ts = _iso_epoch(row.get("timestamp"))
        if ts:
            updated = max(updated, ts)
        kind = str(row.get("type") or "")
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if kind == "session.start":
            ctx = data.get("context") if isinstance(data.get("context"), dict) else {}
            cwd = cwd or str(ctx.get("cwd") or data.get("cwd") or "")
            sid = str(data.get("sessionId") or sid)
        elif kind == "user.message" and not title:
            text = _text_from(data.get("content"))
            if text.strip():
                title = _squash(text)
        if title and cwd:
            break
    if not saw:
        return None
    if not cwd:
        cwd = _copilot_workspace_cwd(path.parent / "workspace.yaml")
    if not updated:
        updated = _file_mtime(path)
    return {"id": sid, "title": title or sid[:8], "cwd": cwd, "updated": updated}


def _copilot_files(root: Path) -> list[tuple[Path, str]]:
    state = root / "session-state"
    if not state.is_dir():
        return []
    out: list[tuple[Path, str]] = []
    try:
        for d in state.iterdir():
            if d.is_dir():
                ev = d / "events.jsonl"
                if ev.is_file():
                    out.append((ev, d.name))
            elif d.is_file() and d.suffix == ".jsonl":
                out.append((d, d.stem))
    except OSError:
        return []
    out.sort(key=lambda pair: _file_mtime(pair[0]), reverse=True)
    return out


def list_copilot_sessions(limit: int = COPILOT_SESSION_LIMIT) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for f, sid_hint in _copilot_files(_copilot_home())[:limit * 2]:
        meta = _copilot_parse(f, sid_hint)
        if not meta or meta["id"] in seen:
            continue
        seen.add(meta["id"])
        out.append(_harness_entry("copilot", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f)))
        if len(out) >= limit:
            break
    return out


def _copilot_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    for f, sid_hint in _copilot_files(_copilot_home()):
        if sid_hint != sid and sid not in f.name:
            continue
        meta = _copilot_parse(f, sid_hint)
        if meta and meta["id"] == sid:
            return _harness_entry("copilot", sid, meta["title"], meta["cwd"],
                                  meta["updated"], session_file=str(f))
    return None


# ---- Cline CLI ---------------------------------------------------------------


def _cline_sessions_dir() -> Path:
    direct = os.environ.get("CLINE_SESSION_DATA_DIR")
    if direct:
        return Path(direct).expanduser()
    data = os.environ.get("CLINE_DATA_DIR")
    base = Path(data).expanduser() if data else Path(
        os.environ.get("CLINE_DIR") or (HOME / ".cline")).expanduser() / "data"
    return base / "sessions"


def _cline_truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in ("1", "true", "yes")


def _cline_messages_first_user(path: Path) -> str:
    data = _read_json(path)
    msgs = data if isinstance(data, list) else (
        data.get("messages") if isinstance(data, dict) else None)
    if not isinstance(msgs, list):
        return ""
    return _first_user_text(msgs)


def _cline_db_rows(db: Path) -> list[dict]:
    cols = _sqlite_cols(db, "sessions")
    if "session_id" not in cols:
        return []
    want = ("session_id", "prompt", "cwd", "started_at", "updated_at",
            "messages_path", "parent_session_id", "is_subagent", "model")
    sel = ", ".join(c if c in cols else f"NULL as {c}" for c in want)
    rows = _sqlite_rows(db, f"select {sel} from sessions order by started_at desc", ())
    out: list[dict] = []
    for (sid, prompt, cwd, started, updated, mpath, parent, subagent, model) in rows:
        if not sid:
            continue
        if _cline_truthy(subagent) or (parent and str(parent).strip()):
            continue
        title = _squash(prompt or "")
        if not title and mpath:
            p = Path(str(mpath))
            if not p.is_absolute():
                p = db.parent / p
            title = _cline_messages_first_user(p)
        upd = _iso_epoch(updated) or _iso_epoch(started)
        out.append({"id": str(sid), "title": title, "cwd": str(cwd or ""),
                    "updated": upd, "db": str(db), "model": model})
    return out


def _cline_dir_rows(sessions_dir: Path) -> list[dict]:
    if not sessions_dir.is_dir():
        return []
    out: list[dict] = []
    try:
        dirs = [d for d in sessions_dir.iterdir() if d.is_dir()]
    except OSError:
        return []
    dirs.sort(key=_file_mtime, reverse=True)
    for d in dirs:
        sid = d.name
        manifest = _read_json(d / f"{sid}.json")
        messages = d / f"{sid}.messages.json"
        if not isinstance(manifest, dict) and not messages.is_file():
            continue
        manifest = manifest if isinstance(manifest, dict) else {}
        if _cline_truthy(manifest.get("isSubagent") or manifest.get("is_subagent")):
            continue
        if manifest.get("parentSessionId") or manifest.get("parent_session_id"):
            continue
        title = ""
        for key in ("title", "name", "summary", "prompt", "firstPrompt"):
            val = manifest.get(key)
            if isinstance(val, str) and val.strip():
                title = _squash(val)
                break
        if not title and messages.is_file():
            title = _cline_messages_first_user(messages)
        cwd = ""
        for key in ("cwd", "workspaceRoot", "workspace", "workingDir"):
            val = manifest.get(key)
            if isinstance(val, str) and val.strip():
                cwd = val.strip()
                break
        upd = 0.0
        for key in ("updatedAt", "updated_at", "lastModified", "createdAt", "created_at", "startedAt"):
            upd = _iso_epoch(manifest.get(key))
            if upd:
                break
        if not upd:
            upd = max(_file_mtime(messages), _file_mtime(d / f"{sid}.json"))
        out.append({"id": sid, "title": title, "cwd": cwd, "updated": upd,
                    "db": str(sessions_dir), "model": manifest.get("model")})
    return out


def _cline_all_rows() -> list[dict]:
    sessions_dir = _cline_sessions_dir()
    db = sessions_dir / "sessions.db"
    rows = _cline_db_rows(db) if db.is_file() else []
    have = {r["id"] for r in rows}
    for r in _cline_dir_rows(sessions_dir):
        if r["id"] not in have:
            rows.append(r)
    rows.sort(key=lambda r: -float(r.get("updated") or 0))
    return rows


def list_cline_sessions(limit: int = CLINE_SESSION_LIMIT) -> list[dict]:
    return [_harness_entry("cline", r["id"], r["title"], r["cwd"], r["updated"],
                           session_file=r.get("db"), model=r.get("model"))
            for r in _cline_all_rows()[:limit]]


def _cline_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    for r in _cline_all_rows():
        if r["id"] == sid:
            return _harness_entry("cline", sid, r["title"], r["cwd"], r["updated"],
                                  session_file=r.get("db"), model=r.get("model"))
    return None


# ---- OpenHands CLI -----------------------------------------------------------


def _openhands_home() -> Path:
    return Path(os.environ.get("OPENHANDS_HOME") or (HOME / ".openhands")).expanduser()


def _openhands_parse(cdir: Path) -> dict | None:
    ev_dir = cdir / "events"
    if not ev_dir.is_dir():
        return None
    try:
        files = sorted(ev_dir.glob("event-*.json"))
    except OSError:
        return None
    if not files:
        return None
    title = ""
    updated = 0.0
    for f in files[:60]:
        data = _read_json(f)
        if not isinstance(data, dict):
            continue
        ts = _iso_epoch(data.get("timestamp"))
        if ts:
            updated = max(updated, ts)
        if not title and str(data.get("source") or "").lower() == "user":
            llm = data.get("llm_message") if isinstance(data.get("llm_message"), dict) else {}
            text = _blocks_text(llm.get("content") if "content" in llm else data.get("content"))
            if text.strip():
                title = _squash(text)
        if title:
            break
    updated = max(updated, _file_mtime(files[-1]))
    return {"id": cdir.name, "title": title or cdir.name[:8], "cwd": "", "updated": updated}


def list_openhands_sessions(limit: int = OPENHANDS_SESSION_LIMIT) -> list[dict]:
    root = _openhands_home() / "conversations"
    if not root.is_dir():
        return []
    try:
        dirs = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        return []
    dirs.sort(key=_file_mtime, reverse=True)
    out: list[dict] = []
    for d in dirs[:limit * 2]:
        meta = _openhands_parse(d)
        if not meta:
            continue
        out.append(_harness_entry("openhands", meta["id"], meta["title"], meta["cwd"],
                                  meta["updated"]))
        if len(out) >= limit:
            break
    return out


def _openhands_resolve(sid: str) -> dict | None:
    if not sid:
        return None
    cdir = _openhands_home() / "conversations" / sid
    meta = _openhands_parse(cdir)
    if not meta:
        return None
    return _harness_entry("openhands", sid, meta["title"], "", meta["updated"])


# ---- catalogue ---------------------------------------------------------------


def _live_entry(row: dict) -> dict | None:
    sf = str(row.get("omp_session_file") or "")
    if not sf:
        return None
    sid = session_id_from_file(sf)
    if not sid:
        return None
    clean = _clean_title(row.get("title") or "") or sid[:8]
    # Tern's own name for the session: a renamed tab ("Mono", "MonoAction")
    # wins, otherwise the omp title ("DEMO: Update hero copy")
    name = " ".join(str(row.get("tern_name") or "").split()) or clean
    try:
        updated = Path(sf).stat().st_mtime
    except OSError:
        updated = 0
    cwd = row.get("cwd") or ""
    return {
        "ref": f"omp:{sid}",
        "harness": "omp",
        "id": sid,
        "title": name,
        "label": _label(name),
        "project": _project(cwd),
        "cwd": cwd,
        "state": tern.agent_state(row) or "idle",
        "live": True,
        "pane": row.get("pane"),
        "updated": updated,
        "omp_session_file": sf,
    }


_NAMES_LOCK = threading.Lock()


_AUTO_LOCK = threading.Lock()


def _load_auto_list() -> list:
    try:
        data = _read_json(AUTO_SESSIONS_PATH)
    except Exception:
        return []
    if isinstance(data, list):
        return [str(r) for r in data if r]
    return []


def _load_auto_refs() -> set:
    return set(_load_auto_list())


def record_auto_session(ref: str) -> None:
    """Remember that Mono opened this session itself (new-session vote)."""
    ref = str(ref or "")
    if not ref:
        return
    with _AUTO_LOCK:
        refs = _load_auto_list()
        if ref in refs:
            return
        refs.append(ref)
        try:
            AUTO_SESSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = AUTO_SESSIONS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(refs[-200:]), encoding="utf-8")
            os.replace(tmp, AUTO_SESSIONS_PATH)
        except OSError:
            pass


def _load_session_names() -> dict:
    try:
        data = json.loads(SESSION_NAMES_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if v}
    except Exception:
        pass
    return {}


def remember_session_name(ref: str, name: str) -> str:
    """Name a session Mono started itself (shown in the picker and pill)."""
    clean = _clean_title(name)
    if not clean or not ref:
        return ""
    with _NAMES_LOCK:
        names = _load_session_names()
        names[str(ref)] = clean
        try:
            SESSION_NAMES_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = SESSION_NAMES_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(names), encoding="utf-8")
            os.replace(tmp, SESSION_NAMES_PATH)
        except OSError:
            pass
    return clean


def session_name_from_command(command: str, limit: int = 48) -> str:
    """The name a fresh Mono session gets from the user's first ask."""
    t = _clean_title(" ".join(str(command or "").split()))
    if not t:
        return "New session"
    if len(t) > limit:
        cut = t[:limit]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        t = cut.rstrip(" ,;:.") + "…"
    return t


def _named_row(row: dict | None) -> dict | None:
    if not isinstance(row, dict):
        return row
    names = _load_session_names()
    nm = names.get(str(row.get("ref") or ""))
    if nm:
        row = dict(row)
        row["title"] = nm
        row["label"] = _label(nm)
    return row


def catalog(agents: list[dict] | None = None) -> list[dict]:
    """Every connectable harness session, most recently active first.

    Live Tern sessions, omp sessions on disk and opencode sessions are
    merged into one recency-ordered list (each session named the way Tern
    names it, or its own title when it is not open in Tern).
    """
    agents = agents if agents is not None else tern.list_agents()
    out: list[dict] = []
    seen: set[str] = set()
    for row in agents or []:
        entry = _live_entry(row)
        if entry is None or entry["ref"] in seen:
            continue
        seen.add(entry["ref"])
        out.append(entry)
    for lister in (list_omp_sessions, list_opencode_sessions,
                   list_claude_sessions, list_codex_sessions,
                   list_agy_sessions, list_grok_sessions,
                   list_gemini_sessions, list_qwen_sessions,
                   list_cursor_sessions, list_droid_sessions,
                   list_goose_sessions, list_crush_sessions,
                   list_copilot_sessions, list_cline_sessions,
                   list_openhands_sessions):
        try:
            items = lister() or []
        except Exception:
            items = []  # one broken store never hides the other harnesses
        for s in items:
            ref = str(s.get("ref") or "")
            if not ref or ref in seen:
                continue
            seen.add(ref)
            out.append(s)
    out.sort(key=lambda e: (-float(e.get("updated") or 0), not e.get("live"),
                            str(e.get("label") or "").lower()))
    return [_named_row(e) for e in out]


# ---- resolution --------------------------------------------------------------


def _from_live(row: dict, sid: str) -> dict:
    out = dict(row)
    out["harness"] = "omp"
    out["session_id"] = sid
    out["ref"] = f"omp:{sid}"
    out["live"] = True
    return out


def _resolve_raw(ref, agents: list[dict] | None = None) -> dict | None:
    """The session a binding names: a live Tern row when it is open there,
    otherwise a row describing the session on disk / in its harness store."""
    ref = str(ref or "").strip()
    if not ref:
        return None
    agents = agents if agents is not None else tern.list_agents()
    harness, sid = parse_ref(ref)

    if not harness:
        # legacy bindings -----------------------------------------------------
        if sid.isdigit():
            row = tern.find_agent(agents, sid)
            if row is None:
                return None
            return _from_live(row, session_id_from_file(row.get("omp_session_file")))
        low = sid.lower()
        for a in agents or []:
            if low in (a.get("title") or "").lower():
                return _from_live(a, session_id_from_file(a.get("omp_session_file")))
        return None

    if harness == "omp":
        for a in agents or []:
            sf = str(a.get("omp_session_file") or "")
            if sf and session_id_from_file(sf) == sid:
                return _from_live(a, sid)
        path = find_omp_file(sid)
        if path is None:
            return None
        meta = _omp_meta(path)
        clean = _clean_title(meta["title"]) or sid[:8]
        cwd = meta["cwd"]
        state = "working" if tern.session_is_running(str(path)) else "idle"
        return {
            "ref": f"omp:{sid}",
            "harness": "omp",
            "session_id": sid,
            "id": sid,
            "pane": None,
            "live": False,
            "title": clean,
            "label": _label(clean),
            "project": _project(cwd),
            "cwd": cwd,
            "state": state,
            "model": None,
            "window": "",
            "omp_session_file": str(path),
            "program": "omp",
            "kind": "agent",
        }

    if harness == "opencode":
        info = opencode_info(sid)
        if info is None:
            return None
        return {
            "ref": f"opencode:{sid}",
            "harness": "opencode",
            "session_id": sid,
            "id": sid,
            "pane": None,
            "live": False,
            "title": info["title"],
            "label": info["label"],
            "project": info["project"],
            "cwd": info["cwd"],
            "state": "idle",
            "model": None,
            "window": "",
            "omp_session_file": None,
            "program": "opencode",
            "kind": "agent",
        }

    if harness == "claude":
        return _claude_resolve(sid)
    if harness == "codex":
        return _codex_resolve(sid)
    if harness in ("agy", "antigravity"):
        row = _agy_resolve(sid)
        if row is not None:
            row["ref"] = f"agy:{sid}"
        return row
    if harness == "grok":
        return _grok_resolve(sid)
    if harness == "gemini":
        return _gemini_resolve(sid)
    if harness == "qwen":
        return _qwen_resolve(sid)
    if harness == "cursor":
        return _cursor_resolve(sid)
    if harness == "droid":
        return _droid_resolve(sid)
    if harness == "goose":
        return _goose_resolve(sid)
    if harness == "crush":
        return _crush_resolve(sid)
    if harness == "copilot":
        return _copilot_resolve(sid)
    if harness == "cline":
        return _cline_resolve(sid)
    if harness == "openhands":
        return _openhands_resolve(sid)
    return None


# ---- delivery ----------------------------------------------------------------


def resolve(ref, agents: list[dict] | None = None) -> dict | None:
    """The session a binding names, with Mono's own name applied if it was
    started through the "new" binding."""
    return _named_row(_resolve_raw(ref, agents))


def _tail(text: str, limit: int = 240) -> str:
    s = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text or "").strip()
    s = re.sub(r"\s+", " ", s)
    return s[-limit:] if len(s) > limit else s


def _win_cmdline(argv: list[str]) -> str | None:
    """cmd.exe command line for a .cmd/.bat/.ps1 CLI shim on Windows.

    Windows cannot CreateProcess a batch file directly; npm-global CLIs
    install as ``*.cmd`` shims. One pre-quoted string keeps cmd's own
    quoting rules intact (the /s /c ""program" args" form).
    """
    if not _is_windows() or not argv:
        return None
    exe = str(argv[0])
    low = exe.lower()
    if low.endswith(".ps1"):
        ps = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *argv]
        return subprocess.list2cmdline(ps)
    if not low.endswith((".cmd", ".bat")):
        return None
    comspec = os.environ.get("COMSPEC") or "cmd.exe"

    def quote(arg: str) -> str:
        text = re.sub(r"\r?\n", " ", str(arg))  # cmd /c ends at a newline
        if text == "":
            return '""'
        if re.search(r'[\s"&|<>^()%!]', text):
            return '"' + text.replace('"', r'\"') + '"'
        return text

    args = " ".join(quote(a) for a in argv[1:])
    return f'"{comspec}" /d /s /c ""{exe}" {args}"'


def _pump(argv: list[str], cwd: str, timeout: float, cancel=None, on_tick=None,
          on_line=None) -> tuple[int, str, str, bool]:
    """Run a child, ticking/checking cancel, collecting stdout/stderr."""
    out_lines: list[str] = []
    err_lines: list[str] = []
    cmdline = _win_cmdline(argv)
    kwargs: dict = {
        "cwd": cwd if cwd and Path(cwd).is_dir() else None,
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE, "text": True, "encoding": "utf-8",
        "errors": "replace", "bufsize": 1,
    }
    if _is_windows():
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(cmdline if cmdline is not None else argv, **kwargs)
    except OSError as exc:
        return 127, "", str(exc), False

    def read(stream, sink):
        try:
            for line in stream:
                sink.append(line)
                if on_line:
                    on_line(line)
        except Exception:
            pass

    t_out = threading.Thread(target=read, args=(proc.stdout, out_lines), daemon=True)
    t_err = threading.Thread(target=read, args=(proc.stderr, err_lines), daemon=True)
    t_out.start()
    t_err.start()
    started = time.time()
    timed_out = False
    last_tick = 0.0
    while proc.poll() is None:
        now = time.time()
        if now - started > timeout:
            timed_out = True
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
            break
        if cancel is not None:
            try:
                if cancel():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        proc.kill()
                    break
            except Exception:
                pass
        if on_tick and now - last_tick >= 1.0:
            last_tick = now
            try:
                on_tick(now - started)
            except Exception:
                pass
        time.sleep(0.1)
    t_out.join(timeout=2)
    t_err.join(timeout=2)
    for stream in (proc.stdout, proc.stderr):
        try:
            stream.close()
        except Exception:
            pass
    code = proc.returncode if proc.returncode is not None else -1
    return code, "".join(out_lines), "".join(err_lines), timed_out


_PLAN_PRELUDE_RE = re.compile(
    r"^(the user|user\b|i should|i need to|i will|i'll|let me|we need"
    r"|okay,? so|alright,? so|hmm\b)", re.IGNORECASE)


def _clean_reply(reply: str) -> str:
    """Drop a leading internal-monologue line some models write into the
    answer text itself — e.g. a non-reasoning-parser model answering "hi"
    with "The user greeted me, so I should reply briefly.\\nHi! What can I
    help you with today?" — keeping genuine multi-line answers intact."""
    text = str(reply or "").strip()
    if "\n" not in text:
        # same monologue written inline without a newline: drop the leading
        # prelude sentence, but keep genuine single-sentence answers whole
        if _PLAN_PRELUDE_RE.match(text):
            # sentence end: space, capital (models glue sentences together) or EOS
            cut = re.search(r"\.(?=[\sA-Z]|$)", text)
            if cut and cut.end() < len(text):
                rest = text[cut.end():].lstrip()
                if rest:
                    return rest
        return text
    lines = text.splitlines()
    first = lines[0].strip()
    rest = "\n".join(lines[1:]).strip()
    if not rest or first.endswith("?"):
        return text
    if _PLAN_PRELUDE_RE.match(first):
        return rest
    return text


def send(row: dict, prompt: str, timeout: float = 900.0, cancel=None, on_tick=None) -> tuple[str, str]:
    """One turn on a session that has no live Tern pane. (reply, error)."""
    harness = row.get("harness") or ("opencode" if row.get("program") == "opencode" else "omp")
    dispatch = {
        "opencode": _send_opencode,
        "claude": _send_claude,
        "codex": _send_codex,
        "agy": _send_agy,
        "antigravity": _send_agy,
        "grok": _send_grok,
        "gemini": _send_gemini,
        "qwen": _send_qwen,
        "cursor": _send_cursor,
        "droid": _send_droid,
        "goose": _send_goose,
        "crush": _send_crush,
        "copilot": _send_copilot,
        "cline": _send_cline,
        "openhands": _send_openhands,
    }
    reply, err = dispatch.get(harness, _send_omp)(row, prompt, timeout, cancel, on_tick)
    if reply and not err:
        reply = _clean_reply(reply)
    return reply, err


def _send_omp(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    path = str(row.get("omp_session_file") or "")
    cwd = row.get("cwd") or ""
    if not path or not Path(path).exists():
        return "", "That Tern session file is gone — pick another session in the mono's settings."
    argv = [_omp_bin(), "-p", "--no-lsp"]
    if cwd and Path(cwd).is_dir():
        argv += ["--cwd", cwd]
    argv += ["--session", path, prompt]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    reply = ""
    try:
        messages = tern.session_messages(path, last=12)
        reply = tern.latest_reply(messages)
    except Exception:
        reply = ""
    if not reply:
        # fall back to the printed output, minus the progress lines
        lines = [ln.strip() for ln in out.splitlines()
                 if ln.strip() and not ln.strip().lower().startswith("working")]
        reply = " ".join(lines)
    if code != 0 and not reply:
        return "", _tail(err or out) or f"The agent exited with code {code}."
    return reply.strip(), ""


def _opencode_turn(sid: str, cwd: str, prompt: str, timeout: float, cancel,
                   on_tick) -> tuple[str, str, str]:
    """One opencode turn, or a brand-new session when `sid` is empty."""
    argv = [_opencode_bin(), "run", "--format", "json"]
    if sid:
        argv += ["--session", sid]
    argv.append(prompt)
    texts: list[str] = []
    state = {"sid": sid}

    def on_line(line: str) -> None:
        try:
            ev = json.loads(line)
        except Exception:
            return
        if not isinstance(ev, dict):
            return
        if not state["sid"] and ev.get("sessionID"):
            state["sid"] = str(ev["sessionID"])
        if ev.get("type") == "text":
            part = ev.get("part") or {}
            txt = part.get("text")
            if isinstance(txt, str) and txt:
                texts.append(txt)

    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick, on_line=on_line)
    if timed_out:
        return "", "The agent timed out (15 minutes).", state["sid"]
    reply = "".join(texts).strip()
    if not reply:
        # --format json may have changed; take the plain output as a last resort
        lines = [ln.strip() for ln in out.splitlines()
                 if ln.strip() and not ln.lstrip().startswith("{")]
        reply = " ".join(lines)
    if code != 0 and not reply:
        return "", _tail(err or out) or f"opencode exited with code {code}.", state["sid"]
    return reply.strip(), "", state["sid"]


def _send_opencode(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That opencode session has no id."
    cwd = row.get("cwd") or ""
    reply, err, _ = _opencode_turn(sid, cwd, prompt, timeout, cancel, on_tick)
    return reply, err


def _claude_turn(sid: str, cwd: str, prompt: str, timeout: float, cancel,
                 on_tick) -> tuple[str, str, str]:
    """One Claude Code turn, or a brand-new session when `sid` is empty."""
    binary = _claude_bin()
    if not _have_bin(binary):
        return "", "Claude Code (claude) is not installed — install it or pick another session.", sid
    argv = [binary, "-p"]
    if sid:
        argv += ["--resume", sid]
    argv += ["--permission-mode", "auto", "--output-format", "json", "--", prompt]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes).", sid
    data = _last_json(out)
    new_sid = sid
    if isinstance(data, dict):
        new_sid = str(data.get("session_id") or sid)
        result = str(data.get("result") or data.get("text") or "").strip()
        if data.get("is_error"):
            return "", _tail(result or str(data.get("error") or err or out)) or "Claude Code failed.", new_sid
        if result:
            return result, "", new_sid
    reply = out.strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"claude exited with code {code}.", new_sid
    return reply, "", new_sid


def _send_claude(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Claude Code session has no id."
    cwd = row.get("cwd") or ""
    reply, err, _ = _claude_turn(sid, cwd, prompt, timeout, cancel, on_tick)
    return reply, err


def _codex_turn(sid: str, cwd: str, prompt: str, timeout: float, cancel,
                on_tick) -> tuple[str, str, str]:
    """One Codex turn, or a brand-new session when `sid` is empty."""
    binary = _codex_bin()
    if not _have_bin(binary):
        return "", "Codex (codex) is not installed — install it or pick another session.", sid
    argv = [binary, "exec", "--json", "--skip-git-repo-check",
            "--sandbox", "workspace-write"]
    if sid:
        argv += ["resume", "--all", sid]
    argv += ["--", prompt]
    texts: list[str] = []
    state = {"failed": "", "sid": sid}

    def on_line(line: str) -> None:
        try:
            ev = json.loads(line)
        except Exception:
            return
        if not isinstance(ev, dict):
            return
        kind = ev.get("type")
        if kind == "thread.started":
            tid = ev.get("thread_id") or ev.get("session_id")
            if tid:
                state["sid"] = str(tid)
        elif kind == "item.completed":
            item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                texts.append(item["text"])
        elif kind == "turn.failed":
            error = ev.get("error")
            if isinstance(error, dict):
                state["failed"] = str(error.get("message") or "")
            elif error:
                state["failed"] = str(error)
        elif kind == "error" and isinstance(ev.get("message"), str):
            state["failed"] = ev["message"]

    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick, on_line=on_line)
    if timed_out:
        return "", "The agent timed out (15 minutes).", state["sid"]
    reply = "\n".join(t for t in texts if t).strip()
    if reply:
        return reply, "", state["sid"]
    if state["failed"]:
        return "", _tail(state["failed"]) or "Codex failed.", state["sid"]
    lines = [ln.strip() for ln in out.splitlines()
             if ln.strip() and not ln.lstrip().startswith("{")]
    reply = "\n".join(lines).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"codex exited with code {code}.", state["sid"]
    return reply, "", state["sid"]


def _send_codex(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Codex session has no id."
    cwd = row.get("cwd") or ""
    reply, err, _ = _codex_turn(sid, cwd, prompt, timeout, cancel, on_tick)
    return reply, err


def _send_agy(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Antigravity conversation has no id."
    binary = _agy_bin()
    if not _have_bin(binary):
        return "", "Antigravity (agy) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "-p", prompt, "--conversation", sid,
            "--output-format", "json", "--dangerously-skip-permissions"]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    data = _last_json(out)
    if isinstance(data, dict):
        status = str(data.get("status") or "").upper()
        reply = str(data.get("response") or "").strip()
        if status and status != "SUCCESS":
            return "", _tail(str(data.get("error") or status)) or "Antigravity failed."
        if reply:
            return reply, ""
        return "", _tail(str(data.get("error") or err or "Antigravity returned no reply.")) or "Antigravity failed."
    combined = f"{out}\n{err}".lower()
    if "authentication required" in combined:
        return "", "Antigravity isn't signed in — run `agy` once to sign in."
    reply = out.strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"agy exited with code {code}."
    return reply, ""


def _send_grok(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Grok session has no id."
    binary = _grok_bin()
    if not _have_bin(binary):
        return "", "Grok Build (grok) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "-p", prompt, "--resume", sid, "--output-format", "json",
            "--permission-mode", "bypassPermissions", "--no-auto-update"]
    if cwd and Path(cwd).is_dir():
        argv += ["--cwd", cwd]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    data = _last_json(out)
    if isinstance(data, dict):
        reply = str(data.get("text") or "").strip()
        message = str(data.get("error") or "").strip()
        stop = str(data.get("stopReason") or "")
        if reply:
            return reply, ""
        if message or stop in ("hook_blocked", "hook_stopped"):
            return "", _tail(message or f"Grok stopped ({stop}).") or "Grok failed."
        if code != 0:
            return "", _tail(err or "Grok returned no reply.") or f"grok exited with code {code}."
        return "", _tail(err or "Grok returned no reply.") or "Grok failed."
    reply = out.strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"grok exited with code {code}."
    return reply, ""


def _events_text(events: list[dict]) -> tuple[str, str]:
    """(last assistant text, first error text) from generic agent JSON events."""
    texts: list[str] = []
    error = ""
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("type") or ev.get("event") or "").lower()
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else None
        role = str((msg or {}).get("role") or ev.get("role") or data.get("role") or "").lower()
        source = str(ev.get("source") or "").lower()
        if any(word in kind for word in ("error", "failed", "failure")):
            candidate = (data.get("message") or ev.get("message") or data.get("error")
                         or ev.get("error") or data.get("content") or ev.get("text") or "")
            if candidate and not error:
                error = str(candidate)
        if role == "user" or source == "user":
            continue
        assistant = role in ("assistant", "model", "bot", "ai", "agent")
        resultish = any(word in kind for word in (
            "assistant", "result", "final", "completion", "response", "agent", "message"))
        if assistant or resultish:
            for key in ("result", "response", "text", "content"):
                val = data.get(key) if key in data else ev.get(key)
                if isinstance(val, str) and val.strip():
                    texts.append(val)
                    break
                if isinstance(val, (list, dict)):
                    body = _blocks_text(val)
                    if body.strip():
                        texts.append(body)
                        break
            if msg is not None:
                body = _blocks_text(msg.get("content") if "content" in msg else msg.get("parts"))
                if body.strip():
                    texts.append(body)
    return (texts[-1].strip() if texts else ""), error


def _send_gemini(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Gemini CLI session has no id."
    binary = _gemini_bin()
    if not _have_bin(binary):
        return "", "Gemini CLI (gemini) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "-p", prompt, "--resume", sid, "--output-format", "json",
            "--approval-mode", "yolo"]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    data = _last_json(out)
    if isinstance(data, dict):
        problem = data.get("error")
        if isinstance(problem, dict):
            problem = problem.get("message") or problem.get("code") or ""
        reply = str(data.get("response") or "").strip()
        if not reply and isinstance(data.get("messages"), list):
            reply = _events_text(data["messages"])[0]
        if problem:
            return "", _tail(str(problem)) or "Gemini failed."
        if reply:
            return reply, ""
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"gemini exited with code {code}."
    if not reply:
        return "", _tail(err) or "Gemini returned no reply."
    return reply, ""


def _send_qwen(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Qwen Code session has no id."
    binary = _qwen_bin()
    if not _have_bin(binary):
        return "", "Qwen Code (qwen) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "--resume", sid, "-p", prompt, "--output-format", "json", "--yolo"]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    events = _json_events(out)
    result = None
    for ev in events:
        if str(ev.get("type") or "") == "result":
            result = ev
    if result is not None:
        reply = str(result.get("result") or "").strip()
        if result.get("is_error"):
            return "", _tail(reply or str(result.get("error") or err or out)) or "Qwen failed."
        if reply:
            return reply, ""
    text, problem = _events_text(events)
    if text:
        return text, ""
    if problem:
        return "", _tail(problem) or "Qwen failed."
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"qwen exited with code {code}."
    if not reply:
        return "", _tail(err) or "Qwen returned no reply."
    return reply, ""


def _send_cursor(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Cursor Agent session has no id."
    binary = _cursor_bin()
    if not _have_bin(binary):
        return "", "Cursor Agent (cursor-agent) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "-p", prompt, "--output-format", "json", "--force", "--resume", sid]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    data = _last_json(out)
    if isinstance(data, dict):
        reply = str(data.get("result") or "").strip()
        error = str(data.get("error") or "").strip()
        subtype = str(data.get("subtype") or "")
        if data.get("is_error") or subtype == "error":
            return "", _tail(reply or error or err or out) or "Cursor Agent failed."
        if reply:
            return reply, ""
    combined = f"{out}\n{err}".lower()
    if "authentication required" in combined:
        return "", "Cursor Agent isn't signed in — run `cursor-agent login`."
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"cursor-agent exited with code {code}."
    if not reply:
        return "", _tail(err) or "Cursor Agent returned no reply."
    return reply, ""


def _send_droid(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Droid session has no id."
    binary = _droid_bin()
    if not _have_bin(binary):
        return "", "Factory Droid (droid) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "exec", "--session-id", sid, "--auto", "medium",
            "--output-format", "json", "--", prompt]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    data = _last_json(out)
    if isinstance(data, dict) and data.get("type") == "result":
        reply = str(data.get("result") or "").strip()
        if data.get("is_error"):
            return "", _tail(reply or str(data.get("error") or err or out)) or "Droid failed."
        if reply:
            return reply, ""
    if isinstance(data, dict):
        reply = str(data.get("result") or data.get("text") or "").strip()
        if reply:
            return reply, ""
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"droid exited with code {code}."
    if not reply:
        return "", _tail(err) or "Droid returned no reply."
    return reply, ""


def _send_goose(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Goose session has no id."
    binary = _goose_bin()
    if not _have_bin(binary):
        return "", "Goose (goose) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "run", "--resume", "--session-id", sid, "-t", prompt,
            "--output-format", "json", "--quiet"]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    events = _json_events(out)
    texts: list[str] = []
    problem = ""
    for ev in events:
        if isinstance(ev.get("messages"), list):
            for msg in ev["messages"]:
                if isinstance(msg, dict) and str(msg.get("role") or "") == "assistant":
                    body = _blocks_text(msg.get("content") if "content" in msg else msg.get("text"))
                    if body.strip():
                        texts.append(body)
            continue
        text, errtext = _events_text([ev])
        if text:
            texts.append(text)
        if errtext and not problem:
            problem = errtext
    reply = texts[-1].strip() if texts else ""
    if reply:
        return reply, ""
    if problem:
        return "", _tail(problem) or "Goose failed."
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"goose exited with code {code}."
    if not reply:
        return "", _tail(err) or "Goose returned no reply."
    return reply, ""


def _send_crush(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Crush session has no id."
    binary = _crush_bin()
    if not _have_bin(binary):
        return "", "Crush (crush) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "run", "-q", "-y", "--session", sid, prompt]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    reply = _strip_ansi(out).strip()
    if reply:
        return reply, ""
    if code != 0:
        return "", _tail(err or out) or f"crush exited with code {code}."
    return "", _tail(err) or "Crush returned no reply."


def _send_copilot(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Copilot CLI session has no id."
    binary = _copilot_bin()
    if not _have_bin(binary):
        return "", "GitHub Copilot CLI (copilot) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "-p", prompt, f"--resume={sid}", "--allow-all-tools", "--no-ask-user",
            "--output-format", "json", "--no-auto-update"]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    events = _json_events(out)
    texts: list[str] = []
    problem = ""
    for ev in events:
        kind = str(ev.get("type") or "")
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        if kind == "assistant.message":
            body = _text_from(data.get("content"))
            if body.strip():
                texts.append(_strip_ansi(body))
        elif kind in ("error", "session.error"):
            msg = _text_from(data.get("message") or data.get("error") or ev.get("message"))
            if msg and not problem:
                problem = msg
    reply = "\n".join(t.strip() for t in texts if t.strip()).strip()
    if reply:
        return reply, ""
    if problem:
        return "", _tail(problem) or "Copilot failed."
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"copilot exited with code {code}."
    if not reply:
        return "", _tail(err) or "Copilot returned no reply."
    return reply, ""


def _send_cline(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That Cline session has no id."
    binary = _cline_bin()
    if not _have_bin(binary):
        return "", "Cline CLI (cline) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "--id", sid, "--json", prompt]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    events = _json_events(out)
    text, problem = _events_text(events)
    if text:
        return text, ""
    if problem:
        return "", _tail(problem) or "Cline failed."
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"cline exited with code {code}."
    if not reply:
        return "", _tail(err) or "Cline returned no reply."
    return reply, ""


def _send_openhands(row: dict, prompt: str, timeout: float, cancel, on_tick) -> tuple[str, str]:
    sid = str(row.get("session_id") or row.get("id") or "")
    if not sid:
        return "", "That OpenHands conversation has no id."
    binary = _openhands_bin()
    if not _have_bin(binary):
        return "", "OpenHands (openhands) is not installed — install it or pick another session."
    cwd = row.get("cwd") or ""
    argv = [binary, "--headless", "--json", "--resume", sid, "-t", prompt]
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return "", "The agent timed out (15 minutes)."
    events = _json_events(out)
    text, problem = _events_text(events)
    if text:
        return text, ""
    if problem:
        return "", _tail(problem) or "OpenHands failed."
    reply = _strip_ansi(out).strip()
    if code != 0 and not reply:
        return "", _tail(err or out) or f"openhands exited with code {code}."
    if not reply:
        return "", _tail(err) or "OpenHands returned no reply."
    return reply, ""


# ---- starting a fresh session (Mono's "auto" binding) ----------------------


def screen_command() -> str:
    """A shell command an agent can run to screenshot the user's screen."""
    import shlex
    import tempfile

    out = str(Path(tempfile.gettempdir()) / "mono-screen.png")
    helpers = os.environ.get("MONO_HELPERS", "")
    py = os.environ.get("MONO_PYTHON", "")
    if helpers and Path(helpers).is_file():
        exe = py or sys.executable or "python3"
        return f'"{exe}" "{helpers}" screen "{out}"'
    if shutil.which("grim"):
        return f"grim {shlex.quote(out)}"
    if shutil.which("screencapture"):
        return f'screencapture -x "{out}"'
    if shutil.which("gnome-screenshot"):
        return f'gnome-screenshot -f "{out}"'
    if shutil.which("scrot"):
        return f"scrot {shlex.quote(out)}"
    return ""


def _new_omp(prompt: str, cwd: str, timeout: float, cancel, on_tick):
    binary = _omp_bin()
    if not _have_bin(binary):
        return None, "", "omp is not installed"
    try:
        before = {p.name for p in OMP_ROOT.glob("*/*.jsonl")}
    except OSError:
        before = set()
    argv = [binary, "-p", "--no-lsp"]
    if cwd and Path(cwd).is_dir():
        argv += ["--cwd", cwd]
        try:
            if Path(cwd).resolve() == Path.home().resolve():
                argv.append("--allow-home")
        except OSError:
            pass
    argv.append(prompt)
    code, out, err, timed_out = _pump(argv, cwd, timeout, cancel, on_tick)
    if timed_out:
        return None, "", "The agent timed out (15 minutes)."
    new_file = None
    try:
        fresh = [p for p in OMP_ROOT.glob("*/*.jsonl") if p.name not in before]
        if fresh:
            new_file = max(fresh, key=lambda p: p.stat().st_mtime)
    except OSError:
        new_file = None
    if new_file is not None:
        sid = session_id_from_file(new_file)
        meta = _omp_meta(new_file)
        row = _harness_entry("omp", sid, meta.get("title") or "",
                             meta.get("cwd") or cwd, time.time())
        row["omp_session_file"] = str(new_file)
        row["ref"] = f"omp:{sid}"
        reply = ""
        try:
            reply = tern.latest_reply(tern.session_messages(str(new_file), last=12))
        except Exception:
            reply = ""
        if not reply:
            lines = [ln.strip() for ln in out.splitlines()
                     if ln.strip() and not ln.strip().lower().startswith("working")]
            reply = " ".join(lines)
        if not reply and code != 0:
            return None, "", _tail(err or out) or f"omp exited with code {code}."
        return row, reply, ""
    return None, "", _tail(err or out) or f"omp did not start a new session (exit {code})."


def _new_opencode(prompt: str, cwd: str, timeout: float, cancel, on_tick):
    binary = _opencode_bin()
    if not _have_bin(binary):
        return None, "", "opencode is not installed"
    reply, err, sid = _opencode_turn("", cwd, prompt, timeout, cancel, on_tick)
    if err:
        return None, reply, err
    if not sid:
        return None, reply, "opencode did not report a new session id."
    return _harness_entry("opencode", sid, "", cwd, time.time()), reply, ""


def _new_codex(prompt: str, cwd: str, timeout: float, cancel, on_tick):
    binary = _codex_bin()
    if not _have_bin(binary):
        return None, "", "Codex (codex) is not installed"
    reply, err, sid = _codex_turn("", cwd, prompt, timeout, cancel, on_tick)
    if err:
        return None, reply, err
    if not sid:
        return None, reply, "Codex did not report a new session id."
    return _harness_entry("codex", sid, "", cwd, time.time()), reply, ""


def _new_claude(prompt: str, cwd: str, timeout: float, cancel, on_tick):
    binary = _claude_bin()
    if not _have_bin(binary):
        return None, "", "Claude Code (claude) is not installed"
    reply, err, sid = _claude_turn("", cwd, prompt, timeout, cancel, on_tick)
    if err:
        return None, reply, err
    if not sid:
        return None, reply, "Claude Code did not report a new session id."
    return _harness_entry("claude", sid, "", cwd, time.time()), reply, ""


def _new_session_order() -> list[tuple[str, object]]:
    """Startable harnesses, most recently active first.

    Mono's new chat lands in the harness the user last worked in rather
    than a fixed omp-first order: the catalog is recency-ordered across
    every store, so the first startable harness in it wins and the rest
    keep the fallback order (omp, opencode, Codex, Claude Code).
    """
    order = (("omp", _new_omp), ("opencode", _new_opencode),
             ("codex", _new_codex), ("claude", _new_claude))
    try:
        rows = catalog() or []
    except Exception:
        rows = []  # a broken catalogue must not pin the fallback order
    auto = _load_auto_refs()
    rows = [r for r in rows if str(r.get("ref") or "") not in auto]
    startable = {n for n, _ in order}
    first = next((str(r.get("harness") or "") for r in rows
                  if str(r.get("harness") or "") in startable), None)
    if first is not None:
        by_name = dict(order)
        order = [(first, by_name[first])] \
            + [(n, f) for n, f in order if n != first]
    return list(order)


def new_session_harness() -> str:
    """The harness a brand-new Mono session would open in right now."""
    return _new_session_order()[0][0]


def new_session(prompt: str, cwd: str = "", timeout: float = 900.0,
                cancel=None, on_tick=None, name: str = "") -> tuple[dict | None, str, str]:
    """Start a brand-new harness session for Mono's "auto" binding.

    Tries the harnesses installed on this machine, most recently active
    first, and returns (row, reply, error). The caller binds the row's ref
    so the chat continues in the new session.
    """
    errors: list[str] = []
    for _name, fn in _new_session_order():
        if cancel is not None:
            try:
                if cancel():
                    return None, "", "Cancelled."
            except Exception:
                pass
        row, reply, err = fn(prompt, cwd, timeout, cancel, on_tick)
        if row is not None:
            nm = remember_session_name(row.get("ref") or "", name) if name else ""
            if nm:
                row["title"] = nm
                row["label"] = _label(nm)
            return row, _clean_reply(reply), err
        if err and "not installed" in err.lower():
            continue
        if err:
            errors.append(f"{_name}: {err}")
    if errors:
        return None, "", _tail("; ".join(errors)) or "No agent could start a new session."
    return None, "", ("No coding agent found — install omp, opencode, Codex or "
                      "Claude Code, or pick a session from the gear.")
