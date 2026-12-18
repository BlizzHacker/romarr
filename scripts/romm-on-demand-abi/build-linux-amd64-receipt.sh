#!/usr/bin/env bash
# Build-only native ABI receipt; no installer, runtime pin, or publication.
set -euo pipefail
umask 077
if [[ "$#" != 3 || "$(id -u)" == 0 || "$(uname -m)" != x86_64 ]]; then
  echo "Usage (unprivileged Ubuntu 24.04 x86_64): $0 SOURCE.tar.gz DEB_DIR NEW_OUTPUT_DIR" >&2
  exit 2
fi
if ! grep -qx 'VERSION_ID="24.04"' /etc/os-release || ! grep -qx 'ID=ubuntu' /etc/os-release; then
  echo "Expected Ubuntu 24.04" >&2
  exit 2
fi
archive=$(realpath "$1")
packages=$(realpath "$2")
out=$(realpath -m "$3")
recipe=$(cd "$(dirname "$0")" && pwd)
source_sha=b572f7e25e4dce4e8b655a88ad386a446886097d4c5428ef81753a918c411efd
source_commit=d2967c60596eba4451b16b88ba9c0f2bf56d0b78
if [[ -e "$out" || -L "$out" ]]; then
  echo "Output must be new" >&2
  exit 2
fi
build=$(mktemp -d)
trap 'rm -rf -- "$build"' EXIT
mkdir "$build/debs" "$build/src" "$build/sysroot" "$build/package"
cp -- "$archive" "$build/source.tar.gz"
printf '%s  %s\n' "$source_sha" "$build/source.tar.gz" | sha256sum --check
while read -r digest file; do
  [[ "$digest" =~ ^[a-f0-9]{64}$ && "$file" =~ ^[.]/[a-zA-Z0-9._+~%:-]+[.]deb$ ]]
  cp -- "$packages/$file" "$build/debs/$file"
done < "$recipe/ubuntu-24.04-inputs.sha256"
(
  cd "$build/debs"
  sha256sum --strict --check "$recipe/ubuntu-24.04-inputs.sha256"
  for p in ./*.deb; do
    dpkg-deb --extract "$p" "$build/sysroot"
  done
)
tar --extract --gzip --file "$build/source.tar.gz" --directory "$build/src" --strip-components=1
sys="$build/sysroot"
[[ -e "$sys/lib" ]] || ln -s usr/lib "$sys/lib"
[[ -e "$sys/lib64" ]] || ln -s usr/lib64 "$sys/lib64"
ln -s x86_64-linux-gnu-ld "$sys/usr/bin/ld"
ln -s x86_64-linux-gnu-as "$sys/usr/bin/as"
lib="$build/package/libromm.so.1.1.0"
(
  cd "$build/src"
  env -i PATH=/usr/bin:/bin HOME="$build" LC_ALL=C SOURCE_DATE_EPOCH=1780000000 \
    LD_LIBRARY_PATH="$sys/usr/lib/x86_64-linux-gnu" \
    "$sys/usr/bin/x86_64-linux-gnu-g++-13" --sysroot="$sys" -B"$sys/usr/bin/" \
    "-ffile-prefix-map=$build=/usr/src/romarr-native-build" \
    -fPIC -fvisibility=hidden -fvisibility-inlines-hidden -DROMM_SHARED -DROMM_BUILDING_LIBRARY \
    -std=c++17 -O2 -shared -Wl,--version-script=src/exports.map -Wl,-soname,libromm.so.1 \
    -Iinclude src/http.cpp src/romm_api.cpp src/settings.cpp src/storage.cpp \
    src/credentials.cpp src/protocol.cpp src/connection.cpp src/catalog.cpp \
    src/catalog_sync.cpp src/streaming.cpp src/version.cpp src/engine.cpp \
    -o "$lib" -lcurl -lsqlite3 -lcrypto -pthread
)
readelf -d "$lib" > "$build/dynamic"
if grep -Eq '\((RPATH|RUNPATH)\)' "$build/dynamic"; then
  echo "Refusing non-system runtime search paths" >&2
  exit 1
fi
grep -q '(SONAME).*\[libromm.so.1\]' "$build/dynamic"
readelf --dyn-syms -W "$lib" > "$build/symbols"
grep -q 'GLOBAL .*romm_abi_version$' "$build/symbols"
cp -- "$build/src/LICENSE" "$build/package/LICENSE.RomM-On-Demand"
cp -- "$recipe/ubuntu-24.04-inputs.sha256" "$build/package/BUILD-INPUTS.sha256"
cat > "$build/package/NOTICE.txt" <<'NOTICE'
RomM-On-Demand native library, Linux x86_64 ABI 1.
Copyright and MIT license: see LICENSE.RomM-On-Demand.
Upstream project and attribution: https://github.com/joonboi/RomM-On-Demand
The output is a build demonstration, not a ROMarr installer or a release.
Ubuntu build and test inputs are listed separately; none of those packages,
the mGBA core, or any game/BIOS files are distributed by this recipe.
Runtime dependencies use system loader paths. No production approval is set.
NOTICE
{
  printf 'format=romarr-native-build-receipt-v1\n'
  printf 'source_commit=%s\nsource_archive_sha256=%s\n' "$source_commit" "$source_sha"
  printf 'compiler=Ubuntu x86_64-linux-gnu-g++-13 13.3.0-6ubuntu2~24.04.1\n'
  printf 'target=linux-x86_64 abi=1\n'
  printf 'native_library_sha256=%s\n' "$(sha256sum "$lib" | cut -d ' ' -f 1)"
  printf 'dependency_lock_sha256=%s\n' "$(sha256sum "$recipe/ubuntu-24.04-inputs.sha256" | cut -d ' ' -f 1)"
  printf 'recipe_sha256=%s\n' "$(sha256sum "$recipe/build-linux-amd64-receipt.sh" | cut -d ' ' -f 1)"
  grep '(NEEDED)' "$build/dynamic" | sed -n 's/.*\[\([^]]*\)\]/needed=\1/p'
} > "$build/package/BUILD-RECEIPT.txt"
(
  cd "$build/package"
  sha256sum BUILD-INPUTS.sha256 BUILD-RECEIPT.txt LICENSE.RomM-On-Demand NOTICE.txt libromm.so.1.1.0 > SHA256SUMS
)
mkdir "$out"
cp -- "$build/package/"* "$out/"
printf 'Build-only native receipt written to %s\n' "$out"
