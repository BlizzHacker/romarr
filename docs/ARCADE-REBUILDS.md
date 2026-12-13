# Rebuild MAME arcade sets

In **Collections → Rebuild an arcade set (Igir)**, choose Arcade / MAME,
Neo Geo AES, or Neo Geo MVS and an explicit layout. Ordinary collection
acquisition and the existing Igir 1G1R workflow are unchanged by default.

- **Merged:** Put each parent and its clones together.
- **Split:** Clone archives keep only clone-specific files and rely on the
  parent and any required BIOS or device archives.
- **Non-merged:** Clones contain inherited parent files; BIOS or device files
  can still be shared separately.
- **Full non-merged:** Each game also includes required BIOS and device files.

Give the absolute source folder inside a configured ROM library and the
absolute path to an uncompressed MAME DAT or XML file inside the configured
DAT directory. The DAT must include parent/clone relationships and match
the MAME version you use. ROMarr uses [Igir 5.8.1](https://github.com/emmercm/igir/releases/tag/v5.8.1)
and its [official arcade layouts](https://igir.io/usage/arcade/).

**Preview rebuild** uses Igir's read-only report to show complete, missing
and unused sets and matched filenames. Igir writes only complete sets.
**Build separate set** copies and verifies them in a new folder under
arcade-rebuilds beside the ROMarr state file. It never moves, replaces,
or removes source files. Copy the verified output to your emulator or
library yourself. Preview again if the layout, DAT or source metadata
changes, the server restarts, or 15 minutes elapse. Symlinks in the source
tree and glob characters in paths aren't supported.
