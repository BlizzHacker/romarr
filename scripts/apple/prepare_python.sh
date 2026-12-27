#!/usr/bin/env bash
# Downloads pinned BeeWare Python-Apple-support (PEP 730 CPython 3.13) xcframeworks
# for iOS and macOS and stages the embedded ROMarr + ROM Hub Python runtime.
set -euo pipefail

PY_TAG="3.13-b19"
IOS_URL="https://github.com/beeware/Python-Apple-support/releases/download/${PY_TAG}/Python-3.13-iOS-support.b19.tar.gz"
IOS_SHA256="f1d27dc103e12726381d23e564dca490ebd5ded1ef3d207dce8cdd2deff1dbb7"
MAC_URL="https://github.com/beeware/Python-Apple-support/releases/download/${PY_TAG}/Python-3.13-macOS-support.b19.tar.gz"
MAC_SHA256="46b5089960774ade0d027a6be2c6357af2fd3fc9946ffbe66bf68bb252c7fb38"
ROM_HUB_COMMIT="da5a1811bac2e477e87bdb026f311d3ff9cf834f"
ROM_HUB_URL="https://codeload.github.com/BlizzHacker/rom-hub/tar.gz/${ROM_HUB_COMMIT}"
ROM_HUB_SHA256="b9729989e905826ae0ae3db6b0d38b6fc228d8ea806298757af42eb3875de3fb"

root=$(cd "$(dirname "$0")/../.." && pwd)
gen="$root/desktop/apple/Generated"
cache="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/romarr-apple-python-${PY_TAG}"
mkdir -p "$cache" "$gen/Vendor/iOS" "$gen/Vendor/macOS"

fetch_support() {
  local label="$1" url="$2" expected="$3" dest="$4"
  local archive="$cache/${label}.tar.gz"
  if [[ ! -d "$dest/Python.xcframework" ]]; then
    if [[ ! -f "$archive" ]]; then
      echo "Downloading Python 3.13 ${label} support..."
      curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 30 -o "$archive" "$url"
    fi
    echo "${expected}  ${archive}" | shasum -a 256 -c - > /dev/null \
      || { echo "::error::SHA-256 mismatch for ${label} Python support" >&2; rm -f "$archive"; exit 1; }
    rm -rf "$dest"
    mkdir -p "$dest"
    tar -xzf "$archive" -C "$dest"
  fi
  if [[ ! -d "$dest/Python.xcframework" ]]; then
    echo "::error::Python.xcframework missing in ${dest}" >&2
    exit 1
  fi
}

fetch_support "iOS" "$IOS_URL" "$IOS_SHA256" "$gen/Vendor/iOS"
fetch_support "macOS" "$MAC_URL" "$MAC_SHA256" "$gen/Vendor/macOS"

# Strip build-time object/archive files (e.g. config-3.13-darwin/python.o) and unused
# standalone helper executables (Resources/Python.app, bin/python3.*) from macOS
# Python.xcframework; Mac App Store export rejects unlinked .o files and unsandboxed helpers.
find "$gen/Vendor/macOS/Python.xcframework" -type d -name 'config-*-darwin' -exec rm -rf {} + 2>/dev/null || true
find "$gen/Vendor/macOS/Python.xcframework" -type d -name 'Python.app' -exec rm -rf {} + 2>/dev/null || true
find "$gen/Vendor/macOS/Python.xcframework" -type d -name 'bin' -exec rm -rf {} + 2>/dev/null || true
find "$gen/Vendor/macOS/Python.xcframework" -type f \( -name '*.o' -o -name '*.a' \) -delete 2>/dev/null || true

# Stage pure-Python ROMarr application + dependencies into Generated/python-app
app_dir="$gen/python-app"
rm -rf "$app_dir"
mkdir -p "$app_dir/site-packages"

# Exclude modular downloader client adapters from the Apple App Store bundle so iOS/macOS
# ships without built-in downloader adapters (macOS can install downloader plugins via ROM Hub).
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' \
  --exclude 'dl_*.py' \
  "$root/romarr/" "$app_dir/romarr/"
cp "$root/desktop/apple/Resources/apple_backend.py" "$app_dir/apple_backend.py"

if find "$app_dir/romarr" -maxdepth 1 -name 'dl_*.py' | grep -q .; then
  echo "::error::Modular downloader adapters (dl_*.py) must not be bundled in Apple App Store payload" >&2
  exit 1
fi

CHARSET_NORMALIZER_USE_MYPYC=0 python3 -m pip install --isolated --no-cache-dir --quiet \
  --no-compile --no-binary charset-normalizer --require-hashes \
  --target "$app_dir/site-packages" \
  -r "$root/locks/apple-runtime.txt"

# Bundle checksum-verified ROM Hub (pure Python) so standalone macOS has full plugin & hub support
rom_hub_archive="$cache/rom-hub-${ROM_HUB_COMMIT}.tar.gz"
if [[ ! -f "$rom_hub_archive" ]]; then
  curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 30 -o "$rom_hub_archive" "$ROM_HUB_URL"
fi
echo "${ROM_HUB_SHA256}  ${rom_hub_archive}" | shasum -a 256 -c - > /dev/null \
  || { echo "::error::SHA-256 mismatch for ROM Hub archive" >&2; rm -f "$rom_hub_archive"; exit 1; }
rom_hub_stage="$cache/rom-hub-src"
rm -rf "$rom_hub_stage"
mkdir -p "$rom_hub_stage"
tar -xzf "$rom_hub_archive" -C "$rom_hub_stage"
rom_hub_pkg=$(find "$rom_hub_stage" -maxdepth 3 -type d -name 'rom_hub' | head -n 1)
if [[ -n "$rom_hub_pkg" ]]; then
  rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' \
    "$rom_hub_pkg/" "$app_dir/site-packages/rom_hub/"
fi

# Strip compiled native binaries (.so/.dylib), CLI shims, and bytecode caches.
# App Store Connect rejects standalone Mach-O binaries inside python-app/site-packages/ (error 90171).
find "$app_dir" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$app_dir" -type f \( -name '*.pyc' -o -name '*.so' -o -name '*.dylib' \) -delete 2>/dev/null || true
rm -rf "$app_dir/site-packages/bin"

if find "$app_dir" -type f \( -name '*.so' -o -name '*.dylib' \) | grep -q .; then
  echo "::error::Native .so/.dylib binaries remain inside $app_dir" >&2
  exit 1
fi

# Both app bundles look up python-app by basename. Only macOS gets ROM Hub.
ios="$gen/iOS/python-app"
mkdir -p "$ios"
rsync -a --delete --delete-excluded --exclude 'rom_hub' --exclude 'dl_*.py' "$app_dir/" "$ios/"
if find "$ios" \( -name rom_hub -o -name 'dl_*.py' \) -print -quit | grep -q .; then
  echo "::error::Unexpected downloader or ROM Hub in iOS bundle" >&2
  exit 1
fi
echo "Prepared Apple standalone Python runtime in $gen"
