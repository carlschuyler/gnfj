# Registers (or replaces) the worker machine's Windows Task Scheduler task for gnfj's updates: every hour,
# whether or not anyone is logged on, it brings the checkout to the latest release and restarts
# the worker (task-gnfj-update.sh). It runs run-task.sh task-gnfj-update.sh in WSL, as $WslUser
# (settings.ps1).
# Run from PowerShell as your own Windows account (WSL distros are per user); it asks for that
# account's password, which Task Scheduler stores so the task can run while logged off (a
# Microsoft account's password, not the PIN). It doesn't start the task: it runs at its time.
#
#   powershell -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\<checkout>\worker-task-scripts\register-task-gnfj-update.ps1

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'settings.ps1')  # $Distro, $WslUser, $Checkout, $TaskFolder

$taskName = 'task-gnfj-update'
$taskPath = $TaskFolder
$wslArgs  = "-d $Distro -u $WslUser -- $Checkout/worker-task-scripts/run-task.sh task-gnfj-update.sh"

$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wsl.exe" -Argument $wslArgs
# Every hour from the next whole hour, indefinitely
$start = (Get-Date).Date.AddHours((Get-Date).Hour + 1)
$trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Hours 1)

# One at a time; stopped if it runs over 15 minutes; a missed run as soon as it can.
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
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
