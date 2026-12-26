# shellcheck shell=bash
# Sourced by run-task.sh before every scheduled task here. Secrets go in deploymentrc-secrets.sh
# (git-ignored, chmod 600).
export LOGS="$HOME/logs"
# This directory (the task scripts and run-logged.sh), and uv.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="$here:$HOME/.local/bin:$PATH"
