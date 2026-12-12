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
