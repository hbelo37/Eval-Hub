#!/usr/bin/env bash
# Start Quality Hub locally: http://localhost:8100
set -euo pipefail
cd "$(dirname "$0")/backend"
PY=${PYTHON:-python3}
if [ ! -d .venv ]; then
  echo "Creating virtual environment…"
  $PY -m venv .venv
fi
source .venv/bin/activate
# prefer ready-made packages: compiling some of them (e.g. cryptography) fails on many Macs
pip install -q --upgrade --prefer-binary pip
pip install -q --prefer-binary -r requirements.txt
PORT=${PORT:-8100}
# An older Quality Hub server still on the port is stopped, so a restart picks up code changes.
# Anything else using the port is left alone.
for pid in $(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true); do
  if ps -o command= -p "$pid" | grep -q "uvicorn app.main:app"; then
    echo "Stopping the Quality Hub server already running on port $PORT (pid $pid)…"
    kill "$pid"
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
  else
    echo "Port $PORT is used by another program (pid $pid). Run with PORT=<other port> ./run.sh" >&2
    exit 1
  fi
done
echo "Quality Hub running at http://localhost:$PORT"
exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT" ${RELOAD:+--reload}
