# Unpacking FitGirl and DODI PC repacks

A FitGirl or DODI repack is a Windows installer: `setup.exe` plus the data files it reads. By default ROMarr imports that set whole into your PC (`win`) library, because only the installer knows how to turn it into a game.

With **Settings → Media Management → Advanced: Antivirus & hash reputation scanners → Unpack FitGirl and DODI PC repacks into a game folder before import** turned on, ROMarr tries to unpack a finished repack first and imports the game folder instead. It is **off by default**.

## How it works

1. A finished download for the PC platform counts as a repack when its name or release names FitGirl or DODI (as whole words), or when it came from the ROM Hub **FitGirl & DODI Repacks** (`repacks`) plugin.
2. ROMarr finds the repack's own `setup.exe` (support installers under `_CommonRedist` and similar folders are never used, even when no other installer is found), checks that it is an Inno Setup installer, and looks at the first bytes of each data file (`.bin`, `.doi`, `.arc`, `.7z`, `.zip`, `.rar`) to see what format it really is.
3. [innoextract](https://constexpr.org/innoextract/) reads the installer and writes the files it would install. Data files that are plain 7z, ZIP or single RAR archives are read with libarchive's `bsdtar`, which ROMarr already uses.
4. The output is checked: a symbolic link, a file with more than one hard link, a path that leaves the work folder, a folder that cannot be read, or two data archives holding different copies of the same file discards all of it. So does a result the importer cannot take as a game folder: a single file, or one with an empty file in it.
5. Your enabled malware scanners scan the unpacked game folder. An infection refuses the import and marks the release as at fault, as for any infected download; it is blocklisted when **Blocklist failed downloads** is on. When a scanner cannot give a verdict, the download waits and the next import sweep scans the same unpacked files again, without unpacking a second time.
6. The game folder is imported, then the private work folder is removed. The unpacker never changes the original download; what happens to it after the import follows your usual setting for keeping downloads to seed.

## Safety

- **The installer is never run.** Nothing in a download is executed on the ROMarr host. innoextract and bsdtar only read the files.
- Each tool runs with a minimal environment, no input, a wall-clock timeout, and on Linux/macOS CPU and file-size limits. A memory limit is also requested, but it is best-effort: when the system refuses it (macOS often does) the tool runs without one, and nothing reports that. On Linux, when [bubblewrap](https://github.com/containers/bubblewrap) (`bwrap`) is installed and allowed to create a sandbox, the tool also runs with no network and a read-only view of everything except its own work folder. Docker usually forbids that sandbox, so the other limits apply there.
- The unpacker only runs when at least one malware scanner (ClamAV, Microsoft Defender, MoveWeight Manager or VirusTotal) is turned on.
- The work folder lives in the platform's library folder, named `.romarr-import-unpack-…`, so the unpacked files can be hardlinked into place on the same disk. Health reports one left behind by a crash.

## What it cannot do

Most current FitGirl and DODI releases store their data as FreeArc archives packed with compressors that exist only as Windows code shipped inside the installer. Reading those means running that code, which ROMarr will not do. For such a repack, and for any unpack that cannot finish (innoextract missing, too little free space, a newer Inno Setup version than the installed innoextract reads, a split RAR set), ROMarr imports the download exactly as before, as the installer set, and History shows an **unpack** entry saying why.

The unpacker needs about twice the repack's size, plus 1 GB, free beside the library. That is also its budget: if the tools write past it, they are stopped and the download is imported as the installer set.

Unpacking runs on its own background worker, one repack at a time, never inside the import sweep: other imports and scheduled jobs carry on, and the repack imports on a later sweep after its unpack finishes (each tool run is capped at six hours). That sweep scans the unpacked files first; if a scanner cannot give a verdict, a sweep after that scans them again. With automatic import turned off, no sweep runs by itself: run **Import completed** again once the unpack has finished. Its message counts a repack still unpacking or waiting for a scan apart from the imports. When the download client reports which files it delivered, innoextract only sees those files, so a stray data slice beside the installer is never read. An unpack that nothing collects (its download was removed, confirmed as the installer set, or unpacking was turned off) is deleted by the next sweep after it finishes, and Health does not report a stage an unpack still owns. Queue always reviews the download as the installer set, so a download waiting for that review, or one you already confirmed, is imported as the installer set you reviewed, without unpacking.

## Requirements

- `innoextract` on `PATH`. The official Docker images ship it. On Debian/Ubuntu: `apt install innoextract`; Alpine: `apk add innoextract`; macOS: `brew install innoextract`; Windows: put `innoextract.exe` from its [releases](https://constexpr.org/innoextract/) on `PATH`.
- `bsdtar` for repacks whose data is a 7z, ZIP or RAR archive (see [INSTALL.md](INSTALL.md)).

## Platforms

- **Linux and Docker:** supported. The official images ship `innoextract` and `bsdtar`; a source install needs both on `PATH`. When `bwrap` (bubblewrap) is installed and able to create its sandbox, extraction also runs without network access; Docker usually forbids that sandbox, so there it runs with network access.
- **Windows:** untested. The code path is the same with `innoextract.exe` on `PATH`, but no Windows run has been verified, so treat it as unsupported until one is. Only the wall-clock timeout limits the tool there: there are no CPU, file-size, memory or network limits.
- **Android app:** the APK does not bundle `innoextract`, so repacks keep importing as the installer set there. Unpack them on a Linux, Docker or Windows ROMarr instead.

## Credits

- **innoextract** by Daniel Scharrer, zlib licence: <https://constexpr.org/innoextract/>, <https://github.com/dscharrer/innoextract>.
- **libarchive / bsdtar**, BSD licence: <https://www.libarchive.org/>.
- **bubblewrap**, LGPL-2.0-or-later, used when present: <https://github.com/containers/bubblewrap>.

ROMarr calls these programs; it does not include or modify their code.
