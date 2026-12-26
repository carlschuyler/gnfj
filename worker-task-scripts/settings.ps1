# Where the tasks run, for the register-task-*.ps1 scripts and restart-tasks.ps1. Set your values
# in local-settings.ps1 beside this file (git-ignored), e.g.:
#
#   $WslUser    = 'you'                   # your Linux user in WSL
#   $Checkout   = '/home/you/gnfj'        # the gnfj checkout, in WSL
#   $Distro     = 'Ubuntu'                # the WSL distro (default Ubuntu)
#   $TaskFolder = '\gnfj\'                # the Task Scheduler folder for the tasks (default \gnfj\)

$Distro     = 'Ubuntu'
$WslUser    = $null
$Checkout   = $null
$TaskFolder = '\gnfj\'

$localSettings = Join-Path $PSScriptRoot 'local-settings.ps1'
if (Test-Path $localSettings) { . $localSettings }
if (-not $WslUser -or -not $Checkout) {
    throw "Set `$WslUser and `$Checkout in $localSettings (see settings.ps1)"
}
