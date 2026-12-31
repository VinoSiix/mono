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

- **Linux shell:** `mono doctor` (bridge, plugin, site, browser, keys) and
  `mono open`, or press Super + Alt + O.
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
| Mono: the circle with pill eyes that follows the cursor | Ask capsule: a typed request with thumbnail and `#id` attachment chips |
| ![Mono working](docs/screenshots/mono-working.png) | ![Mono answer](docs/screenshots/mono-reply.png) |
| Working: eight-eye ring and live status chip | Answer bubble, with a queued ask waiting to go out |
| ![HUD updated](docs/screenshots/hud-updated.png) | |
| After a change: reply, changed summary, refreshed preview | |

Mono's shots are rendered from `plugin/vinosiix.mono/Mono.qml` in a
headless compositor over a neutral backdrop; the HUD shots are cropped from
the live viewer.

![Mono landing page](docs/screenshots/landing.jpg)

The Mono landing page lives in `landing/index.html` — one black-and-white page
(live hero demo, harness list, feature walkthroughs, FAQ, install) with no CDN
or network calls; the only companions are the bundled font and the harness
logo SVGs under `landing/assets/`. Live at
https://monooverlay.vercel.app, or view it locally with
`python3 -m http.server -d landing 8080` and open http://localhost:8080/
(a hard reload on the phone after edits; it caches aggressively).

## Use it

- **Super + Alt + O** — open the viewer (full-screen + status HUD)
- Click the orb and type the change, e.g. *“make the Selected Work link
  underlined”*, and press Enter. Dictate with your own tool if you like —
  the field accepts it like any keyboard. While a request is still finding
  its agent or waiting for a busy agent to finish, the HUD shows that live
  status and `Esc` cancels it before any prompt reaches an agent (the
  history row is marked **Cancelled** and can be retried).
- Prefer the CLI? Call `mono command "make the header smaller"`. The
  type bar focuses its input, closes with `Esc` (returning focus to the
  keyboard button), and submits with `Enter`.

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

The HUD always shows which agent will receive the next request (e.g.
`→ Acme Studio · acme-site`), and its state: sending
(with the current step — `Finding the right agent…`, `Waiting for agent…`,
`Agent is busy — waiting…`, `Undoing last change…` — plus `Esc to cancel`),
working, needs you, updated, or couldn't do that. Click that target chip to
list the agents for the current site (title, cwd, state, routing score)
and **pin** one to the site, or switch back to automatic routing. The chip
stays available in the **updated** and **couldn't do that** states too, so if
a change landed on the wrong agent (or routing found no matching agent — the
chip then reads **Choose agent**) you can pick the right one and press Retry
right away. Targets are
remembered per site in `~/.local/state/mono/targets.json`, so a later
request that no longer mentions the URL still reaches the same agent;
a pinned agent stays selected until you change it or it exits.

- While an agent works, the HUD shows live progress from its transcript
  (e.g. `Editing sky.css`, `Running: Screenshotting the hero`, or a descriptive
  tool title) next to the site name, and the elapsed timer. When the agent
  needs your answer, after a change is done, or on an error, the terminal
  button in the HUD brings that agent's block to the front
  (`POST /api/focus`); it never touches the
  composer draft. You can also tab to it and press Enter. When a turn actually
  edits files, the updated state (and its history row) reports what changed
  from the same before/after diff used for undo, e.g.
  `Changed sky.css` or `Changed 2 files (index.html, sky.css)`; read-only
  replies show no changed summary.

Recovery paths keep the round trip usable when something is off:
- If the target agent is waiting for your answer when a request arrives,
  the HUD switches to **NEEDS YOU** with the agent's question, waits while
  you answer, and sends your request automatically once the agent is idle
  again (up to 4 minutes).
- If the site can't be reached, the HUD warns and the request
  fails fast with the URL instead of prompting the agent blindly.
- If the shell bridge stops responding, the HUD shows "The agent bridge
  isn't responding" within a few seconds (`tern_ok` in
  `/api/state`, `/api/health`, and `tern_health` in the event log), so you
  know before sending.
- On an error with a pending request, a **retry** button (circular arrow) in
  the HUD resends that same request; if there was none, it stays hidden.

 Click the clock button in the HUD to see **recent changes**: the last 20
 requests with their status (Working, Done, Failed, Cancelled),
 target agent, time, error message, and — for turns that edited files — a
 summary of the changed files. Each finished request has a **Retry** button that
sends the same command again, and **Clear history** empties the list. The
history is stored in `~/.local/state/mono/history.json`; a request that
was still running when the backend restarted is marked as interrupted so it
can be retried. Opening the picker, history panel, or type bar closes the
others, and clicking anywhere else (including on the site) closes the panel.

Changed your mind? Type **“undo that”** (or **“undo the last
change”**, **“revert that”**, **“put it back”**), or click **Undo** on the
newest finished row in **Recent changes**. Before a
prompt is sent, the backend snapshots the site's text files; when the turn
finishes, only files that actually changed are recorded with their previous
content and post-change hash. Undo restores them (modified, added, or
deleted), refreshes the preview, and shows the reverted file names in the
HUD. It refuses with a clear message if any of those files changed again
since — newer edits by you or another agent are never overwritten — and it
says so if there is nothing (or nothing new) to undo. Records live in
`~/.local/state/mono/undo.json` (last 8); read-only replies leave
nothing to undo. `POST /api/undo` with `{"id": "<history entry id>"}` undoes a
specific row, or `{}` undoes the latest change for the open site.

