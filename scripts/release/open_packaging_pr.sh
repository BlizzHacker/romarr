#!/usr/bin/env bash
# Usage: open_packaging_pr.sh CHECKOUT_DIR PATCH_FILE
# CHECKOUT_DIR holds the default branch with the bumped packaging, uncommitted.
# Saves the change as PATCH_FILE, then opens the packaging PR that nas-packages
# waits for. Reads VERSION, DRY_RUN, DEFAULT_BRANCH, RELEASE_PAT_SET and, as
# GH_TOKEN, RELEASE_PAT. The PR must be opened with a token that is not the
# workflow's own: pull requests made by GITHUB_TOKEN never start the required checks.
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

checkout=$1
patch=$(realpath -m "$2")
branch="release/packaging-v$VERSION"
title="chore(packaging): bump all store and NAS packages to $VERSION"
cd "$checkout"
git add -A
git diff --cached -M > "$patch"
git diff --cached -M --stat | tail -3

if is_dry_run; then
  summary "- **Packaging PR**: dry run. The $VERSION bump is rendered (patch attached); no branch or PR created."
  exit 0
fi
if [ "${RELEASE_PAT_SET:-false}" != true ]; then
  notice "Packaging PR skipped" "RELEASE_PAT is not set, so the packaging PR was NOT opened. Apply the attached patch: git apply packaging.patch"
  summary "- **Packaging PR**: skipped, RELEASE_PAT is not set. Apply the attached patch by hand (docs/RELEASING.md)."
  exit 0
fi

existing=$(gh pr list --repo "$GITHUB_REPOSITORY" --head "$branch" --state all --json url,state \
  --jq '.[0] | select(. != null) | "\(.state) \(.url)"')
if [ -n "$existing" ]; then
  notice "Packaging PR exists" "$existing"
  summary "- **Packaging PR**: already exists ($existing); left alone."
  exit 0
fi

auth=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)
echo "::add-mask::$auth"
git checkout -q -b "$branch"
git -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit -q -m "$title"
git -c "http.extraheader=AUTHORIZATION: basic $auth" push -q "https://github.com/$GITHUB_REPOSITORY.git" "$branch"
body="Opened by \`release-pipeline\` from the \`v$VERSION\` release.

\`scripts/release/release_cli.py bump\` moved every store and NAS package to $VERSION and checked each repeated
checksum against the release: the tag's source tarball (Flatpak, Homebrew, Synology), the ghcr image digest
(Umbrel, TrueNAS), and \`SHA256SUMS.txt\` (winget). \`nas-packages\` waits for this PR to reach \`$DEFAULT_BRANCH\`
for up to 60 minutes after the release."
url=$(gh pr create --repo "$GITHUB_REPOSITORY" --base "$DEFAULT_BRANCH" --head "$branch" --title "$title" --body "$body")
summary "- **Packaging PR**: opened $url"
if [ "${AUTOMERGE:-}" = true ]; then
  gh pr merge "$url" --auto --squash
  summary "- **Packaging PR**: auto-merge enabled (RELEASE_PACKAGING_AUTOMERGE=true)."
fi
