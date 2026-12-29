"""Tern CLI client, website discovery, agent routing and the plugin bridge."""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from config import BRIDGE_DIR, LAST_SITE_FILE, TARGETS_FILE

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
LOCAL_URL_RE = re.compile(
    r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:/[^\s)\]\"'`<>*]*)?"
)
STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "your", "from", "into", "page",
    "site", "website", "you", "are", "not", "but", "was", "its", "our",
}


class TernError(RuntimeError):
    pass


def _tern_argv(sub: list[str], window: str | None = None) -> list[str]:
    if window:
        return ["tern", "--window", str(window), *sub]
    return ["tern", *sub]


def run_tern(sub: list[str], timeout: float = 15, window: str | None = None) -> str:
    try:
        proc = subprocess.run(
            _tern_argv(sub, window),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise TernError("tern is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise TernError(f"tern {' '.join(sub[:2])} timed out") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise TernError(err or f"tern exited with {proc.returncode}")
    return proc.stdout


def _read_session_rows(path: str, max_bytes: int = 262144) -> list[dict]:
    """Tail of an omp session JSONL (the last max_bytes, oldest first)."""
    if not path:
        return []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
    except OSError:
        return []
    lines = raw.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]  # a cut line is not valid JSON on its own
    rows: list[dict] = []
    for line in lines:
        try:
            row = json.loads(line)
        except Exception:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def session_messages(path: str, last: int = 30) -> list[dict]:
    """Recent omp session messages as transcript rows.

    Tern's `agents transcript` is empty in practice (the window plugin hands
    back []), so Monos read the omp session file directly. Each row keeps the
    shape latest_phase/latest_activity/latest_reply expect: assistant rows
    carry its tool calls and its final text (only when the turn ended), user
    and tool rows keep their text.
    """
    out: list[dict] = []
    for row in _read_session_rows(path):
        if row.get("type") != "message":
            continue
        msg = row.get("message") or {}
        role = msg.get("role")
        content = msg.get("content")
        text_parts: list[str] = []
        tools: list[dict] = []
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for c in content:
                if not isinstance(c, dict):
                    continue
                ctype = c.get("type")
                if ctype == "text" and isinstance(c.get("text"), str):
                    text_parts.append(c["text"])
                elif ctype == "toolCall":
                    raw_args = c.get("arguments")
                    if not isinstance(raw_args, dict):
                        raw_args = c.get("input") if isinstance(c.get("input"), dict) else {}
                    tools.append({
                        "name": c.get("name") or "",
                        "target": raw_args.get("path") or raw_args.get("file")
                        or raw_args.get("command") or "",
                    })
        if role == "assistant":
            final = str(msg.get("stopReason") or "") not in ("toolUse", "toolCalls")
            out.append({
                "role": "assistant",
                "text": " ".join(p.strip() for p in text_parts if p.strip()) if final else "",
                "tools": tools,
                "final": final,
            })
        elif role == "user":
            out.append({"role": "user", "text": " ".join(p.strip() for p in text_parts if p.strip())})
        elif role == "toolResult":
            out.append({"role": "tool", "text": " ".join(p.strip() for p in text_parts if p.strip())})
    return out[-last:] if last else out


def session_done_count(path: str) -> int:
    """Completed (final) assistant messages in an omp session file."""
    if not path:
        return 0
    count = 0
    for row in _read_session_rows(path):
        if row.get("type") != "message":
            continue
        msg = row.get("message") or {}
        if msg.get("role") == "assistant" and str(msg.get("stopReason") or "") not in ("toolUse", "toolCalls"):
            count += 1
    return count


# a session file silent this long has no live turn behind it anymore
SESSION_STALE_S = 300.0


def session_is_running(path: str) -> bool | None:
    """True while an omp session has an unfinished turn, None if unreadable.

    A turn that stopped writing to its session file more than
    SESSION_STALE_S ago is dead (interrupted headless run, killed
    process): reporting it as running would pin a Mono's spinner on
    "Applying…" forever, so stale files read as idle."""
    if not path:
        return None
    msgs = [r for r in _read_session_rows(path) if r.get("type") == "message"]
    if not msgs:
        return None
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return None
    if age > SESSION_STALE_S:
        return False
    msg = msgs[-1].get("message") or {}
    if msg.get("role") == "assistant":
        return str(msg.get("stopReason") or "") in ("toolUse", "toolCalls")
    return True


def _title_working(title: str) -> bool:
    """Working state from Tern's omp title spinner (fallback, no session file)."""
    head = (title or "")[:4]
    return any(0x2800 <= ord(ch) <= 0x28FF for ch in head)


def _pane_process(pane, timeout: float = 6.0) -> dict | None:
    try:
        data = json.loads(run_tern(["process", str(pane), "--json"], timeout=timeout))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _inspect_info(timeout: float = 15) -> dict:
    try:
        info = json.loads(run_tern(["inspect", "--json"], timeout=timeout))
        return info if isinstance(info, dict) else {}
    except Exception:
        return {}


def _pane_names_from_inspect(info: dict) -> dict[str, str]:
    """Custom tab names Tern's session list shows: {pane id: name}.

    Tern names a tab "Mono", "MonoAction", … when the user renamed it and
    otherwise shows the omp title; a Mono's session picker should use the
    same names the user sees in Tern.
    """
    out: dict[str, str] = {}
    for sess in (info or {}).get("sessions") or []:
        for tab in sess.get("tabs") or []:
            name = str(tab.get("name") or "").strip()
            if not name:
                continue
            for b in tab.get("blocks") or []:
                pid = b.get("id")
                if pid is not None:
                    out[str(pid)] = name
    return out


def _extra_omp_panes(agents: list[dict], timeout: float = 15,
                     info: dict | None = None) -> list[dict]:
    r"""omp agents Tern's agents plugin misses.

    `tern agents` only lists blocks whose command is omp; an omp started by
    typing `omp` in a shell block (the front process of a bash pane) shows
    in Tern's session list and titles itself but is not an "agent" block.
    Add those from `tern inspect` (all panes + titles + cwd) and
    `tern process` (the pane's foreground argv, where --restore names the
    omp session file).
    """
    known = {str(a.get("pane")) for a in agents}
    if info is None:
        info = _inspect_info(timeout=timeout)
    if not info:
        return []
    out: list[dict] = []
    for pane_row in info.get("panes") or []:
        pane = pane_row.get("pane")
        if pane is None or str(pane) in known:
            continue
        title = str(pane_row.get("title") or "")
        if not title.startswith("π"):
            continue  # not an omp pane (no omp title glyph)
        proc = _pane_process(pane, timeout=timeout)
        fg = (proc or {}).get("foreground") or {}
        argv = [str(x) for x in (fg.get("argv") or [])]
        if not fg or (fg.get("name") != "omp" and not (argv and Path(argv[0]).name == "omp")):
            continue
        session_file = ""
        for i, arg in enumerate(argv):
            if arg == "--restore" and i + 1 < len(argv):
                session_file = argv[i + 1]
                break
        running = session_is_running(session_file) if session_file else None
        if running is None:
            state = "working" if _title_working(title) else "idle"
        else:
            state = "working" if running else "idle"
        out.append({
            "pane": pane,
            "title": title,
            "cwd": pane_row.get("cwd") or fg.get("cwd") or "",
            "program": "omp",
            "kind": "agent",
            "state": state,
            "model": None,
            "window": "",
            "omp_session_file": session_file or None,
        })
    return out


def list_agents(timeout: float = 15) -> list[dict]:
    """All local Tern agents across windows (agent blocks and omp shells)."""
    try:
        out = run_tern(["agents", "--all-windows", "--json"], timeout=timeout)
        data = json.loads(out)
        agents = data if isinstance(data, list) else []
    except Exception:
        agents = []
    info = _inspect_info(timeout=timeout)
    names = _pane_names_from_inspect(info)
    try:
        agents = agents + _extra_omp_panes(agents, timeout=timeout, info=info)
    except Exception:
        pass
    for a in agents:
        nm = names.get(str(a.get("pane")))
        if nm:
            a["tern_name"] = nm
    return agents


def reachable(timeout: float = 8.0) -> tuple[bool, str]:
    """Probe whether the Tern CLI/app responds. Returns (ok, error detail)."""
    try:
        out = run_tern(["agents", "--all-windows", "--json"], timeout=timeout)
    except Exception as exc:
        return False, str(exc) or "tern did not respond"
    try:
        data = json.loads(out)
    except Exception:
        return False, "tern returned invalid JSON"
    if not isinstance(data, list):
        return False, "tern returned unexpected agents output"
    return True, ""


def get_transcript(pane: int | str, last: int = 30, window: str | None = None,
                   timeout: float = 10, session_file: str | None = None) -> list[dict]:
    """Transcript rows for an agent, read from its omp session file.

    `tern agents transcript` hands back [] in practice, so when the omp
    session file is known (an agent row's omp_session_file, or the file a
    pane's omp process --restore'd) read it directly; only fall back to the
    Tern CLI when there is no file.
    """
    if session_file:
        msgs = session_messages(session_file, last=max(last, 12))
        if msgs:
            return msgs
    try:
        out = run_tern(
            ["agents", "transcript", str(pane), "--last", str(last), "--json"],
            timeout=timeout,
            window=window,
        )
        data = json.loads(out)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def find_agent(agents: list[dict], pane) -> dict | None:
    for a in agents:
        if a.get("pane") == pane or str(a.get("pane")) == str(pane):
            return a
    return None


def agent_state(row: dict | None) -> str:
    r"""Tern's run state for an agent row, corrected for a stuck progress bar.

    Tern reads working/idle from omp's progress OSC 9;4; an interrupted or
    abandoned turn can leave that progress stuck, so Tern keeps reporting
    "working" long after the agent rests at its prompt. A live turn has
    busy=true (probed on a running omp: busy=true through the whole turn,
    false at the prompt), so a "working" row that says busy=false is not
    running anything.
    """
    if not row:
        return ""
    state = str(row.get("state") or "")
    if state == "working" and row.get("busy") is False:
        return "idle"
    return state


def transcript_text(messages: list[dict], limit: int = 24000) -> str:
    parts: list[str] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        for key in ("text", "title"):
            v = m.get(key)
            if isinstance(v, str) and v.strip():
                parts.append(v)
        for t in m.get("tools") or []:
            if not isinstance(t, dict):
                continue
            for key in ("name", "title", "target", "command", "output"):
                v = t.get(key)
                if isinstance(v, str) and v.strip():
                    parts.append(v[:800])
        if sum(len(p) for p in parts) > limit:
            break
    return "\n".join(parts)[:limit]


TOOL_ACTIVITY_LABELS = {
    "read": "Reading files…",
    "glob": "Searching files…",
    "grep": "Searching files…",
    "find": "Searching files…",
    "edit": "Editing files…",
    "write": "Editing files…",
    "ast_edit": "Editing files…",
    "apply_patch": "Editing files…",
    "bash": "Running a command…",
    "eval": "Running code…",
    "task": "Working with a helper…",
    "web_search": "Searching the web…",
}

# Tern transcripts put a generic tool kind in `title` ("Edit", "Read", "Bash")
# and the useful detail in `target` (a file path/line, or a short description
# such as "Screenshotting fixed mobile hero"). Map the kind to a verb and use
# the target for the detail instead of showing the bare kind.
FILE_TOOLS = {"read", "edit", "write", "ast_edit", "apply_patch"}
TOOL_ACTIVITY_VERBS = {
    "read": ("Reading", "Reading files…", " "),
    "glob": ("Searching", "Searching files…", " "),
    "grep": ("Searching", "Searching files…", " "),
    "find": ("Searching", "Searching files…", " "),
    "edit": ("Editing", "Editing files…", " "),
    "write": ("Editing", "Editing files…", " "),
    "ast_edit": ("Editing", "Editing files…", " "),
    "apply_patch": ("Editing", "Editing files…", " "),
    "bash": ("Running", "Running a command…", ": "),
    "eval": ("Running", "Running code…", ": "),
    "task": ("Helper", "Working with a helper…", ": "),
    "web_search": ("Searching the web", "Searching the web…", ": "),
    "web_fetch": ("Reading the web", "Reading the web…", ": "),
}


def _activity_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


GENERIC_TOOL_TITLES = {
    _activity_key(t)
    for t in (
        "read", "read file", "read files", "read image", "edit", "edit file",
        "edit files", "write", "write file", "write files", "bash", "shell",
        "command", "run", "run command", "exec", "grep", "glob", "find",
        "search", "search files", "task", "helper", "eval", "evaluate",
        "apply patch", "ast edit", "web search", "search web", "web fetch",
        "fetch", "running", "running command",
    )
}


def _is_generic_title(title: str, name: str) -> bool:
    key = _activity_key(title)
    if not key:
        return True
    if key == _activity_key(name):
        return True
    return key in GENERIC_TOOL_TITLES


def _file_target_detail(target: str) -> str:
    """Reduce a file target ("~/a/b.css:10-20, c.html") to readable basenames."""
    names: list[str] = []
    for raw in re.split(r",\s*", str(target or "")):
        part = raw.strip()
        if not part:
            continue
        part = re.sub(r":\d+(?:-\d+)?$", "", part)
        base = part.rstrip("/").rsplit("/", 1)[-1].strip()
        if base and base not in names:
            names.append(base)
    if not names:
        return ""
    shown = ", ".join(names[:3])
    if len(names) > 3:
        shown += f" +{len(names) - 3}"
    return shown


def _clean_activity(text: str, limit: int = 80) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"^[^A-Za-z0-9(\"'“]+", "", s)
    if len(s) > limit:
        s = s[:limit - 1].rstrip() + "…"
    return s


