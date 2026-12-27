#!/usr/bin/env bash
#
# Update an existing ROMarr install, in place.
#
# Run inside the container:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/update.sh)"
#
# Or from the Proxmox host:
#   pct exec <ctid> -- bash -c "$(curl -fsSL .../update.sh)"
#
# It reports the version it moved you from and to, refuses to install a build
# that cannot authenticate, and puts the old one back if the new one does not
# answer. Nothing here touches your settings, credentials or history.

set -euo pipefail

REPO="${REPO:-BlizzHacker/romarr}"
ROOT="${ROOT:-/opt/romarr}"

RD=$'\033[01;31m'; GN=$'\033[1;92m'; YW=$'\033[33m'; CL=$'\033[m'
msg() { echo -e " ${GN}✔${CL} $1"; }
info() { echo -e " ${YW}➜${CL} $1"; }
die() { echo -e " ${RD}✘ $1${CL}" >&2; exit 1; }

version_at() {
  if [[ -f "$1/romarr/_version.py" ]]; then
    sed -n 's/^__version__ = "\([0-9][0-9A-Za-z.+-]*\)"$/\1/p' "$1/romarr/_version.py"
  else
    sed -n 's/^VERSION = "\(.*\)"/\1/p' "$1/romarr/app.py" 2>/dev/null | head -1
  fi
}

[[ $EUID -eq 0 ]] || die "Run as root."
[[ -d "$ROOT" ]] || die "No ROMarr installation at ${ROOT}."

[[ ! -L "$ROOT/.romarr-lxc-update.lock" ]] || die "The update lock path is unsafe."
exec 9>>"$ROOT/.romarr-lxc-update.lock"
flock -n 9 || die "Another ROMarr update is running."
[[ ! -L "$ROOT/.romarr-lxc-import.lock" ]] || die "The manual import lock path is unsafe."
exec 8>>"$ROOT/.romarr-lxc-import.lock"
flock -n 8 || die "Wait for manual imports to finish before updating."
[[ ! -e "$ROOT/.romarr-lxc-recovery" && ! -L "$ROOT/.romarr-lxc-recovery" ]] \
  || die "An interrupted ROMarr update needs recovery."

BEFORE=$(version_at "$ROOT")
info "Currently installed: ${BEFORE:-unknown}"

# romarr.json holds the request history, the release profile, the API key and
# the password hash. .env holds every credential. Losing either turns an update
# into a reinstall, so they are copied out before anything is unpacked over the
# top and put back afterwards.
#
# The romarr/ package is copied too, and that copy is not redundant with the
# archive: it is what gets put back when the new build does not come up. An
# update that can only go forwards is not an update, it is a gamble.
STAMP=$(date +%s)
BACKUP="/opt/romarr-backup-${STAMP}"
mkdir -p "$BACKUP"
for keep in romarr.json .env requirements.txt; do
  [[ -f "${ROOT}/${keep}" ]] && cp -a "${ROOT}/${keep}" "${BACKUP}/"
done
# The drop-in backends directory is operator-owned; it is not ours to replace.
[[ -d "${ROOT}/backends" ]] && cp -a "${ROOT}/backends" "${BACKUP}/"
[[ -d "${ROOT}/romarr" ]] && cp -a "${ROOT}/romarr" "${BACKUP}/"
msg "Backed up state and the running build to ${BACKUP}"

# Installs made before ROM Hub was part of the LXC have no git, and ROM Hub
# installs plugins from git. Add it once, while ROMarr is still running, so an
# apt failure leaves the old install up and untouched.
if ! command -v git >/dev/null 2>&1; then
  { DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 apt-get update -qq \
      && DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 apt-get install -y -qq git >/dev/null; } \
    || die "Could not install git. The running ROMarr build was left in place."
fi

