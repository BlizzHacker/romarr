#!/usr/bin/env bash
#
# ROMarr -- Proxmox LXC installer.
#
# Author: BlizzHacker
# License: MIT
# Source: https://github.com/BlizzHacker/romarr
#
# Run on a Proxmox VE host:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/romarr.sh)"
#
# Self-contained on purpose. This script used to source community-scripts'
# build.func, which then fetched `install/<app>.sh` from *its own* repository.
# That framework is built for scripts that live inside community-scripts, and
# ROMarr does not, so the fetch 404'd and the documented install command could
# never work (issue #2). It also meant every rename on their side -- ProxmoxVE
# to ProxmoxVED had already happened once -- silently broke our installer.
#
# When ROMarr is accepted into community-scripts, their copy lives in their
# repo and uses their framework. This one answers to nobody but us.

set -euo pipefail

APP="ROMarr"
APP_PORT="${APP_PORT:-6868}"
REPO="${REPO:-BlizzHacker/romarr}"

# Container defaults. Every one is overridable from the environment, so an
# unattended install is `CTID=123 DISK=8 bash -c "$(curl ...)"`.
CTID="${CTID:-}"
HOSTNAME_="${HOSTNAME_:-romarr}"
DISK="${DISK:-4}"
CPU="${CPU:-1}"
RAM="${RAM:-512}"
BRIDGE="${BRIDGE:-vmbr0}"
STORAGE="${STORAGE:-}"
OSVERSION="${OSVERSION:-13}"
UNPRIVILEGED="${UNPRIVILEGED:-1}"
ROM_PATH="${ROM_PATH:-/mnt/roms}"

RD=$'\033[01;31m'; GN=$'\033[1;92m'; YW=$'\033[33m'; CL=$'\033[m'
msg() { echo -e " ${GN}✔${CL} $1"; }
info() { echo -e " ${YW}➜${CL} $1"; }
die() { echo -e " ${RD}✘ $1${CL}" >&2; exit 1; }

# --- checks, each with an answer rather than a stack trace -----------------

command -v pct >/dev/null 2>&1 || die \
  "'pct' not found. Run this on a Proxmox VE host, not inside a container."
[[ $EUID -eq 0 ]] || die "Run as root."

for tool in curl tar pveam; do
  command -v "$tool" >/dev/null 2>&1 || die "'$tool' is required but missing."
done

# --- pick a container id ---------------------------------------------------

if [[ -z "$CTID" ]]; then
  CTID=$(pvesh get /cluster/nextid 2>/dev/null || echo "")
  [[ -n "$CTID" ]] || die "Could not allocate a container id. Set CTID=<id>."
fi
if pct status "$CTID" >/dev/null 2>&1; then
  die "Container $CTID already exists. Set CTID=<free id>."
fi

# --- storage ---------------------------------------------------------------

# `$3 == "active"` matters: pvesm lists storages that are configured but not
# currently online, and picking one of those fails several steps later inside
# `pct create`, where the error names the storage rather than this choice.
if [[ -z "$STORAGE" ]]; then
  STORAGE=$(pvesm status -content rootdir 2>/dev/null \
            | awk 'NR>1 && $3 == "active" {print $1; exit}')
  [[ -n "$STORAGE" ]] || die \
    "No active storage accepting container root filesystems. Set STORAGE=<name>."
fi

TEMPLATE_STORE=$(pvesm status -content vztmpl 2>/dev/null \
                 | awk 'NR>1 && $3 == "active" {print $1; exit}')
[[ -n "$TEMPLATE_STORE" ]] || die \
  "No active storage accepting container templates (content type 'vztmpl')."

# --- template --------------------------------------------------------------

info "Updating template list"
pveam update >/dev/null 2>&1 || true

