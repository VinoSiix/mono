"""Configuration and paths for Mono."""
from __future__ import annotations

import json
import os
from pathlib import Path

HOME = Path.home()
# The app root is the checkout this file lives in, so a clone anywhere works.
APP_DIR = Path(os.environ.get("MONO_APP", Path(__file__).resolve().parent.parent))
CONFIG_DIR = Path(os.environ.get("MONO_CONFIG_DIR", HOME / ".config" / "mono"))
STATE_DIR = Path(os.environ.get("MONO_STATE_DIR", HOME / ".local" / "state" / "mono"))
CONFIG_PATH = CONFIG_DIR / "config.json"
UI_DIR = APP_DIR / "ui"
BRIDGE_DIR = STATE_DIR / "bridge"
EVENTS_LOG = STATE_DIR / "events.log"
LAST_SITE_FILE = STATE_DIR / "last_site.txt"
TARGETS_FILE = STATE_DIR / "targets.json"
HISTORY_FILE = STATE_DIR / "history.json"
UNDO_FILE = STATE_DIR / "undo.json"

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 4182,
    "site_url": None,
    # Session mono is tied to: Tern pane id (number) or title substring.
    "mono_session": None,
    "done_hold_ms": 9000,
    "error_hold_ms": 7000,
    "prompt_template": (
        "UI change for the website at {site_url} (the user is looking at it "
        "live right now).\n"
        "Request: {command}\n\n"
        "These are small UI tweaks, not projects: just do them fast. Make the "
        "change directly in the site's files, keep it minimal and consistent "
        "with the existing design, and keep your reasoning effort at medium for "
        "this request - no long planning passes, no subagents, no extra "
        "verification beyond a quick check that the page still loads. For small "
        "UI tweaks use your best judgement instead of asking questions. Reply "
        "with one short sentence describing what changed."
    ),
}


def load_config() -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                cfg.update(user)
        except Exception:
            pass
    env_overrides = {
        "MONO_PORT": ("port", int),
        "MONO_SITE_URL": ("site_url", str),
    }
    for env, (key, cast) in env_overrides.items():
        if env in os.environ and os.environ[env] != "":
            try:
                cfg[key] = cast(os.environ[env])
            except Exception:
                pass
    if not cfg.get("site_url"):
        cfg["site_url"] = None
    return cfg
