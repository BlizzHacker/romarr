#!/usr/bin/env bash
# Fetch only the authenticated locked source inputs for the native build probe.
set -euo pipefail
umask 077
if [[ "$#" != 1 || "$(id -u)" == 0 || "$(uname -m)" != x86_64 ]]; then
  echo "Usage (unprivileged Ubuntu 24.04 x86_64): $0 NEW_INPUT_DIRECTORY" >&2
  exit 2
fi
if ! grep -qx 'VERSION_ID="24.04"' /etc/os-release || ! grep -qx 'ID=ubuntu' /etc/os-release; then
  echo "Expected Ubuntu 24.04" >&2
  exit 2
fi
recipe=$(cd "$(dirname "$0")" && pwd)
mkdir -- "$1"
out=$(realpath "$1")
mkdir "$out/debs" "$out/apt" "$out/apt/lists"
cat > "$out/apt/snapshot.list" <<'APT'
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/20261210T000000Z/ noble main universe
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/20261210T000000Z/ noble-updates main universe
APT
# The immutable snapshot intentionally uses historical signed metadata. This
# allowance is local to these two signed sources; the checked-in .deb hashes
# still have to match. No system-wide APT settings are changed.
opts=(
  -o "Dir::Etc::sourcelist=$out/apt/snapshot.list"
  -o "Dir::Etc::sourceparts=-"
  -o "Dir::State::lists=$out/apt/lists"
  -o "Dir::Cache::pkgcache="
  -o "Dir::Cache::srcpkgcache="
  -o "APT::Sandbox::User=$(id -un)"
  -o "Acquire::Languages=none"
  -o "Acquire::Retries=2"
  -o "Acquire::https::Timeout=30"
)
apt-get "${opts[@]}" update
wanted=()
while read -r digest entry; do
  if [[ ! "$digest" =~ ^[a-f0-9]{64}$ ||
        ! "$entry" =~ ^[.]/([a-z0-9.+-]+)_([a-zA-Z0-9.+~%:-]+)_(amd64|all)[.]deb$ ]]; then
    echo "Invalid locked package entry" >&2
    exit 2
  fi
  version=${BASH_REMATCH[2]//%3a/:}
  wanted+=("${BASH_REMATCH[1]}=$version")
done < "$recipe/ubuntu-24.04-inputs.sha256"
(
  cd "$out/debs"
  apt-get "${opts[@]}" download "${wanted[@]}"
  sha256sum --strict --check "$recipe/ubuntu-24.04-inputs.sha256"
)
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  --connect-timeout 15 --max-time 90 --retry 2 --output "$out/source.tar.gz" \
  'https://codeload.github.com/joonboi/RomM-On-Demand/tar.gz/d2967c60596eba4451b16b88ba9c0f2bf56d0b78'
(
  cd "$out"
  printf '%s  %s\n' b572f7e25e4dce4e8b655a88ad386a446886097d4c5428ef81753a918c411efd source.tar.gz \
    | sha256sum --strict --check
)