# Match the host's architecture (issue #66). A list that offers both names
# them `..._amd64.tar.zst` / `..._arm64.tar.zst`, and the newest of the two can
# be the wrong one -- an amd64 host was handed the arm64 rootfs and the
# container it created would not start.
host_arch() {
  local a
  a=$(dpkg --print-architecture 2>/dev/null || uname -m)
  case "$a" in
    x86_64) echo amd64 ;;
    aarch64) echo arm64 ;;
    *) echo "$a" ;;
  esac
}
ARCH="${ARCH:-$(host_arch)}"

pick_template() {
  awk -v v="debian-${OSVERSION}-standard" -v a="_${ARCH}.tar" \
    '$2 ~ v && index($2, a) {print $2}' | sort -V | tail -1
}

TEMPLATE=$(pveam available --section system 2>/dev/null | pick_template)
[[ -n "$TEMPLATE" ]] || die \
  "No Debian ${OSVERSION} ${ARCH} template offered by this host. Set OSVERSION=<n> or ARCH=<arch>."

if ! pveam list "$TEMPLATE_STORE" 2>/dev/null | grep -q "$TEMPLATE"; then
  info "Downloading $TEMPLATE"
  pveam download "$TEMPLATE_STORE" "$TEMPLATE" >/dev/null \
    || die "Failed to download template $TEMPLATE."
fi
msg "Template ready: $TEMPLATE"

# --- create ----------------------------------------------------------------

info "Creating LXC $CTID ($HOSTNAME_)"
pct create "$CTID" "${TEMPLATE_STORE}:vztmpl/${TEMPLATE}" \
  --hostname "$HOSTNAME_" \
  --cores "$CPU" \
  --memory "$RAM" \
  --rootfs "${STORAGE}:${DISK}" \
  --net0 "name=eth0,bridge=${BRIDGE},ip=dhcp" \
  --unprivileged "$UNPRIVILEGED" \
  --features nesting=1 \
  --onboot 1 \
  --tags "arr;emulation" \
  >/dev/null || die "pct create failed."
msg "Created LXC $CTID"

pct start "$CTID" >/dev/null || die "Container $CTID would not start."

# Wait for the network rather than guessing with a sleep: apt fails in a way
# that looks like a broken mirror when DNS is simply not up yet.
info "Waiting for network"
for _ in $(seq 1 30); do
  if pct exec "$CTID" -- getent hosts github.com >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
pct exec "$CTID" -- getent hosts github.com >/dev/null 2>&1 \
  || die "Container $CTID has no working DNS. Check the bridge and DHCP."
msg "Network up"

# --- install ---------------------------------------------------------------

info "Installing dependencies (this takes a minute)"
pct exec "$CTID" -- bash -c "
  set -e
  export DEBIAN_FRONTEND=noninteractive
  # pct exec hands the caller's LANG to a container that has generated no
  # locales, so apt and perl answer with twenty lines of warning that read
  # like a failure. C.UTF-8 always exists and is not one of the ones being
  # complained about.
  export LANG=C.UTF-8 LC_ALL=C.UTF-8
  apt-get update -qq
  # libarchive-tools provides bsdtar, which reads the .7z and .rar archives the
  # disc platforms ship as. Without it every PlayStation, PS2 and Wii import
  # fails on a format it cannot open. Debian's GNU tar is not a substitute.
  apt-get install -y -qq python3-venv python3-pip curl ca-certificates \
    libarchive-tools git >/dev/null
" || die "Dependency install failed inside container $CTID."
msg "Dependencies installed"