def tool_activity(tool: dict) -> str:
    """Short human description of one tool call."""
    if not isinstance(tool, dict):
        return ""
    name = str(tool.get("name") or "").strip().lower()
    title = _clean_activity(tool.get("title"))
    if title and not _is_generic_title(title, name):
        return title
    verb = TOOL_ACTIVITY_VERBS.get(name)
    if verb:
        prefix, fallback, sep = verb
        raw_target = tool.get("target")
        target = raw_target if isinstance(raw_target, str) else ""
        detail = _file_target_detail(target) if name in FILE_TOOLS else target
        detail = _clean_activity(detail)
        if detail:
            return _clean_activity(f"{prefix}{sep}{detail}")
        return fallback
    if title:
        return title
    if not name:
        return ""
    return TOOL_ACTIVITY_LABELS.get(name) or f"Using {name}…"


def latest_activity(messages: list[dict]) -> str:
    """Most recent tool activity from the current turn (after the last user message)."""
    if not isinstance(messages, list):
        return ""
    for m in reversed(messages):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "user":
            break
        if m.get("role") != "assistant":
            continue
        tools = m.get("tools")
        if not isinstance(tools, list):
            continue
        for t in reversed(tools):
            act = tool_activity(t)
            if act:
                return act
    return ""


# Phase words shown while the agent works: what it is doing right now is
# inferred from the most recent real tool call in the turn, never from a timer.
_IMPLEMENT_TOOLS = {"edit", "write", "ast_edit", "apply_patch"}
_APPLY_TOOLS = {"bash", "eval"}
_LOOK_TOOLS = {"read", "glob", "grep", "find", "web_search", "web_fetch", "task"}


