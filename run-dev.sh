#!/usr/bin/env bash
# Run the web UI for development at http://127.0.0.1:8002/ (arguments go to `gnfj serve`, e.g.
# --port 9000): bundles the pages' scripts (esbuild) and again on every change, type-checks
# them as they change (tsc, errors in this terminal), and serves with --reload (the server
# restarts when a .py file changes; open pages reload themselves, also after a template or
# script change). Uses the app's database GNFJ_APP_DATABASE_URL names (else config's SQLite
# file), an environment of its own: not production's databases.
# Needs uv and Node.js/npm.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v npm >/dev/null 2>&1; then
    echo "run-dev.sh: needs Node.js and npm, for the TypeScript compiler" >&2
    exit 1
fi
[ -d node_modules ] || npm install

# Both watchers run until this script ends, the server with them (kill 0: this process group).
trap 'trap - EXIT; kill 0' EXIT
npm run --silent watch &
npx tsc --watch --preserveWatchOutput &

./gnfj serve --reload "$@"