# Latest release, falling back to main. A repo with no published release is a
# normal state for a fork or a fresh clone, and 'no releases' should not read
# as 'install is broken'.
info "Fetching $APP"
pct exec "$CTID" -- bash -c "
  set -e
  mkdir -p /opt/romarr
  answer=\$(curl -fsSL https://api.github.com/repos/${REPO}/releases/latest 2>/dev/null || true)
  url=\$(echo \"\$answer\" | grep -o '\"tarball_url\": *\"[^\"]*\"' | head -1 | cut -d'\"' -f4 || true)
  tag=\$(echo \"\$answer\" | grep -o '\"tag_name\": *\"[^\"]*\"' | head -1 | cut -d'\"' -f4 || true)
  revision=
  main_archive() {
    tag=
    revision=\$(timeout 15s git ls-remote https://github.com/${REPO}.git refs/heads/main 2>/dev/null | cut -f1 || true)
    if [[ \$revision =~ ^[0-9a-f]{40}$ ]]; then
      url=https://github.com/${REPO}/archive/\$revision.tar.gz
    else
      revision=
      url=https://github.com/${REPO}/archive/refs/heads/main.tar.gz
    fi
  }
  if [ -z \"\$url\" ]; then
    # Say which of the two it was. The release API is unauthenticated here and
    # GitHub rate-limits it at 60/hour per IP, so a host that has been busy
    # gets an answer indistinguishable from 'this repo has no releases' -- and
    # 'no published release' would then be a lie printed with confidence.
    if echo \"\$answer\" | grep -qi 'rate limit'; then
      echo 'GitHub rate-limited the release lookup; using main'
    else
      echo 'no published release; using main'
    fi
    main_archive
  fi
  curl -fsSL \"\$url\" -o /tmp/romarr.tar.gz
  tar -xzf /tmp/romarr.tar.gz -C /opt/romarr --strip-components=1
  rm -f /tmp/romarr.tar.gz

  # Refuse to leave an unauthenticated ROMarr on somebody's network.
  #
  # The published release can lag main by a long way -- v0.7.0 was tagged
  # before authentication existed at all, so installing 'latest' produced an
  # install whose API was open to anyone who could reach the port, on a service
  # that queues downloads and writes to the filesystem. An installer that
  # quietly does that is worse than one that fails.
  if [ ! -f /opt/romarr/romarr/auth.py ]; then
    echo 'release predates authentication; using main instead'
    rm -rf /opt/romarr/romarr
    main_archive
    curl -fsSL \"\$url\" \
      -o /tmp/romarr.tar.gz
    tar -xzf /tmp/romarr.tar.gz -C /opt/romarr --strip-components=1
    rm -f /tmp/romarr.tar.gz
  fi
  test -f /opt/romarr/romarr/auth.py
  if [[ \$tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?$ ]]; then
    printf '__version__ = \"%s\"\n' \"\${tag#v}\" > /opt/romarr/romarr/_version.py
  elif [[ -n \$revision && '${REPO}' == 'BlizzHacker/romarr' ]]; then
    printf '%s\n' 'romarr_build_kind = \"development\"' 'romarr_source_ref = \"refs/heads/main\"' \
      'romarr_source_repository = \"BlizzHacker/romarr\"' \"romarr_source_revision = '\$revision'\" \
      > /opt/romarr/romarr/_build_info.py
  fi
" || die "Could not download an authenticated build of $APP from ${REPO}."
msg "Fetched $APP"

info "Creating virtualenv"
pct exec "$CTID" -- bash -c '
  set -euo pipefail
  cd /opt/romarr
  python3 -m venv .venv
  ./.venv/bin/pip install --quiet --upgrade pip
  # ROM Hub, the plugin host behind the Plugins tab, has no releases; install the
  # commit pinned in locks/alpine-runtime.in (or Dockerfile on older releases), so
  # the LXC matches the Docker image.
  # It needs Python 3.12; ROMarr itself runs on 3.11 (OSVERSION=12), so an
  # older interpreter installs ROMarr without it rather than not at all.
  if ./.venv/bin/python -c "import sys; sys.exit(sys.version_info < (3, 12))"; then
    rom_hub_spec=""
    for pin_file in locks/alpine-runtime.in Dockerfile; do
      [[ -f "$pin_file" ]] || continue
      rom_hub_spec=$(sed '/^[[:space:]]*#/d' "$pin_file" | grep -om1 "rom-hub @ https[:]//[^\"[:space:]]*" || true)
      [[ -n "$rom_hub_spec" ]] && break
    done
    if [[ -z "$rom_hub_spec" ]]; then
      echo "  No supported ROM Hub pin found in locks/alpine-runtime.in or Dockerfile." >&2
      exit 1
    fi
    ./.venv/bin/pip install --quiet -r requirements.txt "$rom_hub_spec"
  else
    echo "  Python is older than 3.12: installing without ROM Hub, so the Plugins tab stays off."
    ./.venv/bin/pip install --quiet -r requirements.txt
  fi
' || die "Python environment setup failed."
msg "Virtualenv ready"

# ROMarr starts and serves its UI with none of these reachable, and the
# Settings pages say which are missing -- a first run is never a blank failure.
# Authentication is deliberately not pre-set: the first visit to the web UI
# asks for a password, which is how the install gets claimed.
pct exec "$CTID" -- bash -c "
cat >/opt/romarr/.env <<'ENVEOF'
PROWLARR_URL=
PROWLARR_API_KEY=

QBITTORRENT_URL=
QBITTORRENT_USER=
QBITTORRENT_PASS=

LIBRARY_KIND=romm
LIBRARY_URL=
LIBRARY_USERNAME=
LIBRARY_PASSWORD=

# Where imported ROMs are filed. This must be a path your library server also
# scans, or the import succeeds and the game never appears.
LIBRARY_PATH=${ROM_PATH}
ROMARR_DATA=/opt/romarr/romarr.json
ROMARR_BACKENDS_DIR=/opt/romarr/backends
ROMARR_PORT=${APP_PORT}
LOG_LEVEL=INFO
ENVEOF
chmod 600 /opt/romarr/.env
mkdir -p ${ROM_PATH} /opt/romarr/backends
"

info "Creating service"
pct exec "$CTID" -- bash -c "
cat >/etc/systemd/system/romarr.service <<'SVCEOF'
[Unit]
Description=ROMarr - the *arr for games
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/romarr
EnvironmentFile=/opt/romarr/.env
Environment=ROMARR_INSTALL_METHOD=lxc
ExecStart=/opt/romarr/.venv/bin/python -m romarr
Restart=on-failure
RestartSec=10

# It reads indexers and writes ROMs into one directory; nothing else on the
# filesystem is any of its business.
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/romarr ${ROM_PATH}

[Install]
WantedBy=multi-user.target
SVCEOF
systemctl daemon-reload
systemctl enable -q --now romarr
"
msg "Service created"

# --- prove it actually came up ---------------------------------------------

info "Waiting for $APP to answer"
UP=0
for _ in $(seq 1 30); do
  if pct exec "$CTID" -- curl -fsS -o /dev/null \
       "http://127.0.0.1:${APP_PORT}/api/health" 2>/dev/null; then
    UP=1
    break
  fi
  sleep 2
done

IP=$(pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}')

if [[ "$UP" -ne 1 ]]; then
  echo
  die "$APP was installed but is not answering on port ${APP_PORT}.
   Look at:  pct exec ${CTID} -- journalctl -u romarr -n 50 --no-pager"
fi

# Say which version is now running. "Installed" without a version is a report
# nobody can check against a changelog, and this installer deliberately falls
# back from the latest release to main, so which of the two you got matters.
VERSION=$(pct exec "$CTID" -- sed -n 's/^VERSION = "\(.*\)"/\1/p' \
  /opt/romarr/romarr/app.py 2>/dev/null | head -1)

echo
msg "${APP} ${VERSION:-(version unreadable)} is up"
echo -e " ${GN}➜${CL} http://${IP}:${APP_PORT}"  # NOSONAR - local LXC console banner only
echo -e " ${YW}The first visit asks you to set a password.${CL}"
echo
echo -e " Installed at:  /opt/romarr        Settings:  /opt/romarr/.env"
echo -e " State:         /opt/romarr/romarr.json   ${YW}(back this up -- it holds the API key and password)${CL}"
echo -e " ROMs:          ${ROM_PATH}"
echo -e " Logs:          pct exec ${CTID} -- journalctl -u romarr -f"
echo
echo -e " Update later:  pct exec ${CTID} -- bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/${REPO}/main/proxmox/ct/update.sh)\""
