#!/bin/sh
# Mono one-line installer - served at /install.sh on the landing page:
#   curl -fsSL https://monooverlay.vercel.app/install.sh | sh
# Downloads the Mono checkout to ~/.mono-src (updating it on re-run), then
# runs its install.sh. On desktop platforms that installer ends by launching
# the orb, so this one command ends with Mono on screen.
set -eu

REPO_URL="${MONO_REPO_URL:-https://github.com/VinoSiix/mono.git}"
SRC="${MONO_SRC:-$HOME/.mono-src}"

if [ -d "$SRC/.git" ]; then
  echo "mono: updating $SRC"
  git -C "$SRC" pull --ff-only --quiet
elif [ -e "$SRC" ]; then
  echo "mono: $SRC exists but is not a Mono checkout; move it or set MONO_SRC" >&2
  exit 1
else
  echo "mono: downloading $REPO_URL"
  git clone --depth 1 "$REPO_URL" "$SRC"
fi

if command -v bash >/dev/null 2>&1; then
  exec bash "$SRC/install.sh"
else
  exec sh "$SRC/install.sh"
fi
