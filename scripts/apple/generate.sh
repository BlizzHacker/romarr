#!/usr/bin/env bash
# Generates desktop/apple/ROMarr.xcodeproj from project.yml with a pinned, checksum-verified XcodeGen.
# Runs on macOS (a GitHub macos-26 runner or a Mac). Writes the tool under $RUNNER_TEMP or a temp dir.
set -euo pipefail

XCODEGEN_VERSION=2.49.0
XCODEGEN_SHA256=ae5598b33a19ad1e23e775d6648f97375c3529c970905f489358a21055b65e53

root=$(cd "$(dirname "$0")/../.." && pwd)
tools=${RUNNER_TEMP:-${TMPDIR:-/tmp}}/romarr-xcodegen-$XCODEGEN_VERSION
binary=$tools/xcodegen/bin/xcodegen

if [ ! -x "$binary" ]; then
  mkdir -p "$tools"
  curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 20 -o "$tools/xcodegen.zip" \
    "https://github.com/yonaskolb/XcodeGen/releases/download/$XCODEGEN_VERSION/xcodegen.zip"
  echo "$XCODEGEN_SHA256  $tools/xcodegen.zip" | shasum -a 256 -c - > /dev/null \
    || { echo "::error::XcodeGen checksum mismatch" >&2; exit 1; }
  unzip -q -o "$tools/xcodegen.zip" -d "$tools"
fi

"$root/scripts/apple/prepare_python.sh"
"$binary" generate --quiet --spec "$root/desktop/apple/project.yml" --project "$root/desktop/apple"
