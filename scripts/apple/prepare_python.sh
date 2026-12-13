#!/usr/bin/env bash
# Downloads pinned BeeWare Python-Apple-support (PEP 730 CPython 3.13) xcframeworks
# for iOS and macOS and stages the embedded ROMarr + ROM Hub Python runtime.
set -euo pipefail

PY_TAG="3.13-b19"
IOS_URL="https://github.com/beeware/Python-Apple-support/releases/download/${PY_TAG}/Python-3.13-iOS-support.b19.tar.gz"
IOS_SHA256="f1d27dc103e12726381d23e564dca490ebd5ded1ef3d207dce8cdd2deff1dbb7"
MAC_URL="https://github.com/beeware/Python-Apple-support/releases/download/${PY_TAG}/Python-3.13-macOS-support.b19.tar.gz"
MAC_SHA256="46b5089960774ade0d027a6be2c6357af2fd3fc9946ffbe66bf68bb252c7fb38"

root=$(cd "$(dirname "$0")/../.." && pwd)
gen="$root/desktop/apple/Generated"
cache="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/romarr-apple-python-${PY_TAG}"
mkdir -p "$cache" "$gen/Vendor/iOS" "$gen/Vendor/macOS"

fetch_support() {
  local label="$1" url="$2" expected="$3" dest="$4"
  local archive="$cache/${label}.tar.gz"
  if [ ! -d "$dest/Python.xcframework" ]; then
    if [ ! -f "$archive" ]; then
      echo "Downloading Python 3.13 ${label} support..."
      curl -fsSL --retry 3 --connect-timeout 30 -o "$archive" "$url"
    fi
    echo "${expected}  ${archive}" | shasum -a 256 -c - > /dev/null \
      || { echo "::error::SHA-256 mismatch for ${label} Python support" >&2; rm -f "$archive"; exit 1; }
    rm -rf "$dest"
    mkdir -p "$dest"
    tar -xzf "$archive" -C "$dest"
  fi
  if [ ! -d "$dest/Python.xcframework" ]; then
    echo "::error::Python.xcframework missing in ${dest}" >&2
    exit 1
  fi
}

fetch_support "iOS" "$IOS_URL" "$IOS_SHA256" "$gen/Vendor/iOS"
fetch_support "macOS" "$MAC_URL" "$MAC_SHA256" "$gen/Vendor/macOS"

# Stage pure-Python ROMarr application + dependencies into Generated/python-app
app_dir="$gen/python-app"
rm -rf "$app_dir"
mkdir -p "$app_dir/site-packages"

rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' \
  "$root/romarr/" "$app_dir/romarr/"
cp "$root/desktop/apple/Resources/apple_backend.py" "$app_dir/apple_backend.py"

python3 -m pip install --quiet --no-compile --upgrade \
  --target "$app_dir/site-packages" \
  requests urllib3 certifi charset-normalizer idna \
  httpx httpcore h11 anyio sniffio \
  beautifulsoup4 soupsieve

# Bundle ROM Hub (pure Python) so standalone iOS/macOS has full plugin & hub support
python3 -m pip install --quiet --no-compile --no-deps \
  --target "$app_dir/site-packages" \
  "git+https://github.com/BlizzHacker/rom-hub.git" || true

# Strip any __pycache__ or dist-info bloat to keep the iOS/macOS bundle lean
find "$app_dir" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$app_dir" -type f -name '*.pyc' -delete 2>/dev/null || true

echo "Prepared Apple standalone Python runtime in $gen"