The HUD is keyboard- and screen-reader-friendly: the target picker moves with
`↑`/`↓`/`Home`/`End` and closes on `Esc`, every state change is announced via
a polite live region, and `prefers-reduced-motion: reduce` swaps the animated
waveform for a static one. The waveform loop stops entirely when the HUD is
idle, so an idle viewer costs no animation work. On narrow windows
the status text sits above its own action row so it stays readable.

Edits to `ui/` reach an already-open viewer without restarting anything: the
backend fingerprints the static UI files (`ui_version` in `/api/state` and SSE)
and the page reloads itself once it is safe — no typed draft, picker closed,
and no agent turn in progress — then restores the current state from
`/api/state`.

Site edits show up without a request too: the backend watches the
served site directory (`site.cwd` from the serving port, two levels deep,
bounded file count) and debounces writes into a `site_seq` bump once they
settle. The viewer then refreshes the preview when it is safe — idle,
no typed draft, no picker/history panel, not mid-turn — and shows a
short "Site changed · reloaded" toast. If you navigated somewhere else inside
the preview yourself, auto-refresh leaves you there until you press the reload
button or finish the next command.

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

The shell-overlay plugin and the browser viewer are Linux-only; on macOS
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
  → reload the preview and show the reply
```

Everything runs on this machine;
screenshots are never sent. The only network calls are to localhost services
(`4182` UI/backend, the bridge's Unix socket, the local site).

## Layout

| Path | What |
| --- | --- |
| `backend/server.py` | HTTP + SSE server, state machine, agent orchestration |
| `backend/tern.py` | Tern CLI wrapper, site discovery, routing, plugin bridge |
| `backend/sessions.py` | Harness session catalogue (15 harnesses) and headless delivery |
| `backend/history.py` | persisted recent-request history for the HUD panel |
| `backend/undo.py` | pre-prompt site snapshots, safe undo records and restore |
| `backend/sitewatch.py` | debounced site-directory change detection for live refresh |
| `backend/doctor.py` | `mono doctor` environment checks and hints |
| `backend/config.py` | defaults, paths, config loader |
| `ui/` | the viewer and glass HUD (plain HTML/CSS/JS) |
| `plugin/vinosiix.mono/` | Mono: shell overlay plugin (QML) + manifest + cursor reader helper (`cursor-reader.c`/`.sh`, compiled on first use into `~/.local/state/mono/`) |
| `desktop/` | cross-platform desktop host (macOS/Windows/Linux, PySide6) running the same QML overlay |
| `tern-plugin/` | Tern window plugin (`mono-bridge`, Luau; the shell bridge) |
| `landing/` | landing page for Mono (index.html + bundled font/logos in assets/) |
| `docs/screenshots/` | README screenshots |
| `install.sh` | idempotent installer (`--help`, `--dry-run`) |
| `bin/mono` | CLI: `open`, `stop`, `cancel`, `command`, `status`, `route`, `health`, `restart` |
| `tests/` | unit tests (including harness discovery/delivery and cross-platform paths) + Playwright UI check |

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
the `mono-bridge` plugin, the backend, the current site's reachability, the
routed target agent (label, project, pinned/sticky/automatic), the viewer browser,
the Hyprland shortcut, and whether the viewer window is open. Exit status is 0 unless something
failed; warnings (viewer closed, no site yet, no agent routed)
are informational.
`mono doctor --json` emits the same checks for scripts.

## Verify

```sh
tests/check.sh              # unit tests + backend health + headless UI check
bin/mono route        # show routing scores for the current site
bin/mono status       # current backend state
bin/mono doctor       # check setup + shortcuts with hints
QT_QPA_PLATFORM=offscreen python3 desktop/mono_desktop.py --smoke /tmp/mono-smoke.png
                            # desktop host: offscreen render of closed + open orb
```

## Troubleshooting

- `Can't reach http://…`: the site's dev server is not responding; start it,
  then use the retry button, retry from the recent-changes panel, or send
  the change again.
- `The plugin did not answer`: `tern plugin list` then
  `tern plugin reload mono-bridge` (the shell must be running).
- `The agent bridge isn't responding` in the HUD: the bridge is closed or not
  answering `tern agents --all-windows --json`; open it and the warning clears
  within ~8 s (`mono doctor` checks the bridge and the plugin too).
- Wrong agent picked (or "No agent seems to be working on …"): click the
  target chip in the HUD — it is still there in the error/updated states, and
  reads "Choose agent" when nothing routed — pick the right agent (this pins
  it to the site), then Retry, or use "Use automatic routing" to clear the
  mapping. `target_pane` / `site_url` in the config still force globally
  (then `mono restart`).
- Agent closed: its stored target is dropped automatically and the next
  request routes fresh; re-pin from the picker if needed.
- Viewer window missing: `mono open` focuses or relaunches it.

## License

MIT — see [LICENSE](LICENSE).

