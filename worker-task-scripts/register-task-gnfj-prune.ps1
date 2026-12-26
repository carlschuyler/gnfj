# Registers (or replaces) the worker machine's Windows Task Scheduler task for gnfj's prune: daily at 04:00
# (local time, before the first fetch round), whether or not anyone is logged on; a run missed
# (the machine off) runs as soon as it can. It runs run-task.sh task-gnfj-prune.sh in WSL, as
# $WslUser (settings.ps1). Run from PowerShell as your own Windows account (WSL distros are per user); it asks
# for that account's password, which Task Scheduler stores so the task can run while logged off
# (a Microsoft account's password, not the PIN). It doesn't start the task: it runs at its time.
#
#   powershell -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\<checkout>\worker-task-scripts\register-task-gnfj-prune.ps1

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'settings.ps1')  # $Distro, $WslUser, $Checkout, $TaskFolder

$taskName = 'task-gnfj-prune'
$taskPath = $TaskFolder
$wslArgs  = "-d $Distro -u $WslUser -- $Checkout/worker-task-scripts/run-task.sh task-gnfj-prune.sh"

$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wsl.exe" -Argument $wslArgs
$trigger = New-ScheduledTaskTrigger -Daily -At '04:00'

# One at a time; stopped if it runs over 2 hours; a missed run as soon as it can.
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$user = "$env:USERDOMAIN\$env:USERNAME"
$cred = Get-Credential -UserName $user -Message "Password for $user (stored by Task Scheduler, to run while logged off)"

# This script's fingerprint, in the task's description: restart-tasks.ps1 registers the task
# again when the script has changed since
$description = "registered by $(Split-Path -Leaf $PSCommandPath) " + (Get-FileHash -Algorithm SHA256 $PSCommandPath).Hash

Register-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Action $action -Trigger $trigger -Settings $settings `
    -Description $description `
    -User $user -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force |
    Select-Object TaskPath, TaskName, State

Write-Host "Registered. Run it now: Start-ScheduledTask -TaskPath '$taskPath' -TaskName '$taskName'"
