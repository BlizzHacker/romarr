#!/usr/bin/env bash
# Usage: play_publish.sh SIGNED.aab METADATA_DIR
# Uploads the bundle to a Google Play track with fastlane supply. Reads
# SUPPLY_JSON_KEY_DATA (service account), VERSION, VERSION_CODE, DRY_RUN and the
# optional PLAY_TRACK (default alpha, the closed track), PLAY_RELEASE_STATUS
# (default completed), PLAY_ROLLOUT and PLAY_CHANGES_NOT_SENT_FOR_REVIEW.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

aab=$1 metadata=$2
track=${PLAY_TRACK:-alpha}
status=${PLAY_RELEASE_STATUS:-completed}
rollout=${PLAY_ROLLOUT:-}

[[ $track =~ ^[A-Za-z0-9_-]+$ ]] || die "PLAY_TRACK '$track' is not a track name."
case $status in completed | draft | halted | inProgress) ;; *) die "PLAY_RELEASE_STATUS '$status' is not completed, draft, halted or inProgress." ;; esac
if [ -n "$rollout" ]; then
  # Google Play staged rollouts exist for the production track only.
  [ "$track" = production ] || die "PLAY_ROLLOUT is set but the track is '$track'. Staged rollouts are production-only."
  [[ $rollout =~ ^0\.[0-9]+$ ]] || die "PLAY_ROLLOUT '$rollout' must be a fraction such as 0.1."
fi

export SUPPLY_SKIP_UPLOAD_METADATA=true SUPPLY_SKIP_UPLOAD_IMAGES=true SUPPLY_SKIP_UPLOAD_SCREENSHOTS=true
if is_dry_run; then export SUPPLY_VALIDATE_ONLY=true; fi
if [ "${PLAY_CHANGES_NOT_SENT_FOR_REVIEW:-}" = true ]; then export SUPPLY_CHANGES_NOT_SENT_FOR_REVIEW=true; fi

args=(supply --package_name "${PLAY_PACKAGE:-org.romarr.android}" --aab "$aab" --track "$track"
  --release_status "$status" --metadata_path "$metadata")
if [ -n "$rollout" ]; then args+=(--rollout "$rollout"); fi

log=$(mktemp)
set +e
fastlane "${args[@]}" 2>&1 | tee "$log"
code=${PIPESTATUS[0]}
set -e
if [ "$code" -ne 0 ]; then
  # Re-running a tag whose bundle is already on Play must not fail or replace it.
  if grep -qE "has already been used|apkUpgradeVersionConflict" "$log"; then
    notice "Google Play already has it" "versionCode ${VERSION_CODE:-?} is already on Play; nothing was changed."
    summary "- **Google Play**: versionCode ${VERSION_CODE:-?} (${VERSION:-?}) already uploaded; left alone."
    exit 0
  fi
  exit "$code"
fi
if is_dry_run; then
  summary "- **Google Play**: dry run. Play accepted the bundle for track \`$track\` (validate only; nothing published)."
else
  summary "- **Google Play**: ${VERSION:-?} (versionCode ${VERSION_CODE:-?}) uploaded to track \`$track\`, status \`$status\`${rollout:+, rollout $rollout}."
fi
