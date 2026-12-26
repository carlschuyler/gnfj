# Restarts gnfj's background tasks on the worker machine: every Windows Task Scheduler task in
# $TaskFolder (settings.ps1) whose
# name starts task-gnfj- (the worker, and any added later), or only those named.
# Each running is stopped (which hangs up its WSL side, so it finishes cleanly), waited for until
# it's no longer running, then started again. One that isn't running is started only if it's
# kept running (started at boot: the worker); one that runs at set times is left for its next
# time. One this checkout defines (register-<task>.ps1 here) that isn't registered
# yet is registered and started instead; one whose register script has changed since it was
# registered (the fingerprint the script puts in the task's description) is registered again
# first. Registering asks for the account's password, so only those ask. -NoRegister (for a
# run with no one to type it: task-gnfj-update.sh) only says which need it. E.g. after
# `git pull` in the checkout, so they run the new code. Run from PowerShell as your own Windows
# account:
#
#   powershell -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\<checkout>\worker-task-scripts\restart-tasks.ps1
#   ... restart-tasks.ps1 task-gnfj-worker      # only that one (several: comma-separated)

param(
    [string[]]$Name = @(),           # task names; none: every one of this app's
    [string]$TaskPath = '',          # default: settings.ps1's $TaskFolder
    [int]$TimeoutSeconds = 120,      # how long to wait for one to stop
    [switch]$NoRegister              # don't register any (it asks for the password): say which
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'settings.ps1')
if (-not $TaskPath) { $TaskPath = $TaskFolder }

$prefix = 'task-gnfj-'  # this app's tasks
# This app's tasks: those registered, and those this checkout defines (a register-<task>.ps1
# beside this script) but that aren't registered yet, e.g. one new in the code just pulled.
$registered = @(Get-ScheduledTask -TaskPath $TaskPath -ErrorAction SilentlyContinue |
    Where-Object { $_.TaskName -like "$prefix*" } | ForEach-Object { $_.TaskName })
$defined = @(Get-ChildItem -Path $PSScriptRoot -Filter "register-$prefix*.ps1" |
    ForEach-Object { $_.BaseName -replace '^register-', '' })
$names = @($registered + $defined | Sort-Object -Unique)
if ($Name.Count -gt 0) {
    $missing = $Name | Where-Object { $_ -notin $names }
    if ($missing) { throw "No such $prefix* task in ${TaskPath} or this checkout: $($missing -join ', ')" }
    $names = @($names | Where-Object { $_ -in $Name })
}
if ($names.Count -eq 0) { throw "No $prefix* tasks in $TaskPath or this checkout" }

$unregistered = @()
foreach ($n in $names) {
    $label = "$TaskPath$n"
    $script = Join-Path $PSScriptRoot "register-$n.ps1"
    if ($n -notin $registered) {
        # Not registered yet: its register script registers it and starts it (asks for the password).
        if ($NoRegister) { $unregistered += "$label (new)"; continue }
        Write-Host "Registering $label (new)"
        & $script
        continue
    }
    $task = Get-ScheduledTask -TaskPath $TaskPath -TaskName $n
    if ((Test-Path $script) -and
            ("$($task.Description)" -notlike "*$((Get-FileHash -Algorithm SHA256 $script).Hash)")) {
        # Its register script changed since (or it was registered before they said): again
        if ($NoRegister) {
            $unregistered += "$label (its register script changed)"
        } else {
            Write-Host "Registering $label again (its register script changed)"
            & $script
            $task = Get-ScheduledTask -TaskPath $TaskPath -TaskName $n
        }
    }
    $keptRunning = @($task.Triggers | Where-Object {
        $_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' }).Count -gt 0
    $wasRunning = $task.State -eq 'Running'
    if (-not $wasRunning -and -not $keptRunning) {
        Write-Host "Left     $label (not running; it runs at its set times)"
        continue
    }
    if ($wasRunning) {
        Write-Host "Stopping $label"
        Stop-ScheduledTask -TaskPath $TaskPath -TaskName $n
        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        while ((Get-ScheduledTask -TaskPath $TaskPath -TaskName $n).State -eq 'Running') {
            if ((Get-Date) -gt $deadline) { throw "$label still running after ${TimeoutSeconds}s" }
            Start-Sleep -Seconds 1
        }
    }
    Start-ScheduledTask -TaskPath $TaskPath -TaskName $n
    Write-Host "Started  $label ($((Get-ScheduledTask -TaskPath $TaskPath -TaskName $n).State))"
}
if ($unregistered) {
    # Exit 2: the restart done, but these need registering by hand (restart-tasks.ps1, no -NoRegister)
    Write-Host "Needs registering by hand: $($unregistered -join '; ')"
    exit 2
}
