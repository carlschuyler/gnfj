#!/usr/bin/env bash
# Try the guest sign-up locally: runs the development server (./run-dev.sh) with guest access
# on, waits until it answers, then says what to open. Ctrl+C stops it all.
#   GNFJ_PORT  the port (default 8002)
# Guest access needs GNFJ_GUEST_KEY and GNFJ_GUEST_RETURN_URL; those not set are set here, for
# this run (the key to "local-guest-key", so another link can be made from another shell).
# The guest's account goes into the app's database GNFJ_APP_DATABASE_URL names, and this server scores the
# rest of its jobs in the background, as the fetching machine does for production.
set -euo pipefail
cd "$(dirname "$0")"
port="${GNFJ_PORT:-8002}"
base="http://localhost:$port"
export GNFJ_GUEST_KEY="${GNFJ_GUEST_KEY:-local-guest-key}"
export GNFJ_GUEST_RETURN_URL="${GNFJ_GUEST_RETURN_URL:-$base/login}"

./run-dev.sh --port "$port" &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT

echo "Starting the server at $base…"
for _ in $(seq 120); do
  curl -s -o /dev/null "$base/login" && break
  kill -0 "$server" 2>/dev/null || { echo "The server stopped; see above." >&2; exit 1; }
  sleep 1
done
curl -s -o /dev/null "$base/login" || { echo "The server didn't answer at $base." >&2; exit 1; }

link=$(./gnfj guest-link --base "$base" --minutes 30)
cat <<EOF

Guest access is on. Open this link in a private window (so you aren't signed in already):

  $link

It's good once, for 30 minutes. For another, from another shell in this folder:

  GNFJ_GUEST_KEY='$GNFJ_GUEST_KEY' ./gnfj guest-link --base $base

Ctrl+C here stops the server.

EOF
wait "$server"
