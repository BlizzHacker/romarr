#!/usr/bin/env bash
# Archives the iPhone/iPad and Mac apps with Xcode's automatic (cloud-managed) signing and
# uploads both builds to App Store Connect, where they appear in TestFlight.
#
# Environment (all required):
#   APP_STORE_CONNECT_KEY_ID      10-character key ID of an App Store Connect API key with the Admin role
#   APP_STORE_CONNECT_ISSUER_ID   the issuer ID shown above the key list
#   APP_STORE_CONNECT_KEY_P8      the AuthKey_<id>.p8 file: its text, or the same base64 on one line
#   APPLE_TEAM_ID                 10-character Apple Developer team ID
#   RELEASE_TAG or INPUT_VERSION  e.g. v1.24.2; the numeric X.Y.Z prefix becomes the app version
#   GITHUB_RUN_NUMBER, RUNNER_TEMP
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
# shellcheck source-path=SCRIPTDIR source=../release/lib.sh
. "$here/../release/lib.sh"

: "${APP_STORE_CONNECT_KEY_ID:?}" "${APP_STORE_CONNECT_ISSUER_ID:?}" "${APP_STORE_CONNECT_KEY_P8:?}" "${APPLE_TEAM_ID:?}"
# run.attempt, so re-running a failed upload never reuses a build number App Store Connect already has.
build=${GITHUB_RUN_NUMBER:?}.${GITHUB_RUN_ATTEMPT:-1}
work=${RUNNER_TEMP:?}/romarr-apple-release

raw=${RELEASE_TAG:-${INPUT_VERSION:-}}
raw=${raw#v}
[[ $raw =~ ^[0-9]+\.[0-9]+(\.[0-9]+)? ]] || die "Not a release version: use a tag or input such as v1.24.2"
version=${BASH_REMATCH[0]}
[[ $APPLE_TEAM_ID =~ ^[A-Z0-9]{10}$ ]] || die "APPLE_TEAM_ID must be the 10-character team ID"
[[ $APP_STORE_CONNECT_KEY_ID =~ ^[A-Z0-9]{10}$ ]] || die "APP_STORE_CONNECT_KEY_ID must be the 10-character key ID"
[[ $APP_STORE_CONNECT_ISSUER_ID =~ ^[0-9a-fA-F-]{36}$ ]] || die "APP_STORE_CONNECT_ISSUER_ID must be the issuer UUID"

rm -rf "$work"
mkdir -p "$work/keys"
chmod 700 "$work/keys"
trap 'rm -rf "$work/keys"' EXIT
key=$work/keys/AuthKey_$APP_STORE_CONNECT_KEY_ID.p8
if [[ $APP_STORE_CONNECT_KEY_P8 == *"BEGIN PRIVATE KEY"* ]]; then
  printf '%s\n' "$APP_STORE_CONNECT_KEY_P8" > "$key"
else
  printf '%s' "$APP_STORE_CONNECT_KEY_P8" | base64 --decode > "$key"
fi
chmod 600 "$key"
grep -q 'BEGIN PRIVATE KEY' "$key" || die "APP_STORE_CONNECT_KEY_P8 is not a .p8 private key"

auth=(-allowProvisioningUpdates
  -authenticationKeyPath "$key"
  -authenticationKeyID "$APP_STORE_CONNECT_KEY_ID"
  -authenticationKeyIssuerID "$APP_STORE_CONNECT_ISSUER_ID")

cat > "$work/ExportOptions.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>upload</string>
  <key>signingStyle</key><string>automatic</string>
  <key>teamID</key><string>$APPLE_TEAM_ID</string>
  <key>uploadSymbols</key><true/>
  <key>manageAppVersionAndBuildNumber</key><false/>
</dict>
</plist>
PLIST

"$here/generate.sh"
cd "$root/desktop/apple"
for spec in 'ROMarr-iOS|generic/platform=iOS' 'ROMarr-macOS|generic/platform=macOS'; do
  scheme=${spec%%|*}
  # Archive without requesting an iOS App Development profile (which fails when
  # the team has no registered devices). Keep ROMarr-iOS unsigned; sign
  # ROMarr-macOS ad-hoc so its App Sandbox entitlements stay embedded before
  # -exportArchive re-signs and uploads both with cloud-managed App Store
  # Distribution via the API key.
  if [[ $scheme == ROMarr-macOS ]]; then
    archive_sign=(CODE_SIGN_STYLE=Manual CODE_SIGN_IDENTITY=- PROVISIONING_PROFILE_SPECIFIER=)
  else
    archive_sign=(CODE_SIGN_STYLE=Automatic CODE_SIGN_IDENTITY="" CODE_SIGNING_REQUIRED=NO CODE_SIGNING_ALLOWED=NO)
  fi
  xcodebuild -project ROMarr.xcodeproj -scheme "$scheme" -configuration Release -destination "${spec#*|}" \
    -archivePath "$work/$scheme.xcarchive" -derivedDataPath "$work/derived" \
    MARKETING_VERSION="$version" CURRENT_PROJECT_VERSION="$build" \
    DEVELOPMENT_TEAM="$APPLE_TEAM_ID" "${archive_sign[@]}" archive
  xcodebuild -exportArchive -archivePath "$work/$scheme.xcarchive" \
    -exportOptionsPlist "$work/ExportOptions.plist" -exportPath "$work/export-$scheme" "${auth[@]}"
  summary "- **App Store** ($scheme): uploaded ROMarr $version build $build to App Store Connect. It appears in TestFlight after Apple's processing."
done