def tool_phase(tool: dict) -> str:
    """'think' | 'implement' | 'apply' from a single tool call, or ''."""
    if not isinstance(tool, dict):
        return ""
    name = str(tool.get("name") or "").strip().lower()
    if name in _IMPLEMENT_TOOLS:
        return "implement"
    if name in _APPLY_TOOLS:
        return "apply"
    if name in _LOOK_TOOLS:
        return "think"
    return ""


def latest_phase(messages: list[dict]) -> str:
    """Phase of the current turn's last real action.

    A look-only tool (read, grep, …) after an edit or a command is the
    agent verifying, not starting over: it must not rewind the status to
    Thinking… once the change has been made. The newest implement/apply
    call in the turn wins; only a turn with no such call reads as think.
    """
    if not isinstance(messages, list):
        return ""
    looked = False
    for m in reversed(messages):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "user":
            break
        if m.get("role") != "assistant":
            continue
        tools = m.get("tools")
        if not isinstance(tools, list):
            continue
        for t in reversed(tools):
            phase = tool_phase(t)
            if phase in ("implement", "apply"):
                return phase
            if phase == "think":
                looked = True
    return "think" if looked else ""


PHASE_WORDS = {
    "think": "Thinking…",
    "implement": "Implementing…",
    "apply": "Applying…",
}


