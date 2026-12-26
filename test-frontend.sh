#!/usr/bin/env bash
# Check the frontend (ui/src): the TypeScript type-checks, and every page bundles, as for
# development and as for production (minified, compressed, with a manifest). The bundles go to
# temporary directories, so ui/dist is left as it is.
set -euo pipefail
cd "$(dirname "$0")"
[ -d node_modules ] || npm ci
npm run -s check
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
node ui/build.mjs --dev --outdir="$out/dev"
node ui/build.mjs --outdir="$out/prod"
test -s "$out/prod/manifest.json"
echo "Frontend OK: type-checks and bundles."
