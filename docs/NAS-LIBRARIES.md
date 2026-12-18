# Using a library on a NAS

ROMarr can read a folder library directly, or connect to RomM and read its
catalogue through the API. These are different checks: a successful RomM
connection does not prove that the ROM folder is mounted inside ROMarr.

## Docker Desktop on macOS

1. Mount the NAS share on the Mac first. Open a known platform folder and a
   file in Finder to confirm the share is connected.
2. Bind that folder into the ROMarr container. Set the library path in ROMarr
   to the **container path**, not the Mac's `/Volumes/...` path.
3. Check the files from inside the container. Replace the example name/path:
   `docker exec romarr ls -la /roms`
4. If RomM uses the same files, confirm both containers see the same platform
   folders. Their container paths may differ; each app needs its own correct
   path. Check the container user's read permissions too.

A user reported that switching Docker Desktop file sharing from VirtioFS to
gRPC FUSE made their NAS library visible. That is a reported workaround, not
a universal fix: the available sharing options depend on the Docker Desktop
version and Mac configuration. Check Docker's settings and test with one small
platform folder before scanning the full collection.

## Batocera Amiga games are missing

Start with one known working game, not a rename or rescan of the whole
collection. Keep the original Batocera folders and files where they are.

- **Check the mount first.** From the container or host that runs each app,
  confirm it can read the same game file. For example, if your RomM layout
  uses a `roms/` folder under its library root, check
  `docker exec romm ls -l /romm/library/roms/amiga500`. Use the actual
  container name, mounted path and platform folder for your setup. See
  [RomM’s folder structure guide](https://docs.romm.app/latest/getting-started/folder-structure/).
- **If the game is missing from RomM:** check the installed RomM version and
  scan output first. Current RomM’s
  [platform alias list](https://docs.romm.app/latest/platforms/supported-platforms/)
  maps Batocera’s `amiga500`, `amiga600`, `amiga1200` and `amiga4000` to
  `amiga`, and keeps `amigacd32` under `amiga-cd32`. If your installed
  version doesn’t recognize those folders, see the
  [configuration guide for your version](https://docs.romm.app/latest/reference/configuration-file/)
  for a `system.platforms` binding. If the platform is visible but a file is
  not, check exclusions, permissions and scan output; a platform alias
  cannot fix any of those.
- **To isolate RomM from the file test:** add a **Folder** library under
  **Settings → Libraries** in ROMarr. Point it at the parent of the platform
  folders as ROMarr sees it, not the path visible only on Batocera. For a
  read-only smoke check, use a small mounted test folder and open **Library**
  to see what appears. Do not run import, rename, conversion or cleanup on
  the collection to diagnose a missing game.
- **Check the filename and disc files.** Examples recognized by ROMarr’s
  folder scanner include classic Amiga `.adf`, `.hdf`, `.ipf`, `.lha`
  (including WHDLoad packages with that extension) and `.zip`. CD32 is a
  separate platform; examples include `.chd`, `.iso` and complete
  `.cue`/`.bin` sets. A file appearing in ROMarr proves it is listed, not
  that its contents, metadata, firmware or emulator are ready to play.

Keep MAME separate from Amiga troubleshooting. If the small test still
fails, report the exact ROMarr/RomM versions, redacted mount and folder
paths, one game filename including its extension, and whether the issue
is missing from the catalogue or fails only when launched.


## Queue audits for several platforms

In **Stats → Advanced Maintenance → Library Audit**, choose a platform and
select **Add to Batch**. Repeat for up to 20 platforms, then select **Start
Batch**. ROMarr audits them in the order selected, one platform and one reader
at a time. Leave the page and come back to see progress while the server is
still running. The batch does not resume after a server restart.

**Stop After Current** drops pending platforms without interrupting the
active audit or its index write. An incomplete or failed platform stops the
batch; check the reported error before starting another. If the library path
or loaded DATs change, pending work stops rather than scanning the new
location. Full file-by-file review and quarantine are available only for the
most recent completed platform. Audit that platform by itself if you need to
review it again.

Batch mode always uses one reader. In a single PS2 audit, you can explicitly
enable the experimental two-reader option for consecutive loose ISO files.
Archives, CHDs, and any unpaired files still use the normal serial path.
The default is one reader; two readers may be slower on a spinning drive or
busy network share. See [the read-only hash benchmark](DAT-HASH-BENCHMARK.md)
before comparing the two options.

## Slow reads and temporary storage errors

The Library page shows how many games ROMarr has read and how long the scan
has been running. You can browse the rows already read while the rest loads.
A folder refresh uses one streaming pass instead of counting the tree and
walking it again for every page. Temporary `BlockingIOError` failures get a
small, bounded retry; repeated failures leave an incomplete/error state rather
than claiming the library is empty or complete.

If progress stops, check the NAS connection and mount inside the container.
Do not delete your library or configuration to restart a scan. When reporting
a problem, include the ROMarr and Docker Desktop versions, Mac architecture,
file-sharing mode, library backend (RomM or folder), approximate file count,
and the full exception traceback from Logs. Remove passwords, API keys and
private addresses before sharing logs.

This improves ROMarr's scan behavior; it does not prove a particular Docker
Desktop filesystem problem has been repaired. A traceback is needed to locate
an error reported by an existing installation.

Docker reference: [bind mounts](https://docs.docker.com/engine/storage/bind-mounts/).
