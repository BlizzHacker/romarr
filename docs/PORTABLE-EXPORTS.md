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
  stay stable when regenerated for the same paths. This workflow does
  not make or merge shortcuts.vdf, alter Steam, or download/install
  SteamGridDB artwork. Steam libraries are not modified automatically.

Specification references: [RetroArch playlists](https://docs.libretro.com/guides/roms-playlists-thumbnails/),
[Pegasus metadata](https://pegasus-frontend.org/docs/user-guide/meta-files/),
[Desktop Entry Exec syntax](https://specifications.freedesktop.org/desktop-entry/1.4/exec-variables.html),
and [Steam Deck Desktop Mode](https://help.steampowered.com/en/faqs/view/671A-4453-E8D2-323C).