# ---- website discovery -------------------------------------------------------

def latest_reply(messages: list[dict]) -> str:
    """Last assistant text in a transcript (used when `tern agents` lags)."""
    for m in reversed(messages or []):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        text = m.get("text")
        if isinstance(text, str) and text.strip():
            return text
    return ""


def local_urls(text: str | None) -> list[str]:
    if not text:
        return []
    found = []
    for raw in LOCAL_URL_RE.findall(text):
        url = raw.rstrip(".,;:)`'\"*")
        if url not in found:
            found.append(url)
    return found


def discover_site_url(agents: list[dict], config: dict, use_transcripts: bool = True) -> str | None:
    """Pick the local website the user is most likely building/viewing."""
    if config.get("site_url"):
        return str(config["site_url"])
    # last messages are the freshest signal; command/running next; transcripts last.
    for a in agents:
        urls = local_urls(a.get("last_message"))
        if urls:
            save_last_site(urls[0])
            return urls[0]
    # A previously viewed site outranks old launch commands (which mention
    # dev servers long after the user moved on), as long as it is still up.
    if LAST_SITE_FILE.exists():
        saved = LAST_SITE_FILE.read_text(encoding="utf-8").strip()
        if saved and fetch_site_meta(saved).get("reachable"):
            return saved
    for a in agents:
        running = a.get("running")
        line = running.get("line") if isinstance(running, dict) else ""
        urls = local_urls(" ".join(x for x in [a.get("command") or "", line] if x))
        if urls:
            save_last_site(urls[0])
            return urls[0]
    if use_transcripts:
        for a in agents:
            if a.get("program") != "omp":
                continue
            text = transcript_text(get_transcript(a.get("pane"), last=12, window=a.get("window")))
            urls = local_urls(text)
            if urls:
                save_last_site(urls[0])
                return urls[0]
    if LAST_SITE_FILE.exists():
        saved = LAST_SITE_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    return None


