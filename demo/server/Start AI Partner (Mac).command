#!/bin/bash
# STS2 co-op demo: the AI Partner client on its own (macOS: double-click; Linux: ./start_ai_partner.sh).
# Only needed when the server was started with --no-agent-client; otherwise the server starts the AI Partner by itself.
cd "$(dirname "$0")" || exit 1
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
VENV="$PWD/.venv"

if [ ! -f "$VENV/installed.ok" ]; then
  echo "First run: setting up a private Python environment in this folder (about a 20 MB download, one time only)."
  echo "Nothing is installed outside this folder. Delete the folder to remove everything."
  echo
  PY=""
  for cand in ${PYTHON:-} python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      PY="$cand"; break
    fi
  done
  if [ -z "$PY" ]; then
    echo "Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/ and run this again."
    read -r -p "Press Enter to close." _; exit 1
  fi
  rm -rf "$VENV"
  if ! "$PY" -m venv "$VENV" || ! "$VENV/bin/python" -m pip install --quiet -r requirements.txt; then
    echo; echo "Setup didn't finish. Check the internet connection and run this again."
    rm -rf "$VENV"; read -r -p "Press Enter to close." _; exit 1
  fi
  echo ok > "$VENV/installed.ok"
  echo "Setup done."; echo
fi

if [ $# -gt 0 ]; then
  exec "$VENV/bin/python" agent_client.py "$@"
fi
read -r -p "Server address (the server window shows it) [127.0.0.1]: " HOST
read -r -p "Port [8765]: " PORT
read -r -p "Room code: " ROOM
"$VENV/bin/python" agent_client.py --host "${HOST:-127.0.0.1}" --port "${PORT:-8765}" --room "$ROOM"
