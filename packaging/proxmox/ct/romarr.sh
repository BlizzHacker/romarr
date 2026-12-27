#!/usr/bin/env bash
_CS_DEFAULT_URL="https://raw.githubusercontent.com/community-scripts/DevScripts/main"
_cs_boot="${COMMUNITY_SCRIPTS_CORE_DIR:-$(dirname "${BASH_SOURCE[0]}")/../../core}/core/build.func"
source "$_cs_boot" 2>/dev/null || source <(curl -fsSL "${COMMUNITY_SCRIPTS_CORE_URL:-https://raw.githubusercontent.com/community-scripts/core/main}/core/build.func")
# Copyright (c) 2021-2026 community-scripts ORG
# Author: BlizzHacker
# License: MIT | https://github.com/community-scripts/DevScripts/raw/main/LICENSE
# Source: https://github.com/BlizzHacker/romarr

APP="ROMarr"
var_tags="${var_tags:-arr;games;emulation}"
var_cpu="${var_cpu:-1}"
var_ram="${var_ram:-512}"
var_disk="${var_disk:-4}"
var_os="${var_os:-debian}"
var_version="${var_version:-13}"
#var_arm64="${var_arm64:-no}" # unset = ask the user; set yes/no only when verified
var_unprivileged="${var_unprivileged:-1}"

header_info "$APP"
variables
color
catch_errors

function update_script() {
  header_info
  check_container_storage
  check_container_resources

  if [[ ! -d /opt/romarr ]]; then
    msg_error "No ${APP} Installation Found!"
    exit
  fi

  if check_for_gh_release "romarr" "BlizzHacker/romarr"; then
    local backup_dir=""
    backup_dir=$(mktemp -d)
    restore_romarr() {
      local reason="$1"
      if [[ -n "$backup_dir" && -d "${backup_dir}/romarr" ]]; then
        rm -rf /opt/romarr
        mv "${backup_dir}/romarr" /opt/romarr
        if [[ -f "${backup_dir}/.romarr" ]]; then
          mv "${backup_dir}/.romarr" ~/.romarr
        fi
      fi
      rm -rf "$backup_dir"
      systemctl start romarr 2>/dev/null || true
      msg_error "$reason"
      exit 1
    }

    msg_info "Stopping Service"
    systemctl stop romarr
    msg_ok "Stopped Service"

    cp -a /opt/romarr "${backup_dir}/romarr"
    [[ -f ~/.romarr ]] && cp -a ~/.romarr "${backup_dir}/.romarr"

    CLEAN_INSTALL=1 fetch_and_deploy_gh_release "romarr" "BlizzHacker/romarr" "tarball"
    PYTHON_VERSION="3.13" setup_uv

    msg_info "Updating ROMarr"
    ROM_HUB_SPEC=""
    for pin_file in /opt/romarr/locks/alpine-runtime.in /opt/romarr/Dockerfile; do
      [[ -f "$pin_file" ]] || continue
      ROM_HUB_SPEC=$(sed '/^[[:space:]]*#/d' "$pin_file" | grep -om1 'rom-hub @ https[:]//[^"[:space:]]*' || true)
      [[ -n "$ROM_HUB_SPEC" ]] && break
    done
    if [[ -z "$ROM_HUB_SPEC" ]]; then
      restore_romarr "Could not find a supported ROM Hub pin in locks/alpine-runtime.in or Dockerfile; restored previous ROMarr build."
    fi
    if ! $STD uv venv --python 3.13 /opt/romarr/.venv \
      || ! $STD uv pip install --python /opt/romarr/.venv/bin/python -r /opt/romarr/requirements.txt "$ROM_HUB_SPEC"; then
      restore_romarr "Dependency update failed; restored previous ROMarr build."
    fi
    cat <<EOF >/opt/romarr/romarr/_version.py
__version__ = "$(cat ~/.romarr)"
EOF
    rm -rf "$backup_dir"
    msg_ok "Updated ROMarr"

    msg_info "Starting Service"
    systemctl start romarr
    msg_ok "Started Service"
    msg_ok "Updated successfully!"
  fi
  exit
}

start
build_container
description

msg_ok "Completed Successfully!\n"
echo -e "${CREATING}${GN}${APP} setup has been successfully initialized!${CL}"
echo -e "${INFO}${YW}Access it using the following URL:${CL}"
echo -e "${GATEWAY}${BGN}http://${IP}:6868${CL}"  # NOSONAR - local LXC console banner only
