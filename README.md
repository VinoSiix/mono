# Mono

![Mono demo: type a change, the orb shows Thinking, Implementing and Applying, then Done](docs/mono-demo.gif)

Point at your site, say what to change, and the coding agent you already run does it.

macOS and Linux, no git needed:

```sh
curl -fsSL https://monooverlay.vercel.app/install.sh | sh
```

Mono is a floating circle with pill eyes that sits on your desktop and follows
your cursor. Click the orb, type what should change, and Mono prompts the right
agent session, shows its work with a ring of eight eyes, and prints the answer
beside the orb. It runs as a shell overlay on Linux desktops with Omarchy, and
as a standalone desktop app elsewhere. Dictation is your own tool's job: Mono
does not bundle speech-to-text, and its input field accepts dictated text like
any keyboard (WisprFlow or any system dictation).

## Quickstart

The one-liner above downloads Mono to `~/.mono-src` and runs its installer.
It uses git when git is installed and downloads the source tarball when it
isn't. Re-run it to update.

From a clone instead:

Linux — one command:

```sh
git clone --depth 1 https://github.com/VinoSiix/mono.git && cd mono && ./install.sh
```

`./install.sh` links the Omarchy shell plugin when that shell is there
and otherwise delegates to the desktop installer below (macOS, and Linux
desktops without Omarchy). On Windows, run
`python desktop\install_desktop.py` from the clone instead.

macOS / Windows — same command works on macOS (it delegates); Windows runs
the desktop installer directly:

```sh
git clone --depth 1 https://github.com/VinoSiix/mono.git && cd mono && python3 desktop/install_desktop.py
```

Then:

- **Linux shell:** the orb appears after the shell restarts; click it to ask.
  `mono doctor` checks the bridge, plugin, site and agents.
- **Desktop app (macOS/Windows/Linux):** run `mono-desktop` — on macOS also
  `~/Applications/Mono.app` — Super/Cmd+Alt+M hides and shows the overlay.

`./install.sh --help` lists every link it makes; `./install.sh --dry-run` prints
the same actions without touching anything. It links the Mono overlay plugin
into the shell's plugin dir (e.g. `~/.config/omarchy/plugins/vinosiix.mono`)
and the shell bridge as `mono-bridge`, and never overwrites an existing
config. Restart the shell once to load Mono (`omarchy-restart-shell`, or
`pkill quickshell` — Hyprland respawns it).

Dictate with your own tool (WisprFlow etc.) while looking at the site —
Mono's input field takes dictated text like any keyboard.

### Desktop app (macOS, Windows, Linux)

`desktop/mono_desktop.py` runs the same QML overlay as a standalone window on
macOS, Windows and Linux (PySide6). `desktop/install_desktop.py` sets up a
venv and the app launcher (`--no-model --no-deps --dry-run`); the backend
autostarts beside it. Dictation is not bundled — use your own (WisprFlow or
any system dictation). Click the orb to open the capsule, pick `new` (or a
session) in the gear, and type to ask.

## Screenshots

| | |
| --- | --- |
| ![Mono orb](docs/screenshots/mono-orb.png) | ![Mono ask capsule](docs/screenshots/mono-capsule.png) |
| Mono: the circle with pill eyes that follows the cursor | Ask capsule: a typed request with `#id` attachment chips |
| ![Mono working](docs/screenshots/mono-working.png) | ![Mono answer](docs/screenshots/mono-reply.png) |
| Working: eight-eye ring and live status chip | Answer bubble: the agent's reply beside the orb |

Mono's shots are rendered from `plugin/vinosiix.mono/Mono.qml` offscreen
over a neutral backdrop.

![Mono landing page](docs/screenshots/landing.jpg)

The Mono landing page lives in `landing/index.html` — one black-and-white page
(live hero demo, harness list, feature walkthroughs, FAQ, install) with no CDN
or network calls; the only companions are the bundled font and the harness
logo SVGs under `landing/assets/`. Live at
https://monooverlay.vercel.app, or view it locally with
`python3 -m http.server -d landing 8080` and open http://localhost:8080/
(a hard reload on the phone after edits; it caches aggressively).

## Use it

- Click the orb and type the change, e.g. *“make the Selected Work link
  underlined”*, and press Enter. Dictate with your own tool if you like —
  the field accepts it like any keyboard. If the agent is busy, the ask waits
  in a stack under Mono; type `/cancel` to stop a running request.
- Prefer the CLI? Call `mono command "make the header smaller"`.

### Mono (floating assistant)

