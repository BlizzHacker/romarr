#!/usr/bin/env bash
# Usage: fetch_release_asset.sh VERSION ASSET SHA256SUMS_FILE DESTINATION_DIR
# Downloads one asset of release vVERSION and refuses it unless it matches the
# release's own SHA256SUMS.txt.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

version=$1 asset=$2 sums=$(realpath "$3") dest=$4
mkdir -p "$dest"
curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 20 -o "$dest/$asset" \
  "https://github.com/BlizzHacker/romarr/releases/download/v$version/$asset"
line=$(grep -F "  $asset" "$sums" | head -1 || true)
[ -n "$line" ] || die "SHA256SUMS.txt does not list $asset"
(cd "$dest" && echo "$line" | sha256sum -c -) || die "$asset does not match SHA256SUMS.txt"
