# ROMarr for Arch Linux

From this directory on Arch, run **makepkg --verifysource**, then
**makepkg -si** as a normal user. Run **romarr** and claim it at
http://127.0.0.1:6868 before configuring any LAN access. State defaults
to **~/.local/share/romarr**, and games default to **~/Games/ROMs**
(override with **ROMARR_LIBRARY** before first start). ROM Hub is not bundled.

The published source checksum, staged package and launcher can be checked
without uploading anything. Before publishing to the AUR, regenerate and
compare **makepkg --printsrcinfo**, check for a package-name collision, and
test on an Arch VM. This package is not listed.

### Release-candidate rehearsal (not a store release)

Arch's `pkgver` cannot contain a hyphen. A source tag such as
`v1.30.0-rc.1` therefore uses `pkgver=1.30.0rc1` while
`_upstream_version=1.30.0-rc.1` retains the exact GitHub source basename,
unpack directory, and ROMarr runtime version. Keep `.SRCINFO` aligned with
the recipe. On a disposable Arch runner, compare the generated package
version with `vercmp`, then check `makepkg --printsrcinfo` and run a native
build from the tag archive and its real checksum.

Any packaging rehearsal of a pre-release needs the exact release record,
its Windows ZIP, signed `SHA256SUMS.txt`, and the two matching
`.sigstore.json` bundles. The packaging CLI checks those offline using
Cosign and the ROMarr signing workflow identity, and checks for the ZIP's
exact signed SHA-256. The tagged source checksum and image digest are separate
inputs. Fixture hashes, Bash syntax, and checks on another version do not
satisfy a native installation gate. This does not enable any pre-release
store or registry publishing.
