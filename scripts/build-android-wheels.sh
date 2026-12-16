#!/usr/bin/env bash
# Build the compiled Python package ROM Hub plugins need on Android.
#
# ROM Hub, and every plugin, is built on pydantic, whose core is a Rust
# extension (pydantic-core). PyPI ships no Android wheel for it and
# Chaquopy's package index has none either, so the app cannot install ROM Hub
# without one. This cross-compiles the pinned pydantic-core release for each
# ABI the app ships, against the exact libpython Chaquopy puts in the app, and
# writes one wheel per ABI for app/build.gradle's pip to install.
#
#   scripts/build-android-wheels.sh [OUT_DIR]     (default desktop/android/wheels)
#   scripts/build-android-wheels.sh --prepare-targets CACHE_DIR
#   scripts/build-android-wheels.sh --target-cache-key
#   ROMARR_ANDROID_TARGET_CACHE reuses hash-verified target archives.
#
# Needs: the Android NDK (ANDROID_NDK_HOME, or ANDROID_NDK_LATEST_HOME as on
# GitHub's runners), rustup, curl, unzip, and Python 3 as ROMARR_BUILD_PYTHON
# or python3. Every download is checked against the hash recorded here.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The app's minSdk (app/build.gradle), and the Python Chaquopy 17.2.0 embeds.
api=24
chaquopy_target=3.13.16-0
pydantic_core=2.50.5
pydantic_core_sha256=1e740886083ff95530d694e6a3f09ed914bcf92a496d16acd307c6c3484fc36d
declare -A target_sha256=(
  [arm64-v8a]=fae8cfd4d3910b6f978b22279fe820c0c6ba49d0ea20f7b106aa6130f1c8f355
  [x86_64]=77a6a3325aff0a171c36c11c8c3b2204a53783a3d42c29cff10a5ddecee5bfb6
)
declare -A triple=([arm64-v8a]=aarch64-linux-android [x86_64]=x86_64-linux-android)

if [[ "${1:-}" == --target-cache-key ]]; then
  printf '%s\n' "$chaquopy_target" "${target_sha256[arm64-v8a]}" "${target_sha256[x86_64]}" |
    sha256sum | cut -d ' ' -f 1
  exit
fi

work="$(mktemp -d)"
stage=""
trap 'rm -rf -- "$work"; if [[ -n "$stage" ]]; then rm -f -- "$stage"; fi' EXIT

fetch() {  # url sha256 dest [curl options...]
  local url="$1" checksum="$2" destination="$3"
  shift 3
  printf 'Downloading %s\n' "$url"
  curl --proto '=https' --proto-redir '=https' --fail --silent \
    --show-error --location --output "$destination" "$@" "$url" || return 1
  printf '%s  %s\n' "$checksum" "$destination" | sha256sum --check --quiet ||
    { printf 'Hash mismatch for %s.\n' "$url" >&2; return 1; }
}

prepare_target() {
  local abi="$1" directory="$2" archive target_path
  archive="$directory/target-$chaquopy_target-$abi.zip"
  if [[ -f "$archive" && ! -L "$archive" ]] &&
      printf '%s  %s\n' "${target_sha256[$abi]}" "$archive" | sha256sum --check --status; then
    printf 'Using verified Chaquopy target for %s\n' "$abi"
    return
  fi
  target_path="com/chaquo/python/target/$chaquopy_target/${archive##*/}"
  # Stage on the cache filesystem; publish only after digest verification.
  stage="$(mktemp -- "$directory/.target.XXXXXXXX")"
  # curl retries transient errors once and honors Maven Central Retry-After.
  fetch "https://repo.maven.apache.org/maven2/$target_path" \
    "${target_sha256[$abi]}" "$stage" \
    --retry 1 --retry-delay 60 --retry-max-time 180 --connect-timeout 20 --max-time 90
  mv -fT -- "$stage" "$archive"
  stage=""
}

if [[ "${1:-}" == --prepare-targets ]]; then
  target_directory="${2:?Set a directory for the verified Chaquopy archives}"
  mkdir -p -- "$target_directory"
  prepare_target arm64-v8a "$target_directory"
  prepare_target x86_64 "$target_directory"
  exit
fi

out="$(mkdir -p "${1:-$root/desktop/android/wheels}" && cd "${1:-$root/desktop/android/wheels}" && pwd)"
python="${ROMARR_BUILD_PYTHON:-python3}"
ndk="${ANDROID_NDK_HOME:-${ANDROID_NDK_LATEST_HOME:-}}"
[ -n "$ndk" ] && [ -d "$ndk/toolchains/llvm/prebuilt" ] || {
  echo "Set ANDROID_NDK_HOME to an Android NDK (r26 or newer)." >&2; exit 1; }
host="$(ls "$ndk/toolchains/llvm/prebuilt" | head -n1)"
bin="$ndk/toolchains/llvm/prebuilt/$host/bin"

target_directory="${ROMARR_ANDROID_TARGET_CACHE:-$work/targets}"
mkdir -p -- "$target_directory"

fetch "https://files.pythonhosted.org/packages/source/p/pydantic-core/pydantic_core-$pydantic_core.tar.gz" \
  "$pydantic_core_sha256" "$work/pydantic_core.tar.gz" --retry 4
mkdir "$work/sdist"
tar -xzf "$work/pydantic_core.tar.gz" -C "$work/sdist"
src="$work/sdist/pydantic_core-$pydantic_core"

for abi in arm64-v8a x86_64; do
  t="${triple[$abi]}"
  if ls "$out"/pydantic_core-"$pydantic_core"-cp313-cp313-android_"$api"_"${abi//-/_}".whl >/dev/null 2>&1; then
    echo "pydantic-core $pydantic_core for $abi is already built"; continue
  fi
  prepare_target "$abi" "$target_directory"
  mkdir -p "$work/python-$abi"
  unzip -q -j "$target_directory/target-$chaquopy_target-$abi.zip" "jniLibs/$abi/libpython3.13.so" -d "$work/python-$abi"

  # Tell PyO3 exactly which Python it builds for, rather than letting it guess
  # while cross-compiling: CPython 3.13, linked against the app's libpython
  # (Android requires an extension to name the library it needs).
  cat > "$work/pyo3-$abi.cfg" <<EOF
implementation=CPython
version=3.13
shared=true
abi3=false
lib_name=python3.13
lib_dir=$work/python-$abi
pointer_width=64
build_flags=
suppress_build_script_link_lines=false
EOF

  rustup target add "$t" >/dev/null
  upper="$(echo "$t" | tr 'a-z-' 'A-Z_')"
  # 16 KB pages: Android 15 devices can use them, and Google Play requires
  # every native library in an app to be aligned for them.
  env "CARGO_TARGET_${upper}_LINKER=$bin/${t}${api}-clang" \
      "CARGO_TARGET_${upper}_RUSTFLAGS=-C link-arg=-Wl,-z,max-page-size=16384" \
      "CC_${t//-/_}=$bin/${t}${api}-clang" \
      "AR_${t//-/_}=$bin/llvm-ar" \
      PYO3_CONFIG_FILE="$work/pyo3-$abi.cfg" \
      PYO3_BUILD_EXTENSION_MODULE=1 \
      CARGO_TARGET_DIR="$work/target" \
      cargo build --locked --release --lib --target "$t" --manifest-path "$src/Cargo.toml"
  library="$work/target/$t/release/lib_pydantic_core.so"
  "$bin/llvm-strip" --strip-unneeded "$library"
  "$python" -I "$root/scripts/android_wheel.py" "$src" "$library" "$abi" "$api" "$out"
done
ls -l "$out"
