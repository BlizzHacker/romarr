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
if ((${#missing[@]})) && [ "${STORE_SECRETS_REQUIRED:-}" = true ]; then
  # Once a channel is set up, a missing secret means it was removed or renamed,
  # and a green run that silently published nothing is the worst outcome.
  die "$channel is required (STORE_SECRETS_REQUIRED) but secret(s) are not set: ${missing[*]}."
fi
if ((${#missing[@]})); then
  notice "$channel skipped" "$channel was NOT published: secret(s) not set: ${missing[*]}. See docs/RELEASING.md."
  summary "- **$channel**: skipped, nothing published. Missing: ${missing[*]} (docs/RELEASING.md)."
  echo "configured=false" >> "$out"
else
  echo "configured=true" >> "$out"
fi