def save_last_site(url: str | None) -> None:
    try:
        LAST_SITE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LAST_SITE_FILE.write_text((url or "").strip() + "\n", encoding="utf-8")
    except Exception:
        pass


# ---- persistent site -> agent targets ---------------------------------------

_TARGETS_LOCK = threading.Lock()


def site_key(url: str | None) -> str:
    """Stable key for a site: host:port only, ignoring scheme/path/query/case.

    One dev server serves one project, so every page of it shares one target;
    keying by path split a single site into unrelated targets and let a
    misroute on one page sticky the wrong session to the others.
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except Exception:
        return _norm(raw)
    if not parts.netloc:
        return _norm(raw)
    return parts.netloc.lower()


def load_targets() -> dict:
    try:
        if not TARGETS_FILE.exists():
            return {}
        data = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_targets(data: dict) -> None:
    try:
        TARGETS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = TARGETS_FILE.with_name(f".{TARGETS_FILE.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, TARGETS_FILE)
    except Exception:
        pass


def get_site_target(url: str | None) -> dict | None:
    if not url:
        return None
    with _TARGETS_LOCK:
        entry = load_targets().get(site_key(url))
    if isinstance(entry, dict) and entry.get("pane") is not None:
        return dict(entry)
    return None


def remember_target(url: str | None, agent: dict | None, *, pinned: bool = False) -> dict | None:
    """Store (or pin) the agent for a site. An existing pin is never downgraded."""
    if not url or not agent or agent.get("pane") is None:
        return None
    key = site_key(url)
    with _TARGETS_LOCK:
        data = load_targets()
        existing = data.get(key)
        if isinstance(existing, dict) and existing.get("pinned") and not pinned:
            return dict(existing)
        entry = {
            "pane": agent.get("pane"),
            "title": (agent.get("title") or "").strip(),
            "pinned": bool(pinned),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        data[key] = entry
        if len(data) > 40:
            pinned_items = {k: v for k, v in data.items() if isinstance(v, dict) and v.get("pinned")}
            auto_items = sorted(
                ((k, v) for k, v in data.items() if k not in pinned_items),
                key=lambda kv: str((kv[1] or {}).get("updated_at") or "") if isinstance(kv[1], dict) else "",
            )
            keep = max(0, 40 - len(pinned_items))
            data = {**dict(auto_items[-keep:] if keep else []), **pinned_items}
        _save_targets(data)
    return dict(entry)


def clear_site_target(url: str | None) -> None:
    if not url:
        return
    key = site_key(url)
    with _TARGETS_LOCK:
        data = load_targets()
        if key in data:
            data.pop(key, None)
            _save_targets(data)


def fetch_site_meta(url: str, timeout: float = 3.0) -> dict:
    info = {"url": url, "title": "", "reachable": False}
    try:
        req = Request(url, headers={"user-agent": "mono/0.1"})
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(512 * 1024)
            info["reachable"] = 200 <= resp.status < 400
        text = raw.decode("utf-8", "replace")
        m = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        if m:
            info["title"] = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    except Exception:
        pass
    return info


def port_cwd(url: str) -> str | None:
    """Find the working directory of the process serving a localhost URL."""
    try:
        parts = urlsplit(url)
        port = parts.port
        if parts.hostname not in LOCAL_HOSTS or not port:
            return None
        proc = subprocess.run(
            ["ss", "-ltnp"], capture_output=True, text=True, timeout=5
        )
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            if not re.search(rf":{port}(?!\d)", line):
                continue
            m = re.search(r"pid=(\d+)", line)
            if not m:
                continue
            try:
                cwd = os.readlink(f"/proc/{m.group(1)}/cwd")
                if cwd:
                    return cwd
            except OSError:
                continue
    except Exception:
        pass
    return None


def site_context(site_url: str | None) -> dict:
    ctx = {
        "url": site_url or "",
        "title": "",
        "cwd": None,
        "project": "",
        "hostport": "",
        "port": None,
        "path": "",
        "reachable": False,
    }
    if not site_url:
        return ctx
    parts = urlsplit(site_url)
    ctx["hostport"] = parts.netloc
    ctx["port"] = parts.port
    ctx["path"] = parts.path
    meta = fetch_site_meta(site_url)
    ctx["title"] = meta.get("title", "")
    ctx["reachable"] = meta.get("reachable", False)
    cwd = port_cwd(site_url)
    if cwd:
        ctx["cwd"] = cwd
        ctx["project"] = Path(cwd).name
    if not ctx["project"]:
        ctx["project"] = Path(parts.path).stem if parts.path not in ("", "/") else (parts.netloc or "site")
    return ctx


# ---- routing -----------------------------------------------------------------

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower())


def _contains_token(hay: str, token: str) -> bool:
    if not token:
        return False
    return bool(re.search(rf"(?<![a-z0-9_-]){re.escape(token)}(?![a-z0-9_-])", hay))


def _title_tokens(title: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", _norm(title))
    out = []
    for w in words:
        if len(w) >= 3 and w not in STOPWORDS and w not in out:
            out.append(w)
    return out[:5]


def score_agent(agent: dict, ctx: dict, transcript: str = "") -> tuple[int, list[str]]:
    """Score how strongly an agent's context matches the website being viewed."""
    url = _norm(ctx.get("url", ""))
    hostport = _norm(ctx.get("hostport", ""))
    port = str(ctx.get("port") or "")
    path = _norm(ctx.get("path", ""))
    basename = Path(path).name if path else ""
    project = _norm(ctx.get("project", ""))
    title_tokens = _title_tokens(ctx.get("title", ""))

    last = _norm(agent.get("last_message") or "")
    running = agent.get("running")
    run_line = ""
    if isinstance(running, dict):
        run_line = running.get("line") or ""
    cmd = _norm(" ".join(x for x in [agent.get("command") or "", run_line] if x))
    title = _norm(agent.get("title") or "")
    agent_cwd = agent.get("cwd") or ""
    agent_cwd_l = _norm(agent_cwd)
    trans = _norm(transcript)

    score = 0
    reasons: list[str] = []

    def add(points: int, why: str) -> None:
        nonlocal score
        if points:
            score += points
            reasons.append(f"{why}:{points}")

    hay_all = "\n".join([last, cmd, title, agent_cwd_l, trans])
    if url and url in last:
        add(120, "url-in-last")
    elif url and url in cmd:
        add(90, "url-in-command")
    elif url and url in trans:
        add(70, "url-in-transcript")
    if hostport:
        if hostport in last:
            add(70, "hostport-in-last")
        elif hostport in cmd:
            add(50, "hostport-in-command")
        elif hostport in trans:
            add(40, "hostport-in-transcript")
    if port:
        p = re.compile(rf"(?<!\d){re.escape(port)}(?!\d)")
        if p.search(last):
            add(45, "port-in-last")
        elif p.search(cmd):
            add(35, "port-in-command")
        elif p.search(trans):
            add(30, "port-in-transcript")
    if basename and len(basename) > 2:
        if basename in last:
            add(55, "path-in-last")
        elif basename in trans:
            add(40, "path-in-transcript")
        elif basename in cmd:
            add(25, "path-in-command")
    if project:
        if project in last:
            add(50, "project-in-last")
        elif project in trans:
            add(45, "project-in-transcript")
        elif project in cmd:
            add(35, "project-in-command")
        elif project in title:
            add(25, "project-in-title")

    site_cwd = ctx.get("cwd")
    if site_cwd and agent_cwd:
        try:
            sc = os.path.realpath(site_cwd)
            ac = os.path.realpath(agent_cwd)
            if sc == ac:
                add(70, "cwd-exact")
            elif sc.startswith(ac.rstrip("/") + "/"):
                add(30, "cwd-under-agent")
            elif ac.startswith(sc.rstrip("/") + "/"):
                add(20, "agent-under-cwd")
        except Exception:
            pass

    if title_tokens:
        hits = [t for t in title_tokens if _contains_token(hay_all, t)]
        if hits:
            add(min(45, 12 * len(hits)), "title-tokens:" + ",".join(hits))

    if "what to change" in last or "tell me what to change" in last:
        add(15, "invites-changes")

    state = agent.get("state")
    if state == "idle":
        add(5, "idle")
    elif state == "working":
        add(-10, "working-penalty")
    elif state == "exited":
        add(-80, "exited")

    return score, reasons


