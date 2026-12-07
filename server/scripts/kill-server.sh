#!/usr/bin/env bash
#
# Kill a dangling WebDAQ backend (the Flask/waitress server from main.py).
# Uses the PID file it writes (cache/daq-server.pid), then falls back to
# matching the process command line and the listening port.
#
#   kill-server.sh [port]      the port the server listens on: the argument,
#                              else WEBDAQ_PORT, else 5001
#
# This ends the process: a run in progress is not closed. Prefer
# 'python scripts/standalone.py stop' (or 'Stop server' on the page), which
# asks the server to stop cleanly; this script is for one that no longer answers.
#
set -u

PORT="${1:-${WEBDAQ_PORT:-5001}}"
case "$PORT" in ''|*[!0-9]*) echo "Usage: kill-server.sh [port]" >&2; exit 2 ;; esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # server/
# The installation directory (WEBDAQ_HOME, else server/instance); the old
# location is still looked at for a server started by an earlier version.
PID_FILE="${WEBDAQ_HOME:-$HERE/instance}/daq-server.pid"
[ -f "$PID_FILE" ] || PID_FILE="$HERE/cache/daq-server.pid"

killed=0

# 1) PID file
if [ -f "$PID_FILE" ]; then
    pid="$(cat "$PID_FILE" 2>/dev/null)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        echo "Killing backend PID $pid (from pid file)…"
        kill "$pid" 2>/dev/null
        sleep 1
        kill -0 "$pid" 2>/dev/null && { echo "  still alive — SIGKILL"; kill -9 "$pid" 2>/dev/null; }
        killed=1
    fi
    rm -f "$PID_FILE"
fi

# 2) Fallback: match the command line. Only this checkout's main.py: on a
# computer that does other things too, 'python … main.py' can be anybody's.
if pgrep -f "python.*$HERE/main\.py" >/dev/null 2>&1; then
    echo "Killing leftover 'python … $HERE/main.py' processes…"
    pkill -f "python.*$HERE/main\.py" 2>/dev/null
    sleep 1
    pkill -9 -f "python.*$HERE/main\.py" 2>/dev/null
    killed=1
fi

# 3) Fallback: whatever LISTENS on the server's port
if command -v lsof >/dev/null 2>&1; then
    port_pids="$(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null)"
    if [ -n "$port_pids" ]; then
        echo "Killing process(es) listening on port $PORT: $port_pids"
        kill $port_pids 2>/dev/null; sleep 1; kill -9 $port_pids 2>/dev/null
        killed=1
    fi
fi

[ "$killed" -eq 1 ] && echo "Done." || echo "No WebDAQ backend found running."