Mono is a shell-overlay plugin (`plugin/vinosiix.mono/Mono.qml`;
`install.sh` links it into the shell's plugin dir). A small
black-and-white circle with pill eyes sits on screen, follows the cursor,
and shows a working ring of eight eyes while the agent runs; clicking it
opens the glass input capsule.

Drag the circle to move it (right click shows the small toolbar: ask, send,
and reset — reset puts Mono back in its default spot with the default name),
and click its name tag to rename it. The dragged position is saved in
`~/.local/state/mono/mono-<id>.json` and the name in
`~/.local/state/mono/mono-list.json`; both are restored on the next shell
start or login.

Typing `/` in the capsule browses:

- **Commands** run locally: `/undo`, `/cancel`, `/clear`,
  `/session` (which session mono is tied to), `/help`. `/` commands and
  `/skills` also work mid-sentence.
- **Skills** come from `~/.agents/skills` and
  `~/.config/mono/skills`, rescanned every minute. Picking one
  inserts `/name `; on send the skill body rides along in the ask so the
  agent follows it directly.

Up/Down moves the highlight, Enter or Tab picks, Esc closes the picker.

Pasting into the capsule handles images and copied files as `#id` chips,
and a big text block (long or several lines) the same way: it is saved to
a file and shows as one pasted-text chip (`#id`) instead of flooding the
field, with the agent reading the block from disk. Short pastes land at
the caret.

Ask while the agent is still working and the ask waits in a small stack
under Mono instead of being dropped: tap a queued ask to take it back into
the field, `✕` to drop it. The stack shows five at a time; the
`+N more queued` and `‹ N earlier` rows page through the rest.

Mono's gear lists recent agent sessions; pick one to tie the orb to it, or
pick `new` to start a fresh session. `/session` shows which session and site
the orb is tied to. Targets are remembered per site in
`~/.local/state/mono/targets.json`, so a later request that no longer
mentions the URL still reaches the same agent.

While an agent works, Mono spins its ring of eight eyes and shows live
progress under its name tag (e.g. `Editing sky.css`,
`Running: Screenshotting the hero`, or a descriptive tool title). When the
agent answers, the reply appears in a bubble beside the orb.

Recovery paths keep the round trip usable when something is off:
- If the target agent is waiting for your answer when a request arrives,
  Mono waits while you answer, and sends your request automatically once the
  agent is idle again (up to 4 minutes).
- If the site can't be reached, the request fails fast with the URL instead
  of prompting the agent blindly.
- If the shell bridge stops responding, `mono doctor` reports it
  (`tern_ok` in `/api/state`, `/api/health`, and `tern_health` in the
  event log).
- On an error, Mono shows the reason beside the orb. If the request belonged
  to that orb, it goes back into the capsule so you can edit or resend it.

Recent requests are stored in `~/.local/state/mono/history.json` with their
status, target agent, error message, and changed files. `/clear` empties this
history.

Changed your mind? Type **“undo that”** (or **“undo the last
change”**, **“revert that”**, **“put it back”**, or `/undo`). Before a
prompt is sent, the backend snapshots the site's text files; when the turn
finishes, only files that actually changed are recorded with their previous
content and post-change hash. Undo restores them (modified, added, or
deleted) and Mono shows the reverted file names beside the orb. It refuses
with a clear message if any of those files changed again
since — newer edits by you or another agent are never overwritten — and it
says so if there is nothing (or nothing new) to undo. Records live in
`~/.local/state/mono/undo.json` (last 8); read-only replies leave
nothing to undo. `POST /api/undo` with `{"id": "<history entry id>"}` undoes a
specific request, or `{}` undoes the latest change for the open site.

What works in the desktop host (`desktop/`): the orb and its cursor-following eyes (cursor
polled via Qt, 30 Hz), click to open the capsule, typing, pasting/dropping
images and files (`desktop/helpers.py` probes dimensions and renders
thumbnails cross-platform; no ffmpeg or ImageMagick required), queued asks,
settings (multiple monos, colours, session picker), replies, slash commands
and skills, and sending to any of the 15 harness sessions through the same
local backend (`backend/server.py` is started automatically and stopped on
exit).

With no shell bridge running, a request goes to
the session bound to your primary Mono (or `mono_session` in config); if no
Mono is bound, it falls back to the most recent harness session working in
the current site's project directory (`site_url`), and otherwise asks you to
pick a session from Mono's gear. Global hotkeys (optional, via `pynput`):
**Super/Cmd + Alt + M** hides/shows the overlay. A tray icon offers Quit.
On macOS allow Accessibility for global hotkeys when prompted.

How the window behaves: a frameless transparent always-on-top window covering
the primary screen's available area (below the macOS menu bar / Windows
taskbar). MonoCore's existing input mask is evaluated in QML; the host
hit-tests the pointer against those regions and toggles
`Qt.WindowTransparentForInput`, so clicks pass through everywhere except the
orb, name tag, capsule, menus, reply and the full-screen dismiss layer while
typing. Keyboard focus is requested when the capsule opens, and clicking on
another app ends typing like a shell overlay would.

