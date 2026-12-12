# Export for RetroArch, Pegasus and Steam Deck

Go to **My games → ROM library → Export for RetroArch, Pegasus or Steam Deck**.
Choose a platform and format, then preview and download. ROMarr uses files
from configured local folder libraries. Remote catalog entries, missing
files, and escaped symlinks are not exported. Nothing is installed on a
device or written to its library configuration.

If the library has different paths on the client, enter both the server
folder and where that folder is mounted on the device. For example, map
the server's /roms to /home/deck/roms. Games outside the chosen server
folder are not included.

- **RetroArch:** Download the platform's ROMarr-prefixed .lpl file and
  place it in RetroArch's playlists folder. Known DAT matches supply
  exact labels and CRCs when a verified hash is already indexed for that
  file. Others use the library title. Enter the installed Emulator Hub
  core path to set a default, or let RetroArch detect it.
- **Pegasus:** Download metadata.pegasus.txt and add it to a Pegasus
  game directory, choosing a new directory or merging manually if you
  already have a metadata file. ROMarr emits one collection per
  download. With an installed core path it adds a Native RetroArch
  launch command, which expects RetroArch on the device's PATH.
  Without that path, configure the launcher in Pegasus yourself.
- **Steam Deck:** Provide the installed Linux core path, choose the
  Flatpak or native RetroArch on your Deck, and extract the ZIP.
  Copy the .desktop files under applications/ to the user application
  directory on the Deck, ~/.local/share/applications/. In Desktop Mode,
  open **Steam → Games → Add a Non-Steam Game** and select the launchers.
  Ensure Flatpak can read the mapped ROM and core paths. ZIP filenames
  stay stable when regenerated for the same paths. The normal export does
  not write Steam files or fetch SteamGridDB artwork.

## Optional Steam shortcut merge preview (offline)

The Desktop Mode flow above remains the tested way to add these applications
through Steam. If you want to inspect a binary merge instead, make a separate
backup **copy** of your Steam shortcuts file and run this on your own computer
with the ZIP from this release:

    python3 scripts/steam_shortcuts.py shortcuts-backup.vdf deck-export.zip
    python3 scripts/steam_shortcuts.py shortcuts-backup.vdf deck-export.zip --output shortcuts-test.merged.vdf

The first command shows what would be appended and both file checksums. The
second creates a new file only; it refuses an existing output and cannot target
the active filename. Existing shortcut records, IDs, metadata and unknown
fields of supported types are preserved byte-for-byte. Duplicate or malformed
input, unsupported VDF types, and paths with shell expansion characters cause
a refusal. For those paths use the desktop launcher workflow. This does not
extract or execute ZIP entries, modify Steam settings, or fetch artwork.

The merged file is an **experimental offline candidate**. It has been checked
by parsers against synthetic files, not imported on a physical Steam Deck. New
IDs are collision-checked offline values, not IDs obtained from Steam's
official client. Use Desktop Mode if you need Steam to assign the IDs itself.

Specification references: [RetroArch playlists](https://docs.libretro.com/guides/roms-playlists-thumbnails/),
[Pegasus metadata](https://pegasus-frontend.org/docs/user-guide/meta-files/),
[Desktop Entry Exec syntax](https://specifications.freedesktop.org/desktop-entry/1.4/exec-variables.html),
and [Steam Deck Desktop Mode](https://help.steampowered.com/en/faqs/view/671A-4453-E8D2-323C).
