#!/usr/bin/env bash
# Universal POSIX / Git Bash / MSYS2 / WSL wrapper for landscape-cad-psd.
set -euo pipefail
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_ROOT="$(dirname "$SCRIPTS_DIR")"
PROJECT_ROOT="$(dirname "$SKILL_ROOT")"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

PYTHON_BIN=""
for candidate in \
  "$SKILL_ROOT/.venv/Scripts/python.exe" \
  "$SKILL_ROOT/.venv/bin/python" \
  "$PROJECT_ROOT/.venv/Scripts/python.exe" \
  "$PROJECT_ROOT/.venv/bin/python" python3 python; do
  if "$candidate" -E -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done
if [ -z "$PYTHON_BIN" ]; then
  printf '%s\n' 'No usable Python 3.11+ interpreter found for the landscape skill.' >&2
  exit 1
fi
exec "$PYTHON_BIN" "$SCRIPTS_DIR/landscape_cli.py" "$@"
