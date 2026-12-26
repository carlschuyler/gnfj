#!/usr/bin/env bash
# gnfj's worker, kept running: `./gnfj worker` (it serves production's scoring requests, and
# runs a fetch round at each of config.toml's [worker] fetch_times, a missed one as soon as
# it's running again), started again (after GNFJ_WORKER_RESTART_WAIT s, default 60) whenever
# it exits. Meant for a scheduled task started at boot (the worker machine's, see README.md); everything
# goes to the terminal / task log.
#
# Stopping: a TERM, INT or HUP (HUP is what WSL sends when wsl.exe goes: the Windows task ended,
# or Windows shutting down) is passed on as TERM to its process group; then this stops, without
# starting it again. A request it was working on stays, and is done when it starts again; what
# a fetch round saved is kept.
#
# Its fetch store (fetch state, jobs fetched and not yet saved) is GNFJ_FETCH_DATABASE_URL;
# it saves jobs, facts and fits to the app's database, GNFJ_APP_DATABASE_URL (production's):
# both from deploymentrc-secrets.sh, with the sources' keys. Like
# every gnfj command, it brings each database's tables up to the checkout's code when it
# connects: deploy production first.
#
# Runs in the gnfj checkout it's in, with its config.toml.
set -uo pipefail

for var in GNFJ_APP_DATABASE_URL GNFJ_FETCH_DATABASE_URL; do
  if [ -z "${!var:-}" ]; then
    echo "$(basename "$0") [ERROR] Must set $var (in deploymentrc-secrets.sh)" >&2
    exit 1
  fi
done

cd "$(dirname "$0")/.." || exit 1  # the gnfj checkout this is in
export PATH="$HOME/.local/bin:$PATH"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S')  $*"; }

child=""
stopping=false
# The stop is passed on before anything is said: on a hangup the log's tee (run-logged.sh) is
# gone too, and writing to it then would fail. SIGPIPE is ignored so that a failed write is only
# an error, never this's end.
trap '' PIPE
stop() {
  stopping=true
  if [ -n "$child" ]; then
    kill -TERM -- "-$child" 2>/dev/null
  fi
  say "=== $1: stopping the worker"
}
for sig in TERM INT HUP; do
  # shellcheck disable=SC2064  # the signal's name now, for stop to say
  trap "stop $sig" "$sig"
done

while true; do
  say "=== worker starting"
  # Its own process group (setsid), so a stop reaches uv and the Python under it.
  setsid ./gnfj worker &
  child=$!
  status=0
  wait "$child" || status=$?
  while kill -0 "$child" 2>/dev/null; do  # a signal ends `wait` early: wait for it to end
    wait "$child" || status=$?
  done
  child=""
  if $stopping; then
    say "=== worker stopped (exit $status)"
    exit 0
  fi
  say "=== worker exited (exit $status); starting it again in ${GNFJ_WORKER_RESTART_WAIT:-60}s"
  sleep "${GNFJ_WORKER_RESTART_WAIT:-60}" &
  wait $! || true
  if $stopping; then
    exit 0
  fi
done
