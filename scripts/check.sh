#!/usr/bin/env bash
# Code checks: lint (ruff), security lint (bandit), known-vulnerable dependencies (pip-audit, npm audit).
# Exits non-zero if any check fails. Tests are separate: ./scripts/test.sh
set -uo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/ruff ] || { echo "Run ./scripts/install.sh first (it installs the dev tools)." >&2; exit 1; }
failed=0
run() { echo "== $1"; shift; "$@" || failed=1; }
run "ruff (coding standards)" .venv/bin/ruff check backend
run "bandit (security lint)" bash -c "cd backend && ../.venv/bin/bandit -q -c bandit.yaml -r adjudicator"
run "pip-audit (Python dependencies)" .venv/bin/pip-audit -r backend/constraints.txt --progress-spinner off
run "npm audit (dashboard dependencies)" bash -c "cd frontend && npm audit --audit-level=moderate"
[ "$failed" = 0 ] && echo "All checks passed." || echo "Some checks failed." >&2
exit "$failed"
