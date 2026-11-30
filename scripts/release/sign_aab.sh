#!/usr/bin/env bash
# Usage: sign_aab.sh UNSIGNED.aab SIGNED.aab
# Signs the bundle with the Play upload key. Reads KEYSTORE_B64, KEYSTORE_PASSWORD,
# KEY_ALIAS and KEY_PASSWORD from the environment and, when set,
# EXPECTED_UPLOAD_KEY_SHA256 (the fingerprint Play Console shows for the upload
# key) so the wrong key is refused before anything is uploaded.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

unsigned=$1 signed=$2
keystore="${RUNNER_TEMP:-/tmp}/upload.keystore"
(umask 077 && printf '%s' "$KEYSTORE_B64" | base64 -d > "$keystore")
export KEYSTORE_PASSWORD KEY_PASSWORD

listing=$(keytool -list -v -keystore "$keystore" -storepass:env KEYSTORE_PASSWORD -alias "$KEY_ALIAS") ||
  die "Could not open the upload keystore with the given password and alias."
fingerprint=$(sed -n '/SHA256:/{s/^[[:space:]]*SHA256:[[:space:]]*//p;q}' <<<"$listing" | tr -d ':' | tr 'A-F' 'a-f')
[ -n "$fingerprint" ] || die "Could not read the upload key '$KEY_ALIAS' from the keystore."
expected=$(printf '%s' "${EXPECTED_UPLOAD_KEY_SHA256:-}" | tr -d ': ' | tr 'A-F' 'a-f')
if [ -n "$expected" ] && [ "$expected" != "$fingerprint" ]; then
  die "The keystore's upload key ($fingerprint) is not the expected $expected. Nothing was signed."
fi

cp "$unsigned" "$signed"
jarsigner -keystore "$keystore" -storepass:env KEYSTORE_PASSWORD -keypass:env KEY_PASSWORD \
  -sigalg SHA256withRSA -digestalg SHA-256 "$signed" "$KEY_ALIAS" > /dev/null
verification=$(jarsigner -verify "$signed") || die "The signed bundle does not verify."
grep -q "jar verified" <<<"$verification" || die "The signed bundle does not verify."
summary "- **Google Play**: bundle signed with upload key SHA-256 \`$fingerprint\`."
