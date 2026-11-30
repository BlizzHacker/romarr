#!/usr/bin/env bash
# Usage: require_secrets.sh "<channel>" NAME...
# Each NAME is read from the environment. Writes configured=true|false to
# GITHUB_OUTPUT. A missing secret is a clean skip, never a failure: the job
# says exactly what to add and the run stays green.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

channel=$1
shift
missing=()
for name in "$@"; do
  [ -n "${!name:-}" ] || missing+=("$name")
done

out=${GITHUB_OUTPUT:-/dev/null}
if ((${#missing[@]})); then
  notice "$channel skipped" "$channel was NOT published: secret(s) not set: ${missing[*]}. See docs/RELEASING.md."
  summary "- **$channel**: skipped, nothing published. Missing: ${missing[*]} (docs/RELEASING.md)."
  echo "configured=false" >> "$out"
else
  echo "configured=true" >> "$out"
fi
