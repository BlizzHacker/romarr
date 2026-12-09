#!/usr/bin/env bash
# Usage: build.sh test|unsigned
#   test      run the unit tests on the Mac
#   unsigned  build the iPhone/iPad and Mac apps for release without signing
# Needs no Apple account. Run scripts/apple/generate.sh first.
set -euo pipefail

cd "$(dirname "$0")/../../desktop/apple"
derived=${RUNNER_TEMP:-${TMPDIR:-/tmp}}/romarr-apple-derived

case "${1:-}" in
  test)
    # Ad-hoc "sign to run locally" so the test bundle loads on Apple silicon without a team.
    xcodebuild -project ROMarr.xcodeproj -scheme ROMarrTests -destination 'platform=macOS' \
      -derivedDataPath "$derived" CODE_SIGN_IDENTITY=- CODE_SIGN_STYLE=Manual DEVELOPMENT_TEAM= test
    ;;
  unsigned)
    for spec in 'ROMarr-iOS|generic/platform=iOS' 'ROMarr-macOS|generic/platform=macOS'; do
      xcodebuild -project ROMarr.xcodeproj -scheme "${spec%%|*}" -configuration Release \
        -destination "${spec#*|}" -derivedDataPath "$derived" CODE_SIGNING_ALLOWED=NO build
    done
    ;;
  *)
    echo "usage: $0 test|unsigned" >&2
    exit 2
    ;;
esac