info "Fetching latest"
answer=$(curl --proto '=https' --proto-redir '=https' -fsSL "https://api.github.com/repos/${REPO}/releases/latest" 2>/dev/null || true)
# `|| true` because `pipefail` is on and no releases means grep exits 1, which
# would take the whole script with it -- silently, right after "Fetching latest".
url=$(echo "$answer" | grep -o '"tarball_url": *"[^"]*"' | head -1 | cut -d'"' -f4 || true)
tag=$(printf '%s' "$answer" | grep -o '"tag_name": *"[^"]*"' | head -1 | cut -d'"' -f4 || true)
SOURCE="latest release"
revision=""
if [[ -z "$url" ]]; then
  # The release API is unauthenticated and rate-limited at 60/hour per IP, so a
  # throttled answer looks exactly like 'no releases exist'. Saying which it was
  # is the difference between a note and a wrong statement.
  if echo "$answer" | grep -qi 'rate limit'; then
    info "GitHub rate-limited the release lookup; using main"
  else
    info "no published release; using main"
  fi
  SOURCE="main"
  tag=""
  revision=$(timeout 15s git ls-remote "https://github.com/${REPO}.git" refs/heads/main 2>/dev/null | cut -f1 || true)
  if [[ "$revision" =~ ^[0-9a-f]{40}$ ]]; then
    url="https://github.com/${REPO}/archive/$revision.tar.gz"
  else
    revision=""
    url="https://github.com/${REPO}/archive/refs/heads/main.tar.gz"
  fi
fi
curl --proto '=https' --proto-redir '=https' -fsSL "$url" -o /tmp/romarr-update.tar.gz \
  || die "Download failed from ${REPO}."

# Unpack into a staging directory first. Extracting straight over a running
# install leaves a half-updated tree if the archive is truncated, and there is
# then nothing to roll back to.
STAGE=$(mktemp -d)
tar -xzf /tmp/romarr-update.tar.gz -C "$STAGE" --strip-components=1 \
  || die "Archive did not unpack; the old install is untouched."
rm -f /tmp/romarr-update.tar.gz

# The same refusal the installer makes, for the same reason. The published
# release can lag main by a long way -- v0.7.0 was tagged before authentication
# existed -- and an *update* that silently replaces an authenticated build with
# an open one is worse than an install that does, because the operator has
# already decided this thing is safe to leave running.
if [[ ! -f "${STAGE}/romarr/auth.py" ]]; then
  rm -rf "$STAGE"
  die "The ${SOURCE} of ${REPO} has no romarr/auth.py -- it predates
   authentication, and installing it would leave this ROMarr answering
   anyone who reaches the port. Nothing was changed."
fi

if [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?$ ]]; then
  printf '__version__ = "%s"\n' "${tag#v}" > "$STAGE/romarr/_version.py"
elif [[ -n "$revision" && "$REPO" == "BlizzHacker/romarr" ]]; then
  printf '%s\n' 'romarr_build_kind = "development"' 'romarr_source_ref = "refs/heads/main"' \
    'romarr_source_repository = "BlizzHacker/romarr"' "romarr_source_revision = \"$revision\"" \
    > "$STAGE/romarr/_build_info.py"
fi
AFTER=$(version_at "$STAGE")
if [[ -n "$BEFORE" && "$BEFORE" == "$AFTER" ]]; then
  info "Already on ${BEFORE} (from ${SOURCE}); reinstalling it anyway"
else
  info "Updating ${BEFORE:-unknown} -> ${AFTER:-unknown} (from ${SOURCE})"
fi

# ROM Hub has no releases; install the commit pinned in locks/alpine-runtime.in
# (falling back to Dockerfile for older releases).
# It needs Python 3.12, and ROMarr runs on 3.11, so an older virtualenv updates
# without it rather than failing with the service down.
ROM_HUB=()
if "${ROOT}/.venv/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  rom_hub_spec=""
  for pin_file in "${STAGE}/locks/alpine-runtime.in" "${STAGE}/Dockerfile"; do
    [[ -f "$pin_file" ]] || continue
    rom_hub_spec=$(sed '/^[[:space:]]*#/d' "$pin_file" | grep -om1 'rom-hub @ https[:]//[^"[:space:]]*' || true)
    [[ -n "$rom_hub_spec" ]] && break
  done
  if [[ -z "$rom_hub_spec" ]]; then
    rm -rf "$STAGE"
    die "The ${SOURCE} of ${REPO} has no supported ROM Hub pin. The running ROMarr build was left in place."
  fi
  ROM_HUB=("$rom_hub_spec")
