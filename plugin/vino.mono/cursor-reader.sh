#!/bin/sh
# Mono's cursor reader (launched by Mono.qml's cursorProc).
#
# Prints "x, y" to stdout only when the cursor moved; Mono.qml splits those
# lines and feeds the eye gaze. Talks to Hyprland's command socket directly.
#
# The C helper next to this script is compiled once into
# ~/.local/state/mono/cursor-reader and exec'd (0.10% CPU, 2 MB RSS).
# Without a C compiler, the python fallback below does the same job (0.23%
# CPU, 12 MB RSS). Both exit when their parent (quickshell) dies.

dir=$(dirname "$0")
state="${XDG_STATE_HOME:-$HOME/.local/state}/mono"
bin="$state/cursor-reader"
src="$dir/cursor-reader.c"

if [ -f "$src" ] && { [ ! -x "$bin" ] || [ "$src" -nt "$bin" ]; }; then
  mkdir -p "$state" 2>/dev/null
  for cc in cc gcc clang; do
    command -v "$cc" >/dev/null 2>&1 || continue
    if "$cc" -O2 -o "$bin.$$" "$src" 2>/dev/null; then
      mv -f "$bin.$$" "$bin"
      break
    fi
    rm -f "$bin.$$"
  done
fi

if [ -x "$bin" ]; then
  exec "$bin"
fi

# python fallback (needs python3 on PATH; /usr/bin/python3 when it is)
py=$(command -v python3 2>/dev/null || echo /usr/bin/python3)
exec "$py" -u - <<'PY'
import glob, os, socket, sys, time

def paths():
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    rt = os.environ.get("XDG_RUNTIME_DIR") or ("/run/user/%d" % os.getuid())
    out = []
    if sig:
        out += [rt + "/hypr/" + sig + "/.socket.sock",
                "/tmp/hypr/" + sig + "/.socket.sock"]
    return out, rt

P, RT = paths()
ppid, last = os.getppid(), ""
while os.getppid() == ppid:
    line = ""
    for p in P:
        if not os.path.exists(p):
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect(p)
                s.sendall(b"cursorpos")
                line = s.recv(128).decode("utf-8", "replace").strip()
            break
        except OSError:
            pass
    if not line:
        P, RT = paths()
        P = P + sorted(glob.glob(RT + "/hypr/*/.socket.sock"),
                       key=os.path.getmtime, reverse=True)
        time.sleep(0.2)
        continue
    if line != last:
        last = line
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    time.sleep(0.04)
PY
