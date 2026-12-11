#!/usr/bin/env bash
# Runs every test: backend (pytest, with mock models and local fake provider servers) and dashboard (Vitest).
# No test calls a real model or spends API credit.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "== Backend =="
(cd backend && ../.venv/bin/python -m pytest -q)
echo "== Dashboard =="
(cd frontend && npx vitest run)
