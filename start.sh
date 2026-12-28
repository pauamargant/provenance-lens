#!/bin/bash
# Start Provenance Lens on 127.0.0.1 (port 8765 or next free), wait for it,
# open the browser. Ctrl+C stops the server cleanly.
set -u
cd "$(dirname "$0")"
PY="$HOME/mesmer/venv/bin/python"
export HF_HUB_OFFLINE=1

PORT=$("$PY" - <<'PYEOF'
import socket
for port in range(8765, 8785):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # SO_REUSEADDR: a recently-closed previous run leaves 8765 in
        # TIME_WAIT; without this the picker wrongly skips to 8766 and
        # existing tabs/bookmarks for 8765 break.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port)); s.close(); print(port); break
    except OSError:
        s.close()
PYEOF
)
if [ -z "$PORT" ]; then echo "No free port in 8765-8784 on 127.0.0.1" >&2; exit 1; fi

"$PY" -m uvicorn app:app --host 127.0.0.1 --port "$PORT" --no-access-log &
SERVER_PID=$!
trap 'kill -INT "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; exit 0' INT TERM

URL="http://127.0.0.1:$PORT"
echo "Starting Provenance Lens at $URL (Ctrl+C to stop)…"
READY=0
for _ in $(seq 1 120); do
  if "$PY" -c "import urllib.request,sys; urllib.request.urlopen('$URL/healthz', timeout=2)" 2>/dev/null; then READY=1; break; fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then echo "Server exited early." >&2; exit 1; fi
  sleep 0.5
done
if [ "$READY" != "1" ]; then echo "Server did not become ready in time." >&2; kill -INT "$SERVER_PID" 2>/dev/null; exit 1; fi
# Trigger model load so the page is ready when it opens
"$PY" -c "import urllib.request; urllib.request.urlopen('$URL/api/status', timeout=2)" 2>/dev/null || true
open "$URL" 2>/dev/null || echo "Open $URL in your browser."
wait "$SERVER_PID"
