#!/usr/bin/env bash
# gnfj's prune, once: `./gnfj prune` deletes from production's database (GNFJ_APP_DATABASE_URL)
# the jobs no source has listed for 30 days, except those in someone's My Jobs, with their
# scores, fits and flags; and from it and the fetch store (GNFJ_FETCH_DATABASE_URL) fetch history
# older than that (search hits, stage times, fetch rounds, request counts). Meant for a
# scheduled task run daily (the worker machine's, see README.md); everything goes to the terminal / task log.
#
# Days other than 30: GNFJ_PRUNE_DAYS.
#
# Runs in the gnfj checkout it's in.
set -euo pipefail

for var in GNFJ_APP_DATABASE_URL GNFJ_FETCH_DATABASE_URL; do
  if [ -z "${!var:-}" ]; then
    echo "$(basename "$0") [ERROR] Must set $var (in deploymentrc-secrets.sh)" >&2
    exit 1
  fi
done

cd "$(dirname "$0")/.."  # the gnfj checkout this is in
export PATH="$HOME/.local/bin:$PATH"

exec ./gnfj prune ${GNFJ_PRUNE_DAYS:+--days "$GNFJ_PRUNE_DAYS"}
