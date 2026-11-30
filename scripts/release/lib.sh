# Shared helpers for the release pipeline scripts. Source this file.
# shellcheck shell=bash

# One line in the job's step summary (also printed, for local runs).
summary() {
  echo "$*"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then echo "$*" >> "$GITHUB_STEP_SUMMARY"; fi
}

notice() { echo "::notice title=${1}::${2}"; }

die() {
  echo "::error::$*" >&2
  exit 1
}

# True when this run must publish nothing.
is_dry_run() { [ "${DRY_RUN:-false}" = true ]; }

# Download a pinned tool and refuse it unless its SHA-256 matches.
fetch_pinned() { # url sha256 destination
  curl -fsSL --retry 3 --connect-timeout 20 -o "$3" "$1"
  echo "$2  $3" | sha256sum -c - > /dev/null || die "Checksum mismatch for $1"
}
