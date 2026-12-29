#!/usr/bin/env bash
# Fast local verification for Mono: unit tests + backend health + UI check.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ -n "${MONO_PY311:-}" ]; then
  PY311="$MONO_PY311"
elif [ -x "$HOME/.local/share/mise/installs/python/3.13/bin/python3" ]; then
  PY311="$HOME/.local/share/mise/installs/python/3.13/bin/python3"
else
  PY311="$(command -v python3 || true)"
fi
FAIL=0
BACKEND="${MONO_BACKEND:-http://127.0.0.1:4182}"

echo "== unit tests"
/usr/bin/python3 -m unittest discover -s "$ROOT/tests" -p 'test_*.py' 2>&1 | tail -5 || FAIL=1

echo "== backend health"
HEALTH="$(curl -fsS --max-time 2 "$BACKEND/api/health" 2>/dev/null || true)"
if [ -z "$HEALTH" ]; then
  echo "backend not running; starting"
  "$ROOT/bin/mono" start >/dev/null 2>&1 || true
  sleep 1.5
  HEALTH="$(curl -fsS --max-time 2 "$BACKEND/api/health" 2>/dev/null || true)"
fi
if [ -z "$HEALTH" ]; then
  echo "FAIL: backend health unreachable"
  FAIL=1
else
  echo "$HEALTH"
fi

echo "== UI check (Playwright, headless)"
if [ -x "$PY311" ]; then
  "$PY311" "$ROOT/tests/ui_check.py" --out "${MONO_SHOTS:-$ROOT/tests/shots/check}" --sizes 2>&1 | tail -12 || FAIL=1
else
  echo "SKIP: no Playwright python at $PY311"
fi

echo "== target picker check (Playwright, headless)"
if [ -x "$PY311" ]; then
  "$PY311" "$ROOT/tests/picker_check.py" --out "${MONO_SHOTS:-$ROOT/tests/shots/check}" 2>&1 | tail -6 || FAIL=1
else
  echo "SKIP: no Playwright python at $PY311"
fi

echo "== HUD state matrix check (Playwright, headless)"
if [ -x "$PY311" ]; then
  "$PY311" "$ROOT/tests/states_check.py" --out "${MONO_SHOTS:-$ROOT/tests/shots/check}" 2>&1 | tail -6 || FAIL=1
else
  echo "SKIP: no Playwright python at $PY311"
fi

 echo "== live UI reload check (Playwright, headless)"
 if [ -x "$PY311" ]; then
   "$PY311" "$ROOT/tests/ui_reload_check.py" 2>&1 | tail -6 || FAIL=1
 else
   echo "SKIP: no Playwright python at $PY311"
 fi

echo "== live site auto-refresh check (Playwright, headless)"
if [ -x "$PY311" ]; then
  "$PY311" "$ROOT/tests/site_refresh_check.py" --out "${MONO_SHOTS:-$ROOT/tests/shots/check}" 2>&1 | tail -6 || FAIL=1
else
  echo "SKIP: no Playwright python at $PY311"
fi

echo "== HUD recent-changes panel check (Playwright, headless)"
if [ -x "$PY311" ]; then
  "$PY311" "$ROOT/tests/history_check.py" --out "${MONO_SHOTS:-$ROOT/tests/shots/check}" 2>&1 | tail -6 || FAIL=1
else
  echo "SKIP: no Playwright python at $PY311"
fi

if [ "$FAIL" -eq 0 ]; then echo "CHECK OK"; else echo "CHECK FAILED"; fi
exit "$FAIL"