`python3 desktop/mono_desktop.py --smoke out.png` renders the closed orb and
the opened capsule offscreen (with the backend if not `--no-backend`) and
reports QML errors and painted pixels — CI runs it with
`QT_QPA_PLATFORM=offscreen` on Ubuntu, macOS and Windows.

The shell-overlay plugin is Linux-only; on macOS
and Windows Mono drives harness sessions directly (headless resume) rather
than a shell window. Session delivery works on all three.

## Harnesses

Mono is not tied to one agent CLI. Its session picker lists every
conversation on this machine across **15 harnesses**, newest first, and a
mono can be bound to any of them: the list is read-only from each harness's
own store, and a message resumes that exact conversation headless.

| Harness | Ref | Store read | Resumed with |
| --- | --- | --- | --- |
| omp | `omp:<uuid>` | Tern panes + `~/.omp/agent/sessions` | Tern pane, or `omp -p --session <file>` |
| OpenCode | `opencode:<id>` | `opencode.db` | `opencode run --session <id> --format json` |
| Claude Code | `claude:<uuid>` | `~/.claude/projects/*/*.jsonl` | `claude -p --resume <id>` |
| Codex | `codex:<uuid>` | `$CODEX_HOME/sessions` + `archived_sessions` | `codex exec --json resume <id>` |
| Antigravity | `agy:<id>` | `conversation_summaries.db` + `brain/<id>` | `agy -p --conversation <id>` |
| Grok Build | `grok:<uuid>` | `$GROK_HOME/sessions/<cwd>/<id>` | `grok -p --resume <id>` |
| Gemini CLI | `gemini:<uuid>` | `~/.gemini/tmp/<proj>/chats` | `gemini -p --resume <id>` |
| Qwen Code | `qwen:<id>` | `~/.qwen/{projects,tmp}/<proj>/chats` | `qwen --resume <id> -p` |
| Cursor Agent | `cursor:<chat-id>` | `~/.cursor/projects/*/agent-transcripts` | `cursor-agent -p --resume <id>` |
| Factory Droid | `droid:<uuid>` | `~/.factory/sessions` | `droid exec --session-id <id>` |
| Goose | `goose:<id>` | `sessions.db` (+ legacy `.jsonl`) | `goose run --resume --session-id <id>` |
| Crush | `crush:<uuid>` | `projects.json` → `crush.db` | `crush run --session <id>` |
| GitHub Copilot CLI | `copilot:<uuid>` | `~/.copilot/session-state/<id>` | `copilot -p --resume=<id>` |
| Cline CLI | `cline:<id>` | `sessions.db` / `<id>.json` + messages | `cline --id <id>` |
| OpenHands | `openhands:<id>` | `~/.openhands/conversations/<id>` | `openhands --headless --resume <id>` |

Each harness's own rules apply: titles from the harness (renamed tab,
custom/AI title, summary, thread name, generated title, or the first real
user prompt), its working directory for the resumed turn, and subagent or
child sessions hidden. A CLI that is not installed reports
“X is not installed — install it or pick another session.” instead of
failing silently.

**Platforms.** Session discovery and headless delivery are written to run on
Linux, macOS, and Windows: store roots are probed per OS (`~/.<tool>`,
`~/Library/Application Support`, `%APPDATA%` / `%LOCALAPPDATA%`, XDG), CLIs
are looked up on `PATH` and in their usual install directories
(`~/.local/bin`, `~/bin`, Homebrew, npm global, `%LOCALAPPDATA%\Programs`,
WinGet/scoop shims), npm `.cmd`/`.bat` shims are launched through `cmd.exe`
with UTF-8 pipes, and SQLite stores are opened read-only through `file:` URIs
that accept Windows drive paths. The Mono overlay runs natively as a
shell plugin on Linux and on macOS, Windows and Linux through the PySide6
desktop host (`desktop/mono_desktop.py`); the desktop installer, routing and
attachment helpers are all
cross-platform Python. CI runs the unit suite on Ubuntu, macOS and Windows
(Python 3.11 and 3.14) and renders the overlay offscreen and natively
(macOS/Windows) on all three.

## How it works

