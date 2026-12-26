#!/usr/bin/env bash
# Run the backend tests (tests/, pytest) and the linter (ruff). The Postgres tests skip here:
# ./test-postgres.sh runs them.
set -euo pipefail
cd "$(dirname "$0")"
uv run pytest -q
uv run ruff check src tests
