# Worker task scripts

Scheduled tasks on the worker machine (Windows + WSL). Windows Task Scheduler runs, through
`wsl.exe`, the one command `run-task.sh <task-script>`: it sources `deploymentrc.sh` and
`deploymentrc-secrets.sh` and runs the task under `run-logged.sh` (a per-run log, and pruning).
(A systemd timer in WSL wouldn't do: WSL shuts down when nothing's using it.)

Logs: `~/logs/tasks/<task>/`; `tail -f ~/logs/tasks/<task>/latest.log`.

## Set up

1. A gnfj checkout in WSL, with uv (`~/.local/bin/uv`).
2. `local-settings.ps1` here (git-ignored): your WSL user, the checkout's path in WSL, and
   optionally the distro and the Task Scheduler folder (default `\gnfj\`). `settings.ps1` has
   an example.
3. `deploymentrc-secrets.sh` here (git-ignored, `chmod 600`), with literal values:

   ```
   export GNFJ_APP_DATABASE_URL=postgresql://…    # production's: Render's, its external URL
   export GNFJ_FETCH_DATABASE_URL=postgresql://…  # the fetch store, e.g. a Postgres on your NAS
   # the sources' keys, for the worker's fetch rounds (the repo's docs/GUIDE.md, Sources)
   export ADZUNA_APP_ID=… ADZUNA_APP_KEY=… USAJOBS_API_KEY=… USAJOBS_EMAIL=…
   export RELIEFWEB_APPNAME=… TJFG_SESSIONID=…
   ```

4. Register the Windows task, from PowerShell as your own Windows account (it asks for the
   password, and starts the task):
   `powershell -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\<checkout>\worker-task-scripts\register-task-gnfj-worker.ps1`.
   And the prune's, the same with `register-task-gnfj-prune.ps1` (it doesn't start it: it runs at
   its time), and the updates', with `register-task-gnfj-update.ps1` (the same).

## Tasks

| Windows task | Runs | When |
|--------------|------|------|
| `\gnfj\task-gnfj-worker` | `run-task.sh task-gnfj-worker.sh` (`gnfj worker`: its pipeline, fetching → scoring → fitting → saving to production, the stages running concurrently; a fetch round at each of `config.toml`'s `[worker] fetch_times` (local time), a missed one as soon as it's running again, or when Admin's Fetch asks; started again if it exits) | At boot, logged on or not; no time limit |
| `\gnfj\task-gnfj-update` | `run-task.sh task-gnfj-update.sh`: when origin has a newer `release-v*` tag (a deploy's, `deploy/image.sh`: what production runs), the checkout fast-forwarded to it and the worker restarted (`restart-tasks.ps1 task-gnfj-worker`; if Windows can't be reached from WSL, the worker's process stopped, for its task script to start again). Not done, and the run failed, for a checkout with local changes or commits not in the release, or a release that changes a `register-task-*.ps1` (or, after restarting, a worker task registered by an older one): update by hand (below) | Every hour, logged on or not; a missed run as soon as it can; stopped after 15 minutes |
| `\gnfj\task-gnfj-prune` | `run-task.sh task-gnfj-prune.sh` (`gnfj prune`: production's jobs no source has listed for 30 days deleted, except those in someone's My Jobs, with their scores, fits and flags; fetch history older than that, in production and the fetch store; `GNFJ_PRUNE_DAYS` for other than 30) | Daily at 04:00 (local time), logged on or not; a missed run as soon as it can; stopped after 2 hours |

Restarting it (e.g. after `git pull` in the checkout, so it runs the new code): every
`task-gnfj-*` task in the tasks' folder, or only those named: each running one stopped, waited for, and
started again, and the worker started if it isn't running; one the checkout defines (its `register-task-*.ps1`) but that isn't registered yet
is registered and started instead; one whose `register-task-*.ps1` has changed since it was
registered (each puts a fingerprint of itself in its task's description) is registered again
first. Only those ask for the password:
`powershell -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\<checkout>\worker-task-scripts\restart-tasks.ps1`
(`… restart-tasks.ps1 task-gnfj-worker` for one).

By hand: `Start-ScheduledTask -TaskPath '\gnfj\' -TaskName 'task-gnfj-worker'`, or in WSL
`<checkout>/worker-task-scripts/run-task.sh task-gnfj-worker.sh`. Updating the code is
`task-gnfj-update`'s, every hour; by hand (when it says so in its log,
`~/logs/tasks/task-gnfj-update/latest.log`): in the checkout, `git pull` (or `git merge
--ff-only <release tag>`), then `restart-tasks.ps1`: it registers again the tasks that need it.
