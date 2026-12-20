#!/bin/sh
cd "$(dirname "$0")/python" || exit 1
PY=$(command -v python3 || command -v python)
exec "$PY" app.py "$@"
