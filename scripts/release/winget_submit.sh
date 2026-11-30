#!/usr/bin/env bash
# Usage: winget_submit.sh MANIFEST_DIR
# Opens a new-version pull request on microsoft/winget-pkgs with komac, using
# the checked manifests. GITHUB_TOKEN must be a token that can fork and open
# pull requests there (docs/RELEASING.md). Reads VERSION and DRY_RUN.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

manifests=$1
[ -f "$manifests/MoveWeight.ROMarr.installer.yaml" ] || die "$manifests holds no winget manifests."
id=MoveWeight.ROMarr
upstream=microsoft/winget-pkgs

# Idempotent: a merged version or an open pull request for it is never repeated.
if gh api "repos/$upstream/contents/manifests/m/MoveWeight/ROMarr/$VERSION" > /dev/null 2>&1; then
  notice "winget already has it" "$id $VERSION is already in $upstream."
  summary "- **winget**: $id $VERSION is already in $upstream; left alone."
  exit 0
fi
open=$(gh api "search/issues?q=repo:$upstream+is:pr+is:open+$id+version+$VERSION+in:title" --jq '.items[0].html_url // empty')
if [ -n "$open" ]; then
  notice "winget PR already open" "$open"
  summary "- **winget**: pull request already open: $open"
  exit 0
fi

tool="$RUNNER_TEMP/komac"
mkdir -p "$tool"
fetch_pinned "https://github.com/russellbanks/Komac/releases/download/v$KOMAC_VERSION/komac-$KOMAC_VERSION-x86_64-unknown-linux-gnu.tar.gz" \
  "$KOMAC_SHA256" "$tool.tar.gz"
tar -xzf "$tool.tar.gz" -C "$tool"

log=$(mktemp)
if is_dry_run; then
  "$tool/komac" submit --dry-run --yes "$manifests" 2>&1 | tee "$log"
  # komac exits 0 even when it rejects the manifests, so read what it said.
  if grep -q "No valid packages" "$log"; then die "komac rejected the $VERSION manifests."; fi
  summary "- **winget**: dry run. komac accepted the $id $VERSION manifests; no pull request opened."
  exit 0
fi
"$tool/komac" submit --yes "$manifests" 2>&1 | tee "$log"
if grep -q "No valid packages" "$log"; then die "komac rejected the $VERSION manifests."; fi
url=$(grep -oE "https://github.com/$upstream/pull/[0-9]+" "$log" | head -1 || true)
summary "- **winget**: $id $VERSION submitted${url:+: $url}."
