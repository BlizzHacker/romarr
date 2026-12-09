#!/usr/bin/env bash
# Usage: msstore_publish.sh PACKAGE.msix
# Submits the checked MSIX to the Microsoft Store with Microsoft's msstore CLI
# (Store submission API). Reads AZURE_AD_TENANT_ID, AZURE_AD_APPLICATION_CLIENT_ID,
# AZURE_AD_APPLICATION_SECRET, SELLER_ID, PRODUCT_ID, VERSION, DRY_RUN and the
# optional ROLLOUT_PERCENT (gradual package rollout, 1-99).
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

msix=$1
[ -f "$msix" ] || die "$msix is missing."
if [ -n "${ROLLOUT_PERCENT:-}" ]; then
  [[ $ROLLOUT_PERCENT =~ ^[1-9][0-9]?$ ]] || die "MS_STORE_ROLLOUT_PERCENT '$ROLLOUT_PERCENT' must be 1 to 99."
fi
# shellcheck source=msstore_lib.sh
. "$(dirname "$0")/msstore_lib.sh"
msstore_ready

current=$(msstore submission get "$PRODUCT_ID" 2> /dev/null || true)
if grep -qF "ROMarr-$VERSION-win-x64" <<<"$current"; then
  # A draft that holds this MSIX but was never committed is not "already there":
  # nothing reaches certification until it is committed.
  if store_has_open_draft "$current"; then
    if is_dry_run; then
      summary "- **Microsoft Store**: dry run. An uncommitted draft already holds $VERSION; a real run commits it."
      exit 0
    fi
    store submission publish "$PRODUCT_ID"
    summary "- **Microsoft Store**: committed the existing $VERSION draft for certification."
    exit 0
  fi
  notice "Microsoft Store already has it" "A submission for $VERSION already exists; nothing was changed."
  summary "- **Microsoft Store**: a submission for $VERSION already exists; left alone."
  exit 0
fi

if is_dry_run; then
  summary "- **Microsoft Store**: dry run. Credentials reach product \`$PRODUCT_ID\`; the verified MSIX was not submitted."
  exit 0
fi

args=(publish "$msix" --appId "$PRODUCT_ID")
if [ -n "${ROLLOUT_PERCENT:-}" ]; then args+=(--packageRolloutPercentage "$ROLLOUT_PERCENT"); fi
store "${args[@]}"
summary "- **Microsoft Store**: $VERSION submitted for certification${ROLLOUT_PERCENT:+ with a $ROLLOUT_PERCENT% package rollout}."
