#!/usr/bin/env bash
# Usage: build.sh test|unsigned|unsigned-artifacts VERSION|unsigned-simulator-artifacts VERSION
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
  unsigned-artifacts|unsigned-simulator-artifacts)
    version=${2:-}
    run=${GITHUB_RUN_NUMBER:-}
    attempt=${GITHUB_RUN_ATTEMPT:-}
    source=${ROMARR_APPLE_SOURCE_HEAD:-}
    if [[ $# -ne 2 || ! $version =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ||
          ! $run =~ ^[1-9][0-9]*$ || ! $attempt =~ ^[1-9][0-9]*$ || ! $source =~ ^[a-f0-9]{40}$ ]]; then
      echo 'Unsigned artifact proof requires an X.Y.Z version, run, attempt and full source head.' >&2
      exit 2
    fi
    commit=$(git rev-parse HEAD)
    [[ $commit == "${GITHUB_SHA:?}" ]]
    git merge-base --is-ancestor "$source" "$commit"
    build=$run.$attempt
    output=${RUNNER_TEMP:?}/romarr-apple-unsigned
    derived="$derived-artifacts"
    mkdir "$output"
    ios_spec='iOS|generic/platform=iOS|iphoneos'
    if [[ $1 == unsigned-simulator-artifacts ]]; then
      ios_spec='iOS-simulator|generic/platform=iOS Simulator|iphonesimulator'
    fi
    platforms=
    for spec in "$ios_spec" 'macOS|generic/platform=macOS|macosx'; do
      IFS='|' read -r platform destination sdk <<< "$spec"
      platforms="${platforms:+$platforms }$platform"
      scheme="ROMarr-${platform%-simulator}"
      xcodebuild -project ROMarr.xcodeproj -scheme "$scheme" -configuration Release \
        -destination "$destination" -derivedDataPath "$derived" CODE_SIGNING_ALLOWED=NO \
        "MARKETING_VERSION=$version" "CURRENT_PROJECT_VERSION=$build" build
      app="$derived/Build/Products/Release-$sdk/ROMarr.app"
      if [[ $platform == macOS ]]; then
        app="$derived/Build/Products/Release/ROMarr.app"
        plist="$app/Contents/Info.plist"
      else
        plist="$app/Info.plist"
      fi
      [[ -f $plist ]]
      [[ $(plutil -extract CFBundleIdentifier raw -o - "$plist") == org.romarr.app ]]
      [[ $(plutil -extract CFBundleShortVersionString raw -o - "$plist") == "$version" ]]
      [[ $(plutil -extract CFBundleVersion raw -o - "$plist") == "$build" ]]
      ditto -c -k --sequesterRsrc --keepParent "$app" "$output/ROMarr-$version-$platform-unsigned.zip"
    done
    (
      cd "$output"
      shasum -a 256 -- ./*.zip > SHA256SUMS.txt
      printf 'source_head=%s\nchecked_out_commit=%s\nversion=%s\nbuild=%s\nbundle=org.romarr.app\nplatforms=%s\nsigned=false\nuploaded=false\n' \
        "$source" "$commit" "$version" "$build" "$platforms" > BUILD-PROOF.txt
      xcodebuild -version >> BUILD-PROOF.txt
    )
    ;;
  *)
    echo "usage: $0 test|unsigned|unsigned-artifacts VERSION|unsigned-simulator-artifacts VERSION" >&2
    exit 2
    ;;
esac