```
typed ask in Mono's capsule (dictated text from your own dictation tool
  lands in the field like any keyboard)
  → route: match current site URL/title/port/file cwd against Tern agents
           (`tern agents --all-windows --json`, transcripts, server cwd);
           without the bridge: the primary Mono's bound session, else the session
           whose cwd matches the site's project
  → prompt the agent through the Tern plugin `mono-bridge`
           (`cx.agents:try_ask`, queue-aware and draft-safe), or resume the
           harness session headless (`backend/sessions.py`)
  → wait for `idle` (surface `waiting_input`, auto-resume once answered,
    warn on an unreachable site)
  → show the reply beside the orb
```

Everything runs on this machine;
screenshots are never sent. The only network calls are to localhost services
(`4182` backend, the bridge's Unix socket, the local site).

## Layout

| Path | What |
| --- | --- |
| `backend/server.py` | HTTP + SSE server, state machine, agent orchestration |
| `backend/tern.py` | Tern CLI wrapper, site discovery, routing, plugin bridge |
| `backend/sessions.py` | Harness session catalogue (15 harnesses) and headless delivery |
| `backend/history.py` | persisted recent-request history |
| `backend/undo.py` | pre-prompt site snapshots, safe undo records and restore |
| `backend/doctor.py` | `mono doctor` environment checks and hints |
| `backend/config.py` | defaults, paths, config loader |
| `plugin/vinosiix.mono/` | Mono: shell overlay plugin (QML) + manifest + cursor reader helper (`cursor-reader.c`/`.sh`, compiled on first use into `~/.local/state/mono/`) |
| `desktop/` | cross-platform desktop host (macOS/Windows/Linux, PySide6) running the same QML overlay |
| `tern-plugin/` | Tern window plugin (`mono-bridge`, Luau; the shell bridge) |
| `landing/` | landing page for Mono (index.html + bundled font/logos in assets/) |
| `docs/screenshots/` | README screenshots |
| `install.sh` | idempotent installer (`--help`, `--dry-run`) |
| `bin/mono` | CLI: `stop`, `cancel`, `command`, `status`, `route`, `health`, `restart` |
| `tests/` | unit tests (including harness discovery/delivery and cross-platform paths) |

State and logs live in `~/.local/state/mono/` (`events.log` records every
request, route score, ask and result; `history.json` holds the recent
request list; `undo.json` holds the last site-change snapshots for undo).
Config lives in `~/.config/mono/config.json` (see
`config.example.json`).

## Config highlights

| Key | Default | Meaning |
| --- | --- | --- |
| `site_url` | `null` | Pin a site instead of auto-discovering one from Tern agents |
| `target_pane` | unset | Force a Tern agent pane instead of routing |
| `mono_session` | `null` | Harness session bound to the primary Mono |

## Dependencies

- Optional: Tern with the `mono-bridge` plugin linked (`tern plugin link ...`) — adds live pane state, in-window send and mid-turn interrupt; everything else works without it
- `hyprctl`, `curl`, `jq` (Linux shell overlay; the harness
  session layer itself is cross-platform and only needs the CLI of the
  harness you bind to)
- The desktop host (macOS/Windows/Linux) needs Python + PySide6

## Check your setup

`mono doctor` verifies the whole setup in one pass and prints an
actionable hint for anything broken: config JSON and values, the bridge and agents,
the `mono-bridge` plugin, the backend, the current site's reachability, and the
routed target agent (label, project, pinned/sticky/automatic). Exit status is 0 unless something
failed; warnings (no site yet, no agent routed)
are informational.
`mono doctor --json` emits the same checks for scripts.

## Verify

```sh
tests/check.sh              # unit tests + backend health + automated checks
bin/mono route        # show routing scores for the current site
bin/mono status       # current backend state
bin/mono doctor       # check setup + shortcuts with hints
QT_QPA_PLATFORM=offscreen python3 desktop/mono_desktop.py --smoke /tmp/mono-smoke.png
                            # desktop host: offscreen render of closed + open orb
```

## Troubleshooting

- `Can't reach http://…`: the site's dev server is not responding; start it,
  then send the change again from the orb.
- `The plugin did not answer`: `tern plugin list` then
  `tern plugin reload mono-bridge` (the shell must be running).
- Wrong agent picked (or "No agent seems to be working on …"): click Mono's
  gear and pick the right session, then send the change again. `mono route`
  shows routing scores for the current site. `target_pane` / `site_url` in
  the config still force globally (then `mono restart`).
- Agent closed: its stored target is dropped automatically and the next
  request routes fresh; pick another session from Mono's gear if needed.

## License

MIT — see [LICENSE](LICENSE).