def routable_agents(agents: list[dict]) -> list[dict]:
    return [a for a in agents if a.get("program") == "omp" or a.get("kind") == "agent"]


def find_target_agent(target: dict | None, agents: list[dict]) -> dict | None:
    """Return the stored target's agent if it still exists and has not exited.

    Panes are opaque handles omp recycles, so the stored title is the stable
    identity: match it first and fall back to the pane handle.
    """
    if not isinstance(target, dict):
        return None
    candidates = [a for a in routable_agents(agents)
                  if str(a.get("state")) != "exited"]
    title = (target.get("title") or "").strip()
    if title:
        for a in candidates:
            if (a.get("title") or "").strip() == title:
                return a
    pane = target.get("pane")
    if pane is None:
        return None
    for a in candidates:
        if str(a.get("pane")) == str(pane):
            return a
    return None


def route_agent(
    ctx: dict,
    agents: list[dict],
    *,
    transcripts: dict | None = None,
    config: dict | None = None,
    threshold: int = 35,
    target: dict | None = None,
    score_all: bool = True,
) -> tuple[dict | None, list[dict]]:
    """Choose the Tern agent most likely responsible for the site in ctx.

    Precedence: explicit site pin > config target_pane > remembered site
    target (auto-sticky) > evidence score.

    With ``score_all=False`` a valid pin/sticky/config target short-circuits
    before any transcript reads or scoring (the picker and debug views keep
    ``score_all=True`` so every candidate keeps its score).
    """
    config = config or {}
    candidates = routable_agents(agents)
    pinned = config.get("target_pane")
    config_agent = None
    if pinned is not None:
        for a in candidates:
            if str(a.get("pane")) == str(pinned):
                config_agent = a
                break
    site_agent = find_target_agent(target, candidates)
    chosen = None
    how = "score"
    if site_agent is not None and isinstance(target, dict) and target.get("pinned"):
        chosen, how = site_agent, "pinned"
    elif pinned is not None:
        # Explicit config override: never silently route elsewhere.
        chosen, how = config_agent, "config"
    elif site_agent is not None:
        chosen, how = site_agent, "sticky"

    if chosen is not None and not score_all:
        return chosen, [{
            "pane": chosen.get("pane"),
            "title": chosen.get("title"),
            "cwd": chosen.get("cwd"),
            "score": None,
            "reasons": [],
            "state": chosen.get("state"),
            "chosen_by": how,
        }]

    scores: list[dict] = []
    best = threshold - 1
    for a in candidates:
        pane = a.get("pane")
        trans = ""
        if transcripts is not None and pane in transcripts:
            trans = transcripts[pane]
        else:
            trans = transcript_text(get_transcript(pane, last=30, window=a.get("window")))
            if transcripts is not None:
                transcripts[pane] = trans
        s, why = score_agent(a, ctx, trans)
        entry = {"pane": pane, "title": a.get("title"), "cwd": a.get("cwd"), "score": s, "reasons": why, "state": a.get("state")}
        scores.append(entry)
        if how == "score" and s > best:
            chosen = a
            best = s
    if how == "score" and chosen is not None and best < threshold:
        chosen = None
    if chosen is not None:
        for e in scores:
            if str(e.get("pane")) == str(chosen.get("pane")):
                e["chosen_by"] = how
                break
    scores.sort(key=lambda e: (-e["score"], str(e["pane"])))
    return chosen, scores


