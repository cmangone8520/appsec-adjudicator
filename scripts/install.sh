#!/usr/bin/env bash
# Installs AppSec Adjudicator: Python environment, backend packages, dashboard packages, and builds the dashboard.
set -euo pipefail
cd "$(dirname "$0")/.."

# ---------- Python 3.11+ ----------
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      PY="$candidate"; break
    fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.11 or later is required (set PYTHON=/path/to/python3)." >&2; exit 1; }
echo "Using $($PY --version)"
command -v git >/dev/null || { echo "git is required to clone repositories." >&2; exit 1; }

# ---------- Backend ----------
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet --prefer-binary -r backend/requirements-dev.txt -c backend/constraints.txt
echo "Backend packages installed in .venv"

# ---------- Settings ----------
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env from .env.example: add your provider credentials there."
fi

# ---------- Dashboard ----------
command -v npm >/dev/null || { echo "Node.js 22.12 or later (with npm) is required to build the dashboard." >&2; exit 1; }
(cd frontend && npm ci --no-audit --no-fund --loglevel=error && npm run build --silent)
echo
echo "Installed. Add credentials to .env, then start AppSec Adjudicator with: ./scripts/start.sh"
