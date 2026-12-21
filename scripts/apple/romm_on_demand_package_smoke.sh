#!/usr/bin/env bash
# Developer-only ROMarr package/link smoke on a disposable macOS checkout.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
root=$PWD
engine_commit=d2967c60596eba4451b16b88ba9c0f2bf56d0b78
vcpkg_commit=48cfe1e0e928341709d97fc3d2eff10ad6262c96
stage=$(mktemp -d "${RUNNER_TEMP:?}/romarr-ios-demand.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
out="$RUNNER_TEMP/romarr-ios-demand-proof"
mkdir "$out"

checkout_exact() {
  local public_repo=$1 revision=$2 target=$3
  git init -q "$target"
  git -C "$target" fetch --no-tags --depth=1 "$public_repo" "$revision"
  git -C "$target" checkout -q --detach FETCH_HEAD
  [[ $(git -C "$target" rev-parse HEAD) == "$revision" ]]
}
checkout_exact https://github.com/joonboi/RomM-On-Demand "$engine_commit" "$stage/engine"
checkout_exact https://github.com/microsoft/vcpkg "$vcpkg_commit" "$stage/vcpkg"
export VCPKG_ROOT="$stage/vcpkg" VCPKG_DISABLE_METRICS=1 VCPKG_BINARY_SOURCES=clear
command -v cmake
command -v ninja
"$VCPKG_ROOT/bootstrap-vcpkg.sh" -disableMetrics
(cd "$stage/engine" && bash scripts/build-ios-engine.sh)
engine="$stage/engine/dist/ios"
[[ "$(cat "$engine/source-commit.txt")" == "$engine_commit" ]]
grep -Fq 'Apple SecTrust: enabled' "$engine/engine-build-info.txt"
slice="$engine/RomM-On-Demand.xcframework/ios-arm64"
[[ -f "$slice/libRomMOnDemand.a" ]]

# Leave the checked-out ROMarr source and production project unmodified.
git worktree add --detach "$stage/romarr" HEAD
trap 'git -C "$root" worktree remove --force "$stage/romarr"; rm -rf "$stage"' EXIT
cd "$stage/romarr"
python3 - "$slice" <<'PY'
from pathlib import Path
import json, sys

slice_dir = Path(sys.argv[1])
project = Path("desktop/apple/project.yml")
spec = project.read_text(encoding="utf-8")
needle = '        TARGETED_DEVICE_FAMILY: "1,2"'
assert spec.count(needle) == 1
settings = {
    "SWIFT_INCLUDE_PATHS": f"$(inherited) {slice_dir}/Headers",
    "OTHER_LDFLAGS": f"$(inherited) {slice_dir}/libRomMOnDemand.a -lc++ -lz -framework Security -framework CoreFoundation -framework SystemConfiguration",
}
project.write_text(spec.replace(needle, needle + "".join(
    f"\n        {key}: {json.dumps(value)}" for key, value in settings.items()
)), encoding="utf-8")
source = Path("desktop/apple/Sources/App/ROMarrApp.swift")
swift = source.read_text(encoding="utf-8")
assert swift.count("                localServer.startIfNeeded()") == 1
source.write_text(swift.replace("import SwiftUI\n", "import SwiftUI\n#if os(iOS)\nimport RomMOnDemand\n#endif\n", 1)
    .replace("                localServer.startIfNeeded()", """                #if os(iOS)
                // Build smoke only. No session, URL, cache or game is opened.
                precondition(romm_abi_version() == ROMM_ABI_VERSION)
                precondition(!String(cString: romm_version_string()).isEmpty)
                #endif
                localServer.startIfNeeded()""", 1), encoding="utf-8")
PY
bash scripts/apple/generate.sh
derived="$stage/derived"
xcodebuild -project desktop/apple/ROMarr.xcodeproj -scheme ROMarr-iOS -configuration Release \
  -destination 'generic/platform=iOS' -derivedDataPath "$derived" CODE_SIGNING_ALLOWED=NO \
  STRIP_INSTALLED_PRODUCT=NO COPY_PHASE_STRIP=NO DEPLOYMENT_POSTPROCESSING=NO build
app="$derived/Build/Products/Release-iphoneos/ROMarr.app"
[[ "$(plutil -extract CFBundleIdentifier raw -o - "$app/Info.plist")" == org.romarr.app ]]
[[ $(plutil -extract UIDeviceFamily.0 raw -o - "$app/Info.plist") == 1 ]]
[[ $(plutil -extract UIDeviceFamily.1 raw -o - "$app/Info.plist") == 2 ]]
xcrun lipo "$app/ROMarr" -verify_arch arm64
xcrun vtool -show-build "$app/ROMarr" > "$out/platform.txt"
grep -Eq '^[[:space:]]+platform IOS$' "$out/platform.txt"
xcrun nm "$app/ROMarr" > "$stage/app-symbols"
grep -E ' [Tt] _romm_(abi_version|version_string)$' "$stage/app-symbols" > "$out/linked-symbols.txt"
[[ $(wc -l < "$out/linked-symbols.txt" | tr -d ' ') == 2 ]]
cp "$engine/engine-build-info.txt" "$out"
cp -R "$engine/Licenses" "$out"
mkdir "$app/RomMOnDemandLicenses"
cp "$engine/Licenses/"*.txt "$app/RomMOnDemandLicenses/"
ditto -c -k --keepParent "$app" "$out/ROMarr-iPhone-iPad-unsigned-ABI-smoke.zip"
(
  cd "$out"
  shasum -a 256 -- ./*.zip > SHA256SUMS.txt
  printf 'romarr=%s\nengine=%s\nvcpkg=%s\nsigned=false\ndevice_run=false\nstore_upload=false\n' \
    "$(git -C "$root" rev-parse HEAD)" "$engine_commit" "$vcpkg_commit" > BUILD-PROOF.txt
  xcodebuild -version >> BUILD-PROOF.txt
)