def target_info(agent: dict, ctx: dict | None = None, *, pinned: bool = False) -> dict:
    title = (agent.get("title") or "").strip()
    clean = re.sub(r"^[^A-Za-z0-9]+", "", title).strip()
    label = clean.split(":", 1)[0].strip() if ":" in clean else clean
    label = label[:24] or "Agent"
    cwd = agent.get("cwd") or ""
    project = ""
    if ctx and ctx.get("project"):
        project = ctx["project"]
    elif cwd and Path(cwd).name not in ("home", "root"):
        project = Path(cwd).name
    return {
        "pane": agent.get("pane"),
        "title": title,
        "label": label,
        "project": project,
        "cwd": cwd,
        "state": agent.get("state"),
        "model": agent.get("model"),
        "window": agent.get("window") or "",
        "omp_session_file": agent.get("omp_session_file"),
        "pinned": bool(pinned),
    }


# ---- plugin bridge -----------------------------------------------------------

_BRIDGE_LOCK = threading.Lock()
_BRIDGE_HEAL_GAP = 60.0
_last_heal = 0.0


def _bridge_heal() -> bool:
    """The window plugin's poller can stall silently (observed live: a loaded
    plugin stopped answering while `tern plugin list` still showed it ready).
    A timed-out round therefore reloads the plugin once and retries."""
    global _last_heal
    now = time.time()
    if now - _last_heal < _BRIDGE_HEAL_GAP:
        return False
    _last_heal = now
    try:
        proc = subprocess.run(["tern", "plugin", "reload", "vino-voice-bridge"],
                              capture_output=True, timeout=20)
        return proc.returncode == 0
    except Exception:
        return False


def _wait_resp(resp_path: Path, req_id: str, deadline: float) -> dict | None:
    while time.time() < deadline:
        if resp_path.exists():
            try:
                raw = resp_path.read_text(encoding="utf-8")
                resp = json.loads(raw) if raw.strip() else None
            except Exception:
                resp = None
            if isinstance(resp, dict) and resp.get("id") == req_id:
                try:
                    resp_path.unlink()
                except OSError:
                    pass
                return resp
        time.sleep(0.05)
    return None


