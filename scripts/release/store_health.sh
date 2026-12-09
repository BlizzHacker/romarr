#!/usr/bin/env bash
# Usage: store_health.sh
# Weekly: proves the Microsoft Store credentials still work, that no website-made
# draft is waiting to block the next release, and that the key is not about to
# expire (MS_STORE_KEY_EXPIRES, YYYY-MM-DD, optional). Publishes nothing.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
# shellcheck source=msstore_lib.sh
. "$(dirname "$0")/msstore_lib.sh"

msstore_ready
# `submission get` returns the pending draft, or the last published submission
# when there is none, so a non-zero exit is always a real error.
if ! current=$(store submission get "$PRODUCT_ID"); then
  printf '%s\n' "$current" >&2
  die "Could not read the submissions of $PRODUCT_ID, so open drafts were not checked. The output above says why."
fi
if store_has_open_draft "$current"; then
  die "Product $PRODUCT_ID has an uncommitted Store submission. Unless a release is running right now, it was started in the Partner Center website and will block the next release: submit or delete it at https://partner.microsoft.com/dashboard/products/$PRODUCT_ID/overview."
fi
if [ -n "${MS_STORE_KEY_EXPIRES:-}" ]; then
  left=$(( ($(date -u -d "$MS_STORE_KEY_EXPIRES" +%s) - $(date -u +%s)) / 86400 ))
  if [ "$left" -lt "${KEY_WARN_DAYS:-30}" ]; then
    die "The Partner Center key for the Store publisher expires in $left day(s) ($MS_STORE_KEY_EXPIRES). Add a new key to the ROMarr Store Publisher app, update AZURE_AD_APPLICATION_SECRET and MS_STORE_KEY_EXPIRES."
  fi
fi
summary "- **Microsoft Store**: credentials reach \`$PRODUCT_ID\`; no stray draft${MS_STORE_KEY_EXPIRES:+; key valid until $MS_STORE_KEY_EXPIRES}."
