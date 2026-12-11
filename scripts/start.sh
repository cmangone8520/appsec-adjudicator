#!/usr/bin/env bash
# Starts AppSec Adjudicator at http://localhost:5230 (or PORT from .env).
set -euo pipefail
cd "$(dirname "$0")/../backend"
[ -x ../.venv/bin/python ] || { echo "Run ./scripts/install.sh first." >&2; exit 1; }
[ -f ../frontend/dist/index.html ] || echo "Note: the dashboard isn't built yet; run ./scripts/build.sh" >&2
exec ../.venv/bin/python -u -m adjudicator
