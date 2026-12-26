#!/usr/bin/env bash
# Smoke-test the working tree's image without deploying it: builds it, runs it on a scratch
# SQLite database (named outright: the image never falls back to one) with a throwaway user,
# signs in and checks that every page answers. The
# container is on an internal network, so it can't reach the internet. Needs Docker.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE=gnfj-smoke
run=gnfj-smoke-$$
jar=$(mktemp)
cleanup() {
  docker rm -f "$run" >/dev/null 2>&1 || true
  rm -f "$jar"
}
trap cleanup EXIT

docker build --quiet -t "$IMAGE" . >/dev/null
docker run -d --name "$run" -p 127.0.0.1::8000 \
  -e GNFJ_APP_DATABASE_URL=/home/appuser/smoke.db "$IMAGE" >/dev/null
port=$(docker port "$run" 8000/tcp | head -1 | sed 's/.*://')
base="http://127.0.0.1:$port"
up=false
for _ in $(seq 30); do
  curl -sf -o /dev/null "$base/login" && { up=true; break; }
  sleep 1
done
if [ "$up" != true ]; then
  echo "smoke-local.sh: the app didn't start; its log:" >&2
  docker logs "$run" >&2 || true
  exit 1
fi

password=$(openssl rand -hex 16)
docker exec "$run" python -c '
import sys
from gnfj import accounts, config
from gnfj.db import DB
DB(config.load().database).save_user("smoke", accounts.hash_password(sys.argv[1]))' "$password"

fail=0
check() {  # check PATH EXPECTED-STATUS
  local got
  got=$(curl -s -o /dev/null -w '%{http_code}' -b "$jar" "$base$1")
  if [ "$got" = "$2" ]; then echo "ok   $1 $got"; else echo "FAIL $1 $got (expected $2)"; fail=1; fi
}
check / 303  # signed out: to the sign-in page
curl -s -o /dev/null -c "$jar" --data-urlencode email=smoke --data-urlencode "password=$password" "$base/login"
# The job list's script and htmx, by the names the page gives them (built: named by content)
page=$(curl -s -b "$jar" "$base/")
filters=$(grep -o '/ui/dist/filters[^"]*\.js' <<<"$page" | head -1)
htmx=$(grep -o '/ui/dist/htmx[^"]*\.js' <<<"$page" | head -1)
for path in / /jobs /companies /sources /preferences /admin /about /howto/import \
            "${filters:-/ui/dist/filters.js}" "${htmx:-/ui/dist/htmx.js}" /ui/static/hide.png \
            /userscripts/gnfj-import.user.js; do
  check "$path" 200
done
exit "$fail"
