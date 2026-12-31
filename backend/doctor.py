#!/usr/bin/env python3
"""Mono doctor: check config, services, browser and bindings."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import CONFIG_PATH, load_config  # noqa: E402
import tern  # noqa: E402

VERSION = "1.0.1"
OK, WARN, FAIL = "ok", "warn", "fail"
MODIFIERS = ((64, "Super"), (8, "Alt"), (4, "Ctrl"), (1, "Shift"))
REQUIRED_BINDS = (
    ("open", "Mono"),
)
PLUGIN_NAME = "mono-bridge"


def result(check_id: str, label: str, status: str, detail: str, hint: str = "") -> dict:
    return {
        "id": check_id,
        "label": label,
        "status": status,
        "detail": detail,
        "hint": hint,
    }


def decode_modmask(mask) -> list[str]:
    try:
        mask = int(mask)
    except (TypeError, ValueError):
        return []
    return [name for bit, name in MODIFIERS if mask & bit]


def binding_label(bind: dict) -> str:
    mods = decode_modmask(bind.get("modmask"))
    key = str(bind.get("key") or bind.get("keycode") or "?").upper()
    return "+".join([*mods, key])


class Env:
    """System access used by the checks; replaceable in unit tests."""

    def __init__(self, home: Path | None = None):
        self.home = Path(home or Path.home())

    def run(self, argv: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout,
            )
            return proc.returncode, proc.stdout or "", proc.stderr or ""
        except FileNotFoundError:
            return 127, "", f"{argv[0]}: command not found"
        except subprocess.TimeoutExpired:
            return 124, "", f"{argv[0]} timed out after {timeout:g}s"
        except OSError as exc:
            return 126, "", str(exc)

    def get_json(self, url: str, timeout: float = 2.5) -> tuple[bool, object, str]:
        try:
            with urlopen(url, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
            try:
                return True, json.loads(body), ""
            except ValueError:
                return True, body.strip(), ""
        except HTTPError as exc:
            return False, None, f"HTTP {exc.code}"
        except URLError as exc:
            return False, None, str(exc.reason)
        except Exception as exc:
            return False, None, str(exc)

    def site_meta(self, url: str, timeout: float = 3.0) -> dict:
        return tern.fetch_site_meta(url, timeout=timeout)

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def is_file(self, path: str) -> bool:
        return Path(path).is_file()

def check_config(cfg: dict, path: Path) -> dict:
    label = "config"
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return result(
            "config", label, WARN,
            f"{path} not found — running with defaults",
            "cp config.example.json ~/.config/mono/config.json (or run install.sh)",
        )
    except OSError as exc:
        return result("config", label, FAIL, f"can't read {path}: {exc}",
                      "check file permissions on the config directory")
    try:
        user = json.loads(raw)
    except ValueError as exc:
        return result("config", label, FAIL, f"{path} is not valid JSON: {exc}",
                      "fix the JSON or restore config.example.json")
    if not isinstance(user, dict):
        return result("config", label, FAIL, f"{path} must contain a JSON object",
                      "restore config.example.json")

    problems = []
    port = cfg.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        problems.append(f"port={port!r} (expected 1–65535)")
    if problems:
        return result("config", label, FAIL, "; ".join(problems),
                      f"fix {path} (see config.example.json)")
    return result("config", label, OK, str(path))


def check_tern(env: Env) -> tuple[dict, list[dict]]:
    if not env.which("tern"):
        # the shell bridge is an Omarchy-shell extra: overlay and session
        # routing work without it, so a missing CLI is not a failure
        return result(
            "tern", "tern", WARN,
            "shell bridge CLI (`tern`) not on PATH — optional on this machine",
        ), []
    rc, out, err = env.run(["tern", "agents", "--all-windows", "--json"], timeout=10)
    if rc != 0:
        detail = (err or out).strip().splitlines()
        return result(
            "tern", "tern", FAIL,
            f"Tern not responding ({detail[0][:100] if detail else f'rc={rc}'})",
            "is Tern running? check `tern agents --all-windows --json`",
        ), []
    try:
        agents = json.loads(out)
        if not isinstance(agents, list):
            raise ValueError("not a list")
    except ValueError:
        return result("tern", "tern", FAIL, "unexpected `tern agents --json` output",
                      "update Tern or check `tern agents --all-windows --json`"), []
    return result("tern", "tern", OK, f"Tern running — {len(agents)} agent(s)"), agents


def check_plugin(env: Env) -> dict:
    rc, out, err = env.run(["tern", "plugin", "list"], timeout=10)
    if rc != 0:
        detail = (err or out).strip().splitlines()
        return result(
            "plugin", "plugin", FAIL,
            f"`tern plugin list` failed ({detail[0][:100] if detail else f'rc={rc}'})",
            f"tern plugin link {Path(__file__).resolve().parents[1]}/tern-plugin",
        )
    line = ""
    for row in out.splitlines():
        parts = row.split()
        if parts and parts[0] == PLUGIN_NAME:
            line = row.strip()
            break
    if not line:
        return result(
            "plugin", "plugin", FAIL, f"{PLUGIN_NAME} is not loaded",
            f"tern plugin link {Path(__file__).resolve().parents[1]}/tern-plugin "
            f"&& tern plugin reload {PLUGIN_NAME}",
        )
    if not re.search(r"\bready\b", line):
        return result(
            "plugin", "plugin", FAIL, f"{PLUGIN_NAME} not ready: {line[:90]}",
            f"tern plugin reload {PLUGIN_NAME}",
        )
    return result("plugin", "plugin", OK, f"{PLUGIN_NAME} ready")


def check_backend(cfg: dict, env: Env,
                  sleep=time.sleep) -> tuple[dict, dict]:
    base = f"http://{cfg.get('host', '127.0.0.1')}:{cfg.get('port', 4182)}"
    ok, data, err = env.get_json(base + "/api/health", timeout=2.5)
    # Right after install/launch the backend may still be binding; retry
    # briefly before calling FAIL so a one-second boot race does not scare.
    tries = 0
    while tries < 2 and (not ok or not isinstance(data, dict)
                         or not data.get("ok")):
        tries += 1
        sleep(1.5)
        ok, data, err = env.get_json(base + "/api/health", timeout=2.5)
    if not ok or not isinstance(data, dict) or not data.get("ok"):
        detail = err or "unexpected health response"
        return result(
            "backend", "backend", FAIL, f"not reachable at {base} ({detail})",
            "start it with `mono open` (or `mono start`)",
        ), {}
    state = {}
    state_ok, state_data, _ = env.get_json(base + "/api/state", timeout=3.0)
    if state_ok and isinstance(state_data, dict):
        state = state_data
    mode = state.get("mode") or data.get("mode") or "?"
    return result("backend", "backend", OK, f"{base} — {mode}"), state


def check_site(cfg: dict, state: dict, env: Env) -> dict:
    url = cfg.get("site_url") or (state.get("site") or {}).get("url") or ""
    if not url:
        return result(
            "site", "site", WARN, "no local site detected yet",
            "open the site in Tern, or set site_url in ~/.config/mono/config.json",
        )
    meta = env.site_meta(url)
    if not meta.get("reachable"):
        return result(
            "site", "site", FAIL, f"{url} is unreachable",
            "start the site's dev server, then retry (the HUD warns too)",
        )
    title = meta.get("title") or ""
    detail = f"{url} — {title}" if title else url
    return result("site", "site", OK, detail)


def check_routing(state: dict) -> dict:
    site = state.get("site") if isinstance(state.get("site"), dict) else {}
    target = state.get("target") if isinstance(state.get("target"), dict) else {}
    if not site.get("url"):
        return result(
            "routing", "routing", WARN, "no site open yet — nothing to route",
            "open your site in Tern, then ask for a change",
        )
    if not target or target.get("pane") is None:
        return result(
            "routing", "routing", WARN, f"no agent matched {site['url']}",
            "click the target chip in the HUD and pick an agent",
        )
    label = target.get("label") or target.get("title") or "agent"
    project = target.get("project") or ""
    if target.get("pinned"):
        how = "pinned"
    elif target.get("sticky"):
        how = "sticky"
    else:
        how = "automatic"
    detail = f"{label} · {project} — {how} (pane {target['pane']})" if project else (
        f"{label} — {how} (pane {target['pane']})"
    )
    return result("routing", "routing", OK, detail)


def check_bindings(env: Env) -> dict:
    if not env.which("hyprctl"):
        return result("bindings", "bindings", WARN,
                      "hyprctl not found — skipped (not on Hyprland?)")
    rc, out, err = env.run(["hyprctl", "binds", "-j"], timeout=3)
    if rc != 0:
        detail = (err or out).strip().splitlines()
        return result(
            "bindings", "bindings", WARN,
            f"couldn't read Hyprland bindings ({detail[0][:80] if detail else f'rc={rc}'})",
        )
    try:
        binds = json.loads(out)
    except ValueError:
        return result("bindings", "bindings", WARN, "unexpected `hyprctl binds -j` output")
    by_desc = {}
    for bind in binds if isinstance(binds, list) else []:
        if isinstance(bind, dict) and bind.get("description"):
            by_desc.setdefault(str(bind["description"]), binding_label(bind))
    present, missing = [], []
    for name, desc in REQUIRED_BINDS:
        if desc in by_desc:
            present.append(f"{by_desc[desc]} {name}")
        else:
            missing.append(desc)
    if missing:
        return result(
            "bindings", "bindings", FAIL,
            f"missing: {', '.join(missing)}"
            + (f" (have: {' · '.join(present)})" if present else ""),
            "re-add the binds in ~/.config/hypr (see README shortcuts), then `hyprctl reload`",
        )
    return result("bindings", "bindings", OK, " · ".join(present))


def check_viewer(env: Env) -> dict:
    if not env.which("hyprctl"):
        return result("viewer", "viewer", WARN,
                      "hyprctl not found — skipped (not on Hyprland?)")
    rc, out, _err = env.run(["hyprctl", "clients", "-j"], timeout=3)
    if rc != 0:
        return result("viewer", "viewer", WARN, "couldn't read Hyprland windows")
    try:
        clients = json.loads(out)
    except ValueError:
        return result("viewer", "viewer", WARN, "unexpected `hyprctl clients -j` output")
    for client in clients if isinstance(clients, list) else []:
        if not isinstance(client, dict):
            continue
        if client.get("class") == "mono" or str(
            client.get("title") or ""
        ).startswith("Mono"):
            return result("viewer", "viewer", OK,
                          f"viewer open ({client.get('title') or 'Mono'})")
    return result(
        "viewer", "viewer", WARN, "viewer window is not open",
        "Super+Alt+O (or `mono open`)",
    )



def check_legacy_names(env: Env) -> dict | None:
    """Warn when links from the old plugin names are still around."""
    home = env.home
    leftovers = []
    old_plugin = home / ".config" / "omarchy" / "plugins" / "vino.mono"
    if old_plugin.is_symlink() or old_plugin.exists():
        leftovers.append(str(old_plugin))
    tern_dirs = []
    if os.environ.get("TERN_CONFIG_DIR"):
        tern_dirs.append(Path(os.environ["TERN_CONFIG_DIR"]) / "plugins")
    tern_dirs.append(home / ".config" / "tern" / "plugins")
    tern_dirs.append(home / "Library" / "Application Support" / "Tern" / "plugins")
    for d in tern_dirs:
        for name in ("vino-voice-bridge.path", "vino-voice-bridge"):
            candidate = d / name
            if candidate.is_symlink() or candidate.exists():
                leftovers.append(str(candidate))
    if not leftovers:
        return None
    return result(
        "legacy-names", "plugin names", WARN,
        "old plugin names still present: " + ", ".join(leftovers),
        "re-run ./install.sh to move them to vinosiix.mono and mono-bridge",
    )


def run_checks(cfg: dict, env: Env | None = None, config_path: Path | None = None) -> list[dict]:
    env = env or Env()
    path = Path(config_path) if config_path else CONFIG_PATH
    results = [check_config(cfg, path)]
    tern_res, _agents = check_tern(env)
    results.append(tern_res)
    if tern_res["status"] == OK:
        results.append(check_plugin(env))
    else:
        results.append(result(
            "plugin", "plugin", WARN, "skipped — shell bridge not reachable",
        ))
    backend_res, state = check_backend(cfg, env)
    results.append(backend_res)
    results.append(check_site(cfg, state, env))
    results.append(check_routing(state))
    results.append(check_bindings(env))
    results.append(check_viewer(env))
    legacy = check_legacy_names(env)
    if legacy:
        results.append(legacy)
    return results


def summarize(results: list[dict]) -> dict:
    counts = {OK: 0, WARN: 0, FAIL: 0}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {
        "ok": counts[FAIL] == 0,
        "ok_count": counts[OK],
        "warn": counts[WARN],
        "fail": counts[FAIL],
    }


def render(results: list[dict]) -> str:
    tags = {OK: " OK ", WARN: "WARN", FAIL: "FAIL"}
    lines = ["Mono doctor"]
    for item in results:
        lines.append(f"[{tags[item['status']]}] {item['label']:<9} {item['detail']}")
        if item.get("hint"):
            lines.append(f"         -> {item['hint']}")
    summary = summarize(results)
    lines.append(
        f"{summary['ok_count']} ok · {summary['warn']} warning(s) · {summary['fail']} failed"
    )
    if summary["fail"]:
        lines.append("Fix the FAIL items above; warnings are optional.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mono doctor",
        description="Check Mono config, services, browser and keybindings.",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--version", action="store_true", help="print version")
    args = parser.parse_args(argv)
    if args.version:
        print(f"mono doctor {VERSION}")
        return 0
    cfg = load_config()
    results = run_checks(cfg, Env())
    summary = summarize(results)
    if args.json:
        print(json.dumps({"version": VERSION, "summary": summary, "checks": results}, indent=2))
    else:
        print(render(results))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
