# Contributing

Mono is three surfaces over one local backend: the shell QML overlay
(`plugin/vinosiix.mono`), the cross-platform desktop host (`desktop/`),
and the viewer layer (`backend/`, `ui/`). They share the HTTP API on
`127.0.0.1:4182`, so a change to a payload shape is a change to all three.

## Before you open a PR

- `bash tests/check.sh` — unit tests plus the headless UI checks; this is
  what CI runs.
- `./install.sh --dry-run` — the installer must stay side-effect-free in
  dry-run and must never overwrite an existing config.
- Overlay changes: render them offscreen first (`desktop/mono_desktop.py
  --smoke out.png`) — a QML brace indent bug is a real bug here, and the
  overlay owns the whole screen when it is wrong.
- Send routes must keep testing against a throwaway session id,
  never a real one: every fixture in `tests/` uses an obviously fake ref
  (`111111111111`, `omp:abc-123`) so a stray send cannot reach a real chat.

## Layout

| Path | What lives there |
|---|---|
| `plugin/vinosiix.mono` | the QML overlay (orb, capsule, settings) |
| `backend/` | `server.py`, session routing |
| `ui/` | the web viewer + status HUD |
| `desktop/` | cross-platform PySide6 host for the same QML overlay |
| `landing/` | the product page: one HTML file plus `landing/assets/` (font + harness logos); it loads no external assets |
| `tests/` | unit tests + Playwright checks |

## Style

- No new runtime dependencies without a reason in the PR body; every extra
  import is another thing a stranger's machine may not have.
- User-facing strings go through the existing wording patterns in the HUD
  and capsule ("Finding the right agent…", not "Loading…").
- Screenshots in the README are rendered headless; regenerate them the same
  way rather than cropping a live session.