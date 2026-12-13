# Microsoft Store CLI setup shared by msstore_publish.sh and store_health.sh. Source it.
# shellcheck shell=bash
# Reads MSSTORE_VERSION, MSSTORE_SHA256, MSSTORE_WIN_SHA256, RUNNER_TEMP and the
# AZURE_AD_* / SELLER_ID / PRODUCT_ID credentials.

# The Store API can update, delete and commit only submissions it created. One
# started in the Partner Center website blocks automation until a person submits
# or deletes it there; say exactly that instead of a stack trace.
STORE_BLOCKED_HINT="created through the API"

store_blocked() {
  die "A Microsoft Store submission started in the Partner Center website is blocking automated publishing. \
Open https://partner.microsoft.com/dashboard/products/$PRODUCT_ID/overview, then either \"Submit for certification\" or \"Delete submission\", and re-run this job. \
Do not start Store submissions in the website: every release creates its own."
}

# msstore with its output shown, failing clearly on a website-made draft.
store() {
  local out code
  set +e
  out=$(msstore "$@" 2>&1)
  code=$?
  set -e
  printf '%s\n' "$out"
  if grep -qF "$STORE_BLOCKED_HINT" <<<"$out"; then store_blocked; fi
  return "$code"
}

msstore_ready() {
  [[ $PRODUCT_ID =~ ^[A-Z0-9]{12}$ ]] || die "MS_STORE_PRODUCT_ID '$PRODUCT_ID' is not a 12-character Store product id."
  local tool="$RUNNER_TEMP/msstore"
  mkdir -p "$tool"
  local base="https://github.com/microsoft/msstore-cli/releases/download/v$MSSTORE_VERSION"
  case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*)
      # Windows keeps the CLI's credential in Credential Manager. On a Linux
      # runner the CLI needs a freedesktop secret service, which hosted runners lack.
      [ -n "${MSSTORE_WIN_SHA256:-}" ] || die "MSSTORE_WIN_SHA256 is not set."
      fetch_pinned "$base/MSStoreCLI-win-x64.zip" "$MSSTORE_WIN_SHA256" "$tool.zip"
      if command -v unzip >/dev/null 2>&1; then
        unzip -q -o "$tool.zip" -d "$tool"
      elif command -v pwsh >/dev/null 2>&1; then
        pwsh -NoProfile -Command "Expand-Archive -LiteralPath '$tool.zip' -DestinationPath '$tool' -Force"
      else
        powershell.exe -NoProfile -Command "Expand-Archive -LiteralPath '$tool.zip' -DestinationPath '$tool' -Force"
      fi
      ;;
    *)
      fetch_pinned "$base/MSStoreCLI-linux-x64.tar.gz" "$MSSTORE_SHA256" "$tool.tar.gz"
      tar -xzf "$tool.tar.gz" -C "$tool"
      ;;
  esac
  export PATH="$tool:$PATH" DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
  msstore reconfigure --tenantId "$AZURE_AD_TENANT_ID" --sellerId "$SELLER_ID" \
    --clientId "$AZURE_AD_APPLICATION_CLIENT_ID" --clientSecret "$AZURE_AD_APPLICATION_SECRET"
  # Read-only: proves the credentials reach this product before anything is changed.
  msstore apps get "$PRODUCT_ID" > /dev/null || die "The Azure AD app cannot read Store product $PRODUCT_ID."
}

# True when the product has a submission that was never committed.
store_has_open_draft() {
  grep -qiE '"status"[[:space:]]*:[[:space:]]*"PendingCommit"' <<<"$1"
}