def _bridge_call(fields: dict, timeout: float) -> dict:
    """One request/response round with the Tern window plugin."""
    with _BRIDGE_LOCK:
        BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
        req_path = BRIDGE_DIR / "req.json"
        resp_path = BRIDGE_DIR / "resp.json"
        req_id = uuid.uuid4().hex
        payload = json.dumps({"id": req_id, **fields})
        tmp = BRIDGE_DIR / f"req.{req_id}.tmp"
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, req_path)
        resp = _wait_resp(resp_path, req_id, time.time() + timeout)
        if resp is None and _bridge_heal():
            resp = _wait_resp(resp_path, req_id, time.time() + timeout)
        if resp is None:
            return {"id": req_id, "ok": False, "error": "The shell bridge plugin did not answer (is the shell open with vino-voice-bridge loaded?)"}
        return resp


def bridge_ask(pane, text: str, timeout: float = 8.0) -> dict:
    """Ask the Tern window plugin to call cx.agents:try_ask(pane, text)."""
    return _bridge_call({"pane": pane, "text": text}, timeout)


def bridge_interrupt(pane, timeout: float = 5.0) -> dict:
    """Ask the Tern window plugin to call cx.agents:interrupt(pane)."""
    return _bridge_call({"pane": pane, "action": "interrupt"}, timeout)


def press_escape(pane, *, window: str | None = None) -> bool:
    """Send Escape straight into a pane (omp's Stop key)."""
    if pane is None:
        return False
    try:
        run_tern(["send", str(pane), "keys", "Escape"], timeout=5, window=window)
        return True
    except Exception:
        return False


def interrupt_pane(pane, *, window: str | None = None) -> bool:
    """Stop an agent's current turn: Tern's agents:interrupt first, then an
    Escape keypress as the fallback when the bridge is not loaded."""
    if pane is None:
        return False
    try:
        resp = bridge_interrupt(pane)
        if resp and resp.get("ok"):
            return True
    except Exception:
        pass
    return press_escape(pane, window=window)


SESSIONS_DIR = Path.home() / ".omp" / "agent" / "sessions"
THINKING_TOAST_RE = re.compile(r"Thinking effort: ([A-Za-z]+)", re.I)
THINKING_LOG_RE = re.compile(r'"thinkingLevel":"([a-z]+)"')


def _session_log(cwd: str) -> Path | None:
    """Newest omp session log for a cwd (slug: home-relative)."""
    if not cwd:
        return None
    try:
        rel = os.path.relpath(cwd, str(Path.home()))
    except ValueError:
        return None
    if rel.startswith(".."):
        return None
    d = SESSIONS_DIR / ("-" + rel.replace(os.sep, "-"))
    if not d.is_dir():
        return None
    logs = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return logs[0] if logs else None


def current_thinking_level(cwd: str) -> str | None:
    log = _session_log(cwd)
    if log is None:
        return None
    tail = log.read_bytes()[-262144:].decode("utf-8", "ignore")
    hits = THINKING_LOG_RE.findall(tail)
    return hits[-1] if hits else None


def ensure_thinking_medium(pane, cwd: str = "", *, window: str | None = None,
                           max_cycles: int = 8) -> str:
    """Keep the target omp session at medium reasoning effort. The session
    log says the level without touching the TUI; otherwise cycle with
    shift+tab (app.thinking.cycle) until the Thinking effort toast reads
    medium."""
    level = current_thinking_level(cwd)
    if level == "medium":
        return "medium"
    for _ in range(max_cycles):
        run_tern(["send", str(pane), "keys", "shift+tab"], timeout=5, window=window)
        time.sleep(0.35)
        # the session log records every cycle (thinking_level_change) and
        # is the reliable signal; the pane toast was never captured and
        # the old loop cycled all 8 levels on every send
        if current_thinking_level(cwd) == "medium":
            return "medium"
        out = run_tern(["capture", str(pane)], timeout=5, window=window)
        m = THINKING_TOAST_RE.search(out)
        if m and m.group(1).lower() == "medium":
            return "medium"
    if current_thinking_level(cwd) == "medium":
        return "medium"
    return "unconfirmed"


def type_into_pane(pane, text: str, *, window: str | None = None) -> bool:
    """Deliver a prompt straight into an agent pane the way typing does:
    clear a leftover draft line (ctrl+u), paste the text, press Enter.

    Fallback for Tern's try_ask when it reports a pending prompt that never
    dispatches (status queued/busy), which leaves the agent idle while every
    new ask is answered busy and dropped.
    """
    try:
        run_tern(["send", str(pane), "keys", "ctrl+u"], timeout=5, window=window)
        time.sleep(0.15)
        run_tern(["send", str(pane), "paste", text], timeout=10, window=window)
        time.sleep(0.15)
        run_tern(["send", str(pane), "keys", "Enter"], timeout=5, window=window)
        return True
    except Exception:
        return False