else
  info "Python is older than 3.12: updating without ROM Hub (the Plugins tab stays off)"
fi

# Add the same install marker as a fresh LXC install without replacing
# the existing service unit or its operator settings.
install -d -m 0755 /etc/systemd/system/romarr.service.d
MARKER_TMP=$(mktemp /etc/systemd/system/romarr.service.d/.install-method.XXXXXXXX)
printf '%s\n' '[Service]' 'Environment=ROMARR_INSTALL_METHOD=lxc' > "$MARKER_TMP"
chmod 0644 "$MARKER_TMP"
mv -f -- "$MARKER_TMP" /etc/systemd/system/romarr.service.d/10-romarr-install-method.conf
systemctl daemon-reload

# Only now. Every check above can fail, and each one used to happen after the
# service had already been stopped -- so a download that 404'd or an archive
# that would not unpack left ROMarr down for a reason that had nothing to do
# with ROMarr.
systemctl stop romarr 2>/dev/null || true

# The package directory is replaced, not merged. `cp -a` over the top leaves
# any module that upstream deleted sitting in an importable package forever,
# which is how a version reports itself as new while still running old code.
rm -rf "${ROOT}/romarr"
cp -a "$STAGE"/. "$ROOT"/
rm -rf "$STAGE"

for keep in romarr.json .env; do
  [[ -f "${BACKUP}/${keep}" ]] && cp -a "${BACKUP}/${keep}" "${ROOT}/"
done
[[ -d "${BACKUP}/backends" ]] && cp -a "${BACKUP}/backends" "${ROOT}/"
msg "Unpacked"

info "Updating dependencies"
PORT=$(grep -oP '(?<=^ROMARR_PORT=)\d+' "${ROOT}/.env" 2>/dev/null || echo 6868)
# A failed install falls through to the rollback below instead of exiting
# with the service stopped.
if "${ROOT}/.venv/bin/pip" install --quiet --upgrade -r "${ROOT}/requirements.txt" "${ROM_HUB[@]}"; then
  msg "Dependencies updated"
  systemctl start romarr
  for _ in $(seq 1 20); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/api/health" 2>/dev/null; then
      msg "ROMarr ${AFTER:-unknown} is up on port ${PORT} (was ${BEFORE:-unknown})"
      echo
      echo " Rolled forward. The previous build is in ${BACKUP} if you want it"
      echo " back; delete that directory once you are happy."
      exit 0
    fi
    sleep 2
  done
else
  info "Dependency update failed"
fi

# It did not answer. Put back what was working rather than leaving a container
# that is down and a directory of files the operator has to reassemble by hand.
info "New build did not come up -- rolling back to ${BEFORE:-the previous build}"
systemctl stop romarr 2>/dev/null || true
if [[ -d "${BACKUP}/romarr" ]]; then
  rm -rf "${ROOT}/romarr"
  cp -a "${BACKUP}/romarr" "${ROOT}/"
  systemctl start romarr
  for _ in $(seq 1 20); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/api/health" 2>/dev/null; then
      die "Update failed and was rolled back. ROMarr ${BEFORE:-unknown} is
   running again. The build that would not start is not kept -- fetch it
   again once the cause is known.
   Look at:  journalctl -u romarr -n 50 --no-pager"
    fi
    sleep 2
  done
fi

die "ROMarr did not come back up, and the rollback did not either. State is
   in ${BACKUP} -- romarr.json and .env there are intact.
   Look at:  journalctl -u romarr -n 50 --no-pager"
