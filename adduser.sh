#!/usr/bin/env bash
# Add web UI users (or reset passwords) in the enabled database: Postgres when
# GNFJ_APP_DATABASE_URL is set, otherwise the local SQLite file. Prompts in a loop.
set -e
cd "$(dirname "$0")"

while true; do
  read -r -p "Username or email (blank to quit): " user
  [ -z "$user" ] && break
  ./gnfj adduser "$user" || true
done
