#!/usr/bin/env bash
# Idempotent install: launcher, config, Mono overlay plugin, shell-bridge
# link. Never overwrites an existing config.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
DRY=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [--dry-run] [--help]

Installs Mono for the current user (idempotent; safe to re-run after
moving or updating the checkout):
  - links bin/mono into ~/.local/bin
  - creates ~/.config/mono/config.json from config.example.json
    (kept as-is if it already exists)
  - links the Mono overlay into the shell's plugin dir
    (e.g. ~/.config/omarchy/plugins/vino.mono)
  - links the shell-bridge plugin (tern-plugin/) as vino-voice-bridge
    when that shell's CLI is on PATH
  - on macOS, and on Linux desktops without the Omarchy shell, delegates
    to desktop/install_desktop.py (PySide6 overlay + launcher) instead;
    on Windows it prints the command to run there

Options:
  -n, --dry-run  print every action without changing anything
  -h, --help     show this help
EOF
}

for arg in "$@"; do
  case "$arg" in
    # a pasted trailing comment ("./install.sh # note") reaches the script
    # as an argument in shells without interactive_comments: ignore it
    \#*) continue ;;
    -h|--help) usage; exit 0 ;;
    -n|--dry-run) DRY=1 ;;
    *) echo "install.sh: unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

say() { echo "$@"; }
run() {
  if [ "$DRY" -eq 1 ]; then say "  + $*"; else "$@"; fi
}

say "Install prefix: $ROOT"
say "Home:           $HOME"
if [ "$DRY" -eq 1 ]; then say "Mode:           dry run (nothing is changed)"; fi

# One-time migration: runtime dirs used to carry the old project name; move
# them once so existing installs keep their config and state.
for pair in ".config/tern-voice .config/mono" \
            ".local/state/tern-voice .local/state/mono"; do
  old_rel=${pair%% *}; new_rel=${pair##* }
  if [ -d "$HOME/$old_rel" ] && [ ! -e "$HOME/$new_rel" ]; then
    say "  -> migrating ~/$old_rel -> ~/$new_rel"
    run mv "$HOME/$old_rel" "$HOME/$new_rel"
  fi
done

run mkdir -p "$HOME/.local/bin" "$HOME/.config/mono" \
  "$HOME/.local/state/mono/bridge"
run chmod +x "$ROOT/bin/mono" "$ROOT/backend/server.py"
run ln -sfn "$ROOT/bin/mono" "$HOME/.local/bin/mono"
if [ -f "$HOME/.config/mono/config.json" ]; then
  say "  = kept existing $HOME/.config/mono/config.json"
else
  run cp "$ROOT/config.example.json" "$HOME/.config/mono/config.json"
fi
# Where the overlay lives depends on the machine: the Omarchy shell loads
# it as a plugin; everywhere else (macOS, Windows, plain Linux desktops)
# the desktop host runs the same QML under PySide6 instead.
desktop_install() {
  if [ "$DRY" -eq 1 ]; then
    exec python3 "$ROOT/desktop/install_desktop.py" "$@" --dry-run
  fi
  exec python3 "$ROOT/desktop/install_desktop.py" "$@"
}

# zsh/bash login shells read profile files; put the bin dir on PATH once so
# the mono launcher resolves in a fresh terminal (the desktop path execs away
# below, so this must happen before the platform case)
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *)
    if [ "$DRY" -eq 0 ] && ! grep -qsF '.local/bin' "$HOME/.zprofile" 2>/dev/null; then
      printf '\n# mono launcher\nexport PATH="$HOME/.local/bin:$PATH"\n' \
        >> "$HOME/.zprofile"
      say "  + added ~/.local/bin to PATH in ~/.zprofile"
    fi ;;
esac

PLATFORM="${MONO_INSTALL_PLATFORM:-$(uname -s)}"
case "$PLATFORM" in
  Linux)
    if [ ! -d "$HOME/.config/omarchy" ]; then
      say "No Omarchy shell found; installing the desktop overlay instead."
      desktop_install "$@"
    fi
    ;;
  Darwin)
    desktop_install "$@"
    ;;
  *)
    echo "install.sh: $PLATFORM has no shell script; install Python 3.11+" >&2
    echo "then run from this checkout:" >&2
    echo "  python desktop\\install_desktop.py" >&2
    exit 2
    ;;
esac

# Omarchy shell: the overlay is a plugin the shell discovers here.
run mkdir -p "$HOME/.config/omarchy/plugins"
run ln -sfn "$ROOT/plugin/vino.mono" \
  "$HOME/.config/omarchy/plugins/vino.mono"
if command -v tern >/dev/null 2>&1; then
  if [ "$DRY" -eq 1 ]; then
    say "  + tern plugin link $ROOT/tern-plugin"
    say "  + tern plugin reload vino-voice-bridge"
  else
    tern plugin link "$ROOT/tern-plugin" >/dev/null 2>&1 || true
    tern plugin reload vino-voice-bridge >/dev/null 2>&1 || true
  fi
else
  say "  ! shell CLI not on PATH; skipped the shell-bridge plugin link"
fi

if [ "$DRY" -eq 1 ]; then
  say "Dry run complete: no files were changed."
else
  say "Installed."
fi
say "Restart the shell to load Mono: omarchy-restart-shell (or pkill quickshell; Hyprland respawns it)."
say "Open the viewer with Super+Alt+O (or: mono open)."
say "Check everything with: mono doctor"
