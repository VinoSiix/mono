#!/bin/sh
# Mono one-line installer - served at /install.sh on the landing page:
#   curl -fsSL https://monooverlay.vercel.app/install.sh | sh
# Downloads Mono to ~/.mono-src (updating it on re-run), then runs its
# install.sh. git is not required: without it the installer downloads the
# source tarball from GitHub instead of cloning. On desktop platforms the
# installer ends by launching the orb, so this one command ends with Mono
# on screen.
#
#   MONO_SRC=/path     install somewhere other than ~/.mono-src
#   MONO_REF=v1.0.1    install a tag or branch (default: master)
set -eu

REPO="VinoSiix/mono"
REPO_URL="${MONO_REPO_URL:-https://github.com/$REPO.git}"
REF="${MONO_REF:-master}"
SRC="${MONO_SRC:-$HOME/.mono-src}"

have() { command -v "$1" >/dev/null 2>&1; }

fetch() { # <url> <dest>
  if have curl; then
    curl -fsSL "$1" -o "$2"
  elif have wget; then
    wget -qO "$2" "$1"
  else
    echo "mono: curl or wget is required to download Mono" >&2
    exit 1
  fi
}

download_tarball() { # replaces $SRC with the current $REF
  have tar || { echo "mono: tar is required to unpack Mono" >&2; exit 1; }
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/mono-install.XXXXXX")"
  trap 'rm -rf "$tmp"' EXIT INT TERM
  case "$REF" in
    v[0-9]*) url="https://github.com/$REPO/archive/refs/tags/$REF.tar.gz" ;;
    *) url="https://github.com/$REPO/archive/refs/heads/$REF.tar.gz" ;;
  esac
  echo "mono: downloading $url"
  fetch "$url" "$tmp/mono.tar.gz"
  mkdir -p "$tmp/src"
  tar -xzf "$tmp/mono.tar.gz" -C "$tmp/src" --strip-components 1
  [ -f "$tmp/src/install.sh" ] || { echo "mono: download did not contain install.sh" >&2; exit 1; }
  if [ -e "$SRC" ]; then
    rm -rf "$SRC.old"
    mv "$SRC" "$SRC.old"
  fi
  mkdir -p "$(dirname "$SRC")"
  mv "$tmp/src" "$SRC"
  rm -rf "$SRC.old"
  rm -rf "$tmp"
  trap - EXIT INT TERM
}

if [ -d "$SRC/.git" ] && have git; then
  echo "mono: updating $SRC"
  if [ "$REF" = "master" ]; then
    git -C "$SRC" pull --ff-only --quiet
  else
    git -C "$SRC" fetch --quiet --depth 1 origin "$REF"
    git -C "$SRC" checkout --quiet FETCH_HEAD
  fi
elif [ -e "$SRC" ] && [ ! -f "$SRC/install.sh" ]; then
  echo "mono: $SRC exists but is not a Mono checkout; move it or set MONO_SRC" >&2
  exit 1
elif have git && [ ! -e "$SRC" ]; then
  echo "mono: downloading $REPO_URL"
  if [ "$REF" = "master" ]; then
    git clone --depth 1 "$REPO_URL" "$SRC"
  else
    git clone --depth 1 --branch "$REF" "$REPO_URL" "$SRC"
  fi
else
  # No git (common on a fresh Mac), or a previous tarball install to refresh.
  download_tarball
fi

# stdin is the piped script when run as "curl ... | sh": keep the installer
# from reading it.
if have bash; then
  bash "$SRC/install.sh" </dev/null
else
  sh "$SRC/install.sh" </dev/null
fi
