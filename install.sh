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
    (e.g. ~/.config/omarchy/plugins/vinosiix.mono)
  - links the shell-bridge plugin (tern-plugin/) as mono-bridge
    when that shell's CLI is on PATH
  - moves installs of the old plugin names (vino.mono, vino-voice-bridge)
    over to the new names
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
# Migration from the old plugin names (vino.mono / vino-voice-bridge).
# Only links and copies that belong to Mono are touched; user state lives in
# ~/.config/mono and ~/.local/state/mono, which are not keyed by plugin id.
OLD_PLUGIN_ID="vino.mono"
PLUGIN_ID="vinosiix.mono"
OLD_BRIDGE_ID="vino-voice-bridge"
BRIDGE_ID="mono-bridge"
OMARCHY_PLUGINS="$HOME/.config/omarchy/plugins"
SHELL_JSON="$HOME/.config/omarchy/shell.json"

# True when $1 is a symlink into a Mono checkout's plugin dir, or a copied
# plugin folder whose manifest carries a Mono plugin id.
mono_plugin_entry() {
  entry="$1"
  if [ -L "$entry" ]; then
    case "$(readlink "$entry")" in
      */plugin/vino.mono|*/plugin/vino.mono/|*/plugin/vinosiix.mono|*/plugin/vinosiix.mono/) return 0 ;;
    esac
    return 1
  fi
  [ -f "$entry/manifest.json" ] || return 1
  grep -Eq '"id"[[:space:]]*:[[:space:]]*"(vino\.mono|vinosiix\.mono)"' "$entry/manifest.json"
}

migrate_omarchy_plugin() {
  old="$OMARCHY_PLUGINS/$OLD_PLUGIN_ID"
  if [ ! -L "$old" ] && [ ! -e "$old" ]; then
    return 0
  fi
  if ! mono_plugin_entry "$old"; then
    say "  ! $old is not a Mono link; left it alone"
    return 0
  fi
  # A third-party overlay is on when shell.json lists it in plugins[].
  was_enabled=""
  if command -v omarchy >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
    was_enabled="$(omarchy plugin list --json 2>/dev/null \
      | jq -r --arg id "$OLD_PLUGIN_ID" '.[] | select(.id==$id) | .enabled' 2>/dev/null || true)"
  fi
  if [ -z "$was_enabled" ] && [ -f "$SHELL_JSON" ] && command -v jq >/dev/null 2>&1; then
    was_enabled="$(jq -r --arg id "$OLD_PLUGIN_ID" \
      'if any(.plugins[]?; .id == $id) then "true" else "false" end' "$SHELL_JSON" 2>/dev/null || true)"
  fi
  say "  -> migrating old plugin $old to $PLUGIN_ID"
  if [ -L "$old" ] || [ -f "$old" ]; then
    run rm -f "$old"
  else
    run rm -rf "$old"
  fi
  # Carry the enabled/disabled choice over to the new id and drop the old id,
  # so the shell never loads two orbs or loses a hidden one.
  if [ -f "$SHELL_JSON" ] && command -v jq >/dev/null 2>&1; then
    if jq -e --arg old "$OLD_PLUGIN_ID" \
      'any(.plugins[]?; .id == $old) or any(.disabledPlugins[]?; . == $old)' \
      "$SHELL_JSON" >/dev/null 2>&1; then
      say "  -> updating plugin ids in $SHELL_JSON"
      if [ "$DRY" -eq 0 ]; then
        tmp="$SHELL_JSON.mono-migrate"
        if jq --arg old "$OLD_PLUGIN_ID" --arg new "$PLUGIN_ID" '
          (if any(.plugins[]?; .id == $old) and (any(.plugins[]?; .id == $new) | not)
             then .plugins += [{id: $new}] else . end)
          | (if (.plugins | type) == "array" then .plugins |= map(select(.id != $old)) else . end)
          | (if (.disabledPlugins | type) == "array"
               then .disabledPlugins |= map(if . == $old then $new else . end) | .disabledPlugins |= unique
               else . end)
        ' "$SHELL_JSON" > "$tmp" && mv "$tmp" "$SHELL_JSON"; then
          :
        else
          rm -f "$tmp"
          say "  ! could not update shell.json; run: omarchy plugin enable $PLUGIN_ID"
        fi
      fi
    fi
  elif [ "$was_enabled" = "true" ] && command -v omarchy >/dev/null 2>&1; then
    if [ "$DRY" -eq 1 ]; then
      say "  + omarchy plugin enable $PLUGIN_ID"
    else
      omarchy plugin enable "$PLUGIN_ID" >/dev/null 2>&1 || true
    fi
  fi
  if command -v omarchy >/dev/null 2>&1; then
    if [ "$DRY" -eq 1 ]; then
      say "  + omarchy plugin disable $OLD_PLUGIN_ID"
    else
      omarchy plugin disable "$OLD_PLUGIN_ID" >/dev/null 2>&1 || true
    fi
  fi
}

tern_plugins_dir() {
  if [ -n "${TERN_CONFIG_DIR:-}" ]; then
    printf '%s\n' "$TERN_CONFIG_DIR/plugins"
    return
  fi
  if command -v tern >/dev/null 2>&1; then
    dir="$(tern plugin dir 2>/dev/null | head -n 1 || true)"
    case "$dir" in /*) printf '%s\n' "$dir"; return ;; esac
  fi
  case "$(uname -s)" in
    Darwin) printf '%s\n' "$HOME/Library/Application Support/Tern/plugins" ;;
    *) printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/tern/plugins" ;;
  esac
}

migrate_bridge_link() {
  dir="$(tern_plugins_dir)"
  old_path="$dir/$OLD_BRIDGE_ID.path"
  old_dir="$dir/$OLD_BRIDGE_ID"
  found=0
  copy=0
  if [ -f "$old_path" ]; then
    target="$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$old_path" 2>/dev/null || true)"
    case "$target" in
      */tern-plugin|*/tern-plugin/) found=1 ;;
      *) say "  ! $old_path does not point at Mono's tern-plugin; left it alone" ;;
    esac
  fi
  if [ -d "$old_dir" ] && [ -f "$old_dir/plugin.toml" ] \
     && grep -Eq '^id[[:space:]]*=[[:space:]]*"(vino-voice-bridge|mono-bridge)"' "$old_dir/plugin.toml"; then
    found=1
    copy=1
  fi
  [ "$found" -eq 1 ] || return 0
  say "  -> migrating old shell-bridge link $OLD_BRIDGE_ID to $BRIDGE_ID"
  [ -f "$old_path" ] && run rm -f "$old_path"
  [ "$copy" -eq 1 ] && run rm -rf "$old_dir"
  if command -v tern >/dev/null 2>&1; then
    if [ "$DRY" -eq 1 ]; then
      say "  + tern plugin unlink $OLD_BRIDGE_ID"
    else
      tern plugin unlink "$OLD_BRIDGE_ID" >/dev/null 2>&1 || true
    fi
  fi
}

migrate_omarchy_plugin
migrate_bridge_link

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
run mkdir -p "$OMARCHY_PLUGINS"
run ln -sfn "$ROOT/plugin/vinosiix.mono" \
  "$OMARCHY_PLUGINS/$PLUGIN_ID"
if command -v tern >/dev/null 2>&1; then
  if [ "$DRY" -eq 1 ]; then
    say "  + tern plugin link $ROOT/tern-plugin"
    say "  + tern plugin reload $BRIDGE_ID"
  else
    tern plugin link "$ROOT/tern-plugin" >/dev/null 2>&1 || true
    tern plugin reload "$BRIDGE_ID" >/dev/null 2>&1 || true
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
