#!/usr/bin/env bash
# Run every test: the backend (./test-backend.sh), the frontend (./test-frontend.sh), Postgres
# (./test-postgres.sh, in Docker) and the smoke test of the image (./smoke-local.sh, in Docker).
# One failing doesn't stop the others; a summary at the end, and exit status 1 if any failed.
# Arguments pick the parts to run (backend, frontend, postgres, smoke), e.g.
# `./test-everything.sh smoke`; none: all of them.
set -uo pipefail
cd "$(dirname "$0")" || exit

results=()
run() {  # run NAME COMMAND...: record PASS or FAIL
    local name="$1"; shift
    echo "=== $name"
    if "$@"; then results+=("PASS  $name"); else results+=("FAIL  $name"); fi
}

parts=("$@")
[ ${#parts[@]} -gt 0 ] || parts=(backend frontend postgres smoke)
for part in "${parts[@]}"; do
    case "$part" in
        backend) run backend ./test-backend.sh ;;
        frontend) run frontend ./test-frontend.sh ;;
        postgres) run postgres ./test-postgres.sh ;;
        smoke) run smoke ./smoke-local.sh ;;
        *) echo "Unknown part: $part (backend, frontend, postgres or smoke)" >&2; exit 2 ;;
    esac
done

echo "=== summary"
printf '%s\n' "${results[@]}"
! printf '%s\n' "${results[@]}" | grep -q '^FAIL'
