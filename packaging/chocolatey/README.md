# ROMarr for Chocolatey (Windows x64)

On Windows, from this directory, run **choco pack**, then install the
result locally with **choco install romarr --source "."**. Open **romarr**
and confirm the bundled server starts before testing upgrades or removal.

This script checks the published ZIP checksum and only shims ROMarr, not its
bundled Python, Git or WebView. App data stays outside the package directory.
The archive and its executable path are verified. Native pack/install
validation and Chocolatey Community Repository submission are pending.
