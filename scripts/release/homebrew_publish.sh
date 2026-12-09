#!/usr/bin/env bash
# Usage: homebrew_publish.sh FORMULA.rb
# Publishes the checked packaging formula to BlizzHacker/homebrew-romarr.
# Reads TAP_TOKEN (contents:write on the tap only), VERSION and DRY_RUN, and
# optionally TAP_URL (a different clone URL, for rehearsals). Never publishes an
# older version over a newer one.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

formula=$1
tap=BlizzHacker/homebrew-romarr
tag_version() { sed -n 's#.*archive/refs/tags/v\(.*\)\.tar\.gz".*#\1#p' "$1" | head -1; }

if command -v ruby > /dev/null; then
  ruby -c "$formula" > /dev/null || die "$formula is not valid Ruby."
else
  notice "Homebrew formula" "ruby is not installed here, so the formula syntax was not checked."
fi
[ "$(tag_version "$formula")" = "$VERSION" ] || die "The formula names $(tag_version "$formula"), the release is $VERSION."

work="${RUNNER_TEMP:-/tmp}/tap"
# The public tap can be read without a publishing credential.
export GIT_TERMINAL_PROMPT=0
git clone -q --depth 1 "${TAP_URL:-https://github.com/$tap.git}" "$work"

published="$work/Formula/romarr.rb"
if [ -f "$published" ]; then
  current=$(tag_version "$published")
  if [ "$current" = "$VERSION" ] && cmp -s "$formula" "$published"; then
    notice "Homebrew tap already has it" "$tap is already at $VERSION."
    summary "- **Homebrew tap**: $tap is already at $VERSION; left alone."
    exit 0
  fi
  if [ -n "$current" ] && [ "$(printf '%s\n%s\n' "$current" "$VERSION" | sort -V | tail -1)" != "$VERSION" ]; then
    notice "Homebrew tap is newer" "$tap has $current, newer than $VERSION; refusing to downgrade."
    summary "- **Homebrew tap**: $tap has $current, newer than $VERSION; left alone."
    exit 0
  fi
fi

mkdir -p "$work/Formula"
cp "$formula" "$published"
git -C "$work" add Formula/romarr.rb
git -C "$work" diff --cached --stat
if is_dry_run; then
  summary "- **Homebrew tap**: dry run. $tap would move to $VERSION (diff above); nothing pushed."
  exit 0
fi
git -C "$work" -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit -q -m "romarr $VERSION"
auth=$(printf 'x-access-token:%s' "${TAP_TOKEN:?A tap token is required to publish}" | base64 -w0)
echo "::add-mask::$auth"
git -C "$work" -c "http.extraheader=AUTHORIZATION: basic $auth" push -q origin HEAD ||
  die "Homebrew push failed. Verify HOMEBREW_TAP_TOKEN has write access to $tap and retry."
summary "- **Homebrew tap**: $tap moved to $VERSION."
