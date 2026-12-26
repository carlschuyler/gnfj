#!/usr/bin/env bash
# Keeps the worker machine's gnfj checkout at the latest release and the worker running it: meant for a
# scheduled task run every hour (the worker machine's, see README.md); everything goes to the task log.
#
# The latest release is the newest release-v* tag on origin (a deploy's: what production
# runs), so the worker never brings production's tables up to code production isn't running.
# When it's newer than the checkout, the checkout's branch is fast-forwarded to it and the
# worker task restarted (restart-tasks.ps1, through Windows; if that can't be reached, the
# worker's own process is stopped, and its task script starts it again with the new code).
# The prune task takes the new code up at its next run.
#
# Left as it is, exit 1, to be done by hand (README.md, Restarting): a checkout with local
# changes or commits not in the release, and a release that changes how a task is registered
# (a register-task-*.ps1 changed or added). Likewise (after the restart) a worker task
# registered by a register script other than the checkout's.
#
# Runs in the gnfj checkout it's in.
set -euo pipefail

cd "$(dirname "$0")/.."  # the gnfj checkout this is in
here="$PWD/worker-task-scripts"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S')  $*"; }
fail() { say "ERROR: $*; update by hand (worker-task-scripts/README.md)"; exit 1; }

git fetch --quiet --tags origin
release=$(git tag -l 'release-v*' | sort | tail -n 1)  # the names sort by their date
[ -n "$release" ] || fail "no release-v* tag on origin"
target=$(git rev-parse "$release^{commit}")
if [ "$(git rev-parse HEAD)" = "$target" ]; then
  say "up to date: $release"
  exit 0
fi
if git merge-base --is-ancestor "$target" HEAD; then
  say "the checkout ($(git rev-parse --short HEAD)) is past $release: left as it is"
  exit 0
fi
git merge-base --is-ancestor HEAD "$target" ||
  fail "the checkout has commits that aren't in $release"
[ -z "$(git status --porcelain --untracked-files=no)" ] || fail "the checkout has local changes"
registering=$(git diff --name-only HEAD "$target" -- 'worker-task-scripts/register-task-*.ps1')
[ -z "$registering" ] || fail "$release changes task registration (${registering//$'\n'/, })"

say "updating $(git rev-parse --short HEAD) -> $release"
git merge --ff-only --quiet "$target"

say "restarting the worker"
status=127
if command -v powershell.exe >/dev/null; then
  # -NoRegister: no one is here to type the password a registration asks for
  powershell.exe -NoProfile -ExecutionPolicy Bypass \
    -File "$(wslpath -w "$here/restart-tasks.ps1")" -Name task-gnfj-worker -NoRegister &&
    status=0 || status=$?
fi
case $status in
  0) say "done"; exit 0 ;;
  2) fail "restarted, but its task needs registering again (restart-tasks.ps1 says why)" ;;
esac
# Windows not reachable from here: stop the worker's process group (its own: setsid in
# task-gnfj-worker.sh), which that script starts again in GNFJ_WORKER_RESTART_WAIT s
pid=$(pgrep -o -f 'gnfj worker' || true)
[ -n "$pid" ] || fail "couldn't restart the worker task, and no worker is running"
kill -TERM -- "-$(ps -o pgid= -p "$pid" | tr -d ' ')"
say "restarting the worker task failed; stopped its worker process instead (started again" \
    "by its task script; a change to that script itself waits for the task's restart)"
