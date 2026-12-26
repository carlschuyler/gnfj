# Registers (or replaces) the worker machine's Windows Task Scheduler task for gnfj's worker (fetch rounds
# at their times, and production's scoring requests), kept running: started at boot, whether or
# not anyone is logged on, with no time limit. It runs run-task.sh task-gnfj-worker.sh in WSL,
# as $WslUser (settings.ps1); that script starts the worker again whenever it exits. Run from PowerShell as your own Windows account (WSL distros are
# per user); it asks for that account's password, which Task Scheduler stores so the task can run
# while logged off (a Microsoft account's password, not the PIN). It also starts the task:
#
#   powershell -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\<checkout>\worker-task-scripts\register-task-gnfj-worker.ps1

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'settings.ps1')  # $Distro, $WslUser, $Checkout, $TaskFolder

$taskName = 'task-gnfj-worker'
$taskPath = $TaskFolder
$wslArgs  = "-d $Distro -u $WslUser -- $Checkout/worker-task-scripts/run-task.sh task-gnfj-worker.sh"

$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wsl.exe" -Argument $wslArgs
$trigger = New-ScheduledTaskTrigger -AtStartup

# One at a time; no time limit (the default stops a task after 3 days).
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$user = "$env:USERDOMAIN\$env:USERNAME"
$cred = Get-Credential -UserName $user -Message "Password for $user (stored by Task Scheduler, to run while logged off)"

# This script's fingerprint, in the task's description: restart-tasks.ps1 registers the task
# again when the script has changed since
$description = "registered by $(Split-Path -Leaf $PSCommandPath) " + (Get-FileHash -Algorithm SHA256 $PSCommandPath).Hash

Register-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Action $action -Trigger $trigger -Settings $settings `
    -Description $description `
    -User $user -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force |
    Select-Object TaskPath, TaskName, State

Start-ScheduledTask -TaskPath $taskPath -TaskName $taskName
Write-Host "Started. Stop it: Stop-ScheduledTask -TaskPath '$taskPath' -TaskName '$taskName'"
