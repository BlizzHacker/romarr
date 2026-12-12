# Keep game saves the same on every device

Play a game on your PC, pick it up on your phone where you left off. ROMarr
syncs your in-game saves and save states with:

- **your other ROMarrs**, through the link on the **Friends** page (for
  example the ROMarr on your Windows PC and the one on your home server);
- **RomM**, through RomM's own saves API. That is where Argosy, Grout and
  RomM's web player keep their saves, so a save made in ROMarr reaches your
  phone and the other way round;
- **a shared folder**, such as a network share another tool also writes to.

Nothing syncs until you switch it on, and a save is never deleted or
overwritten without a copy being kept first.

## Switch it on

1. Open **Friends** and find **Game saves across devices** at the bottom.
2. Tick **Sync game saves on this device**.
3. Check the **Saves folder** and **States folder**. They default to the
   folders named in the RetroArch configuration ROMarr writes
   (`tools/retroarch/romarr-retroarch.cfg` in ROMarr's data folder), so a
   RetroArch set up by ROMarr is synced where it actually saves
   (`test_romarrs_own_retroarch_setup_is_synced_where_it_saves`). Where ROMarr did not
   set RetroArch up, they default to a RetroArch installed the usual way
   instead: `~/.config/retroarch` on Linux (or its Flatpak or Snap folder),
   `%APPDATA%\RetroArch` on Windows, `~/Library/Application Support/RetroArch`
   on macOS and `RetroArch` in shared storage on Android. If your emulator
   keeps them elsewhere, put the full path in.
4. Choose what to sync with:
   - **Another ROMarr of yours.** On the ROMarr that should keep the saves
     (usually your server), press **Sharing** next to the other device and
     tick **They may keep their game saves here**. On the other device, press
     **Sharing** next to the server and tick **Sync my game saves with this
     ROMarr**. **This is my own device** ticks the first of these, on the
     side you press it. Tick the second on one device only: that device
     does the syncing, and the other keeps the saves.
   - **RomM.** Tick **Sync with RomM**. ROMarr uses the RomM library you
     already added. The RomM account needs the `assets.read` and
     `assets.write` permissions; a RomM API token with those works, and so
     does the username and password ROMarr already signs in with.
   - **A shared folder.** Put its full path in **Shared saves folder**. It is
     laid out like ROMarr's own: a `saves` folder and a `states` folder.
5. Press **Save**. ROMarr then syncs every 15 minutes, and **Sync now**
   syncs straight away.

## What happens to each save

ROMarr remembers, for every save and every place it syncs with, the version
both sides last agreed on.

- Changed on one side only: that side's copy goes to the other.
- Changed on both sides since the last sync: that is a **conflict**. The
  newer copy becomes the current save on both sides, both copies are kept
  under **Backups**, and the conflict is listed after the sync so you can
  swap them.
- Missing on one side: it is copied back from the other. Deleting a save is
  never synced, because losing a save by accident is worse than keeping one.
- Being written right now (changed in the last few seconds): it waits for
  the next sync, so a half-written save is never copied.

Every save ROMarr replaces, here or on the other side, is backed up first.
**Backups** lists them; **Restore** puts one back and backs up the save it
replaces. Twenty backups are kept per save.

An emulator can save at any moment, even while ROMarr is replacing that
file. ROMarr first moves the live file aside, then checks it is still the
copy it planned to replace. If the emulator saved in between, its save is
put back and nothing is replaced; if the emulator saves again after the
move, its new save stays and ROMarr's copy is not written. Either way the
next sync sees the change. `test_a_save_the_emulator_writes_just_before_the_swap_is_kept`
and `test_a_save_the_emulator_writes_just_after_the_move_is_kept` cover
this. On storage without hard links (some network shares and phone storage) the
new copy is created with an exclusive create, which also refuses a name
that is already taken, so it never replaces a save either
(`test_without_hard_links_a_save_is_still_never_replaced`). There the name
appears before all its bytes are in, so each writer first makes its own
hidden `.<name>.romarr-writing.<random>` marker beside it, writes into the
marker which copy it is about before any byte goes in, and removes only that
marker once the copy is whole. Every device leaves a save alone while a
marker naming it is there, however long the writer takes
(`test_a_copy_being_filled_is_held_however_long_it_takes`). No writer ever
removes or reuses another writer's marker, so a writer that Android pauses
and later wakes cannot free or take another's half-made copy
(`test_a_stalled_writer_never_frees_or_takes_another_writers_copy`). If a
sync stops partway, its marker stays and the unfinished copy is never read;
the Friends page names the marker to remove once the file is checked. A
marker left before its writer made a copy stops holding the name after ten
minutes, and one that names an earlier copy holds nothing
(`test_a_marker_left_by_a_stopped_sync_does_not_block_forever`). A scan
reads the file it looked at and nothing else: it checks that the open file
is still that one, and after reading it looks at the name and its markers
again, so a save replaced while it was being read is left until the next
sync (`test_a_save_replaced_while_a_scan_reads_it_is_held`). A shared
folder file changed in the last few seconds is also left until the next
sync (`test_a_shared_folder_file_still_being_written_is_held`).

If the backup cannot be written (a full disk, say), the save moved aside
goes back where it was and nothing is replaced
(`test_a_save_stays_put_when_its_backup_cannot_be_written`). If it cannot
go back either, it is kept beside the save as a hidden `.save-aside-` file
and ROMarr logs where (`test_a_moved_save_is_kept_when_it_cannot_go_back`).
An emulator that already had the save open keeps writing to the moved
file; whatever it wrote there by the time the swap is done is kept as a
backup of its own before the moved file is removed
(`test_a_write_through_a_handle_the_emulator_held_open_is_kept`). A write it
makes after that point goes to a file that no longer has a name, as it
would after any other program replaced the save, so a sync waits until a
save has not changed for a few seconds before touching it. The backup just
made is never the one the per-file limit removes, even if the clock went
back (`test_the_backup_just_made_is_kept_even_when_the_clock_went_back`).

A copy that fails (a full disk, a refused upload) is reported as an error
for that pass, not left as a note (`test_a_copy_that_fails_is_reported_as_an_error`).
The Friends page lists every file the last pass left out, and why, under
**Not synced last time**, including a marker to remove after an
unfinished copy.

Each RomM server and account has its own record of what was last agreed,
so switching to another RomM never reuses what was remembered for the old
one (`test_each_romm_server_and_account_has_its_own_ledger`). When an API
token is set, the token names the account, since RomM signs ROMarr in with
it before any user name; only a digest of it is kept
(`test_each_romm_api_token_is_its_own_account_and_never_kept`). Addresses
that differ only in the case of their path are different servers. The
first pass with a new record compares every file again.

RomM has no way to say "replace this save only if it is still the copy I
saw". ROMarr reads RomM's copy again just before it uploads and refuses
when it changed (`test_romm_save_changed_after_listing_is_not_replaced`),
but a save another app uploads to RomM in the moment between that read and
ROMarr's upload can still be replaced on RomM without a backup. That window
is open until RomM offers a conditional upload.

## RomM and Argosy

ROMarr's RomM sync is tested against a stand-in for RomM's saves and states
API (`tests/test_save_sync.py`), not yet against a real RomM server with
Argosy on a phone. Until it has been, treat the RomM and Argosy parts of
this page as unverified, and check that a save crosses before relying on it.

RomM files every save under one game and one user. ROMarr matches a save to
a RomM game by its file name: `Zelda (USA).srm` belongs to the game whose
file is `Zelda (USA).sfc`. A save with no matching game in RomM stays on
this device and is listed as skipped. A save that comes from RomM lands in
the folder of the emulator that made it (for example `saves/snes9x/`) when
that folder exists here, and in the saves folder otherwise.

If saves made in Argosy on one device do not show up on another, check:

1. **Save states are not in-game saves.** Argosy syncs in-game saves (the
   game's own save, like a `.srm`). A quick-save state stays on the device
   that made it.
2. **Archived saves.** Saves Argosy uploaded before RomM had save slots show
   under **Archived** in Argosy's save manager. Restore one and use
   **Save As** to put it in the active slot, then it syncs.
3. **The same RomM account.** RomM keeps saves per user, so every device
   has to sign in to RomM as the same user.
4. **Exit the game before switching devices.** Argosy uploads when you leave
   a game and downloads when you start one. Close the game on the first
   device, wait for the upload, then start it on the second.
5. **A recent RomM.** Argosy's per-device save sync needs a RomM with save
   slots; Argosy's own notes name 4.9. ROMarr has not checked which RomM
   versions work with it.
6. **The same game file.** A different dump or region of a game is a
   different game in RomM, with its own saves.
7. **The same emulator setup.** Moving between Argosy's built-in emulator
   and an external one (PPSSPP, for example), or RetroArch's "sort saves by
   core" setting being different on two devices, puts the save in a
   different place.

## Windows, Linux and Android

Save sync is part of ROMarr itself, with no plugin, so the same code runs on
Windows, Linux (including Docker) and the ROMarr Android app. The tests run
on Linux; on Android only finding RetroArch's folders is tested
(`test_a_retroarch_installed_outside_romarr_is_found_on_each_system`), not a
sync on a real phone. On a phone or tablet the
usual route is Argosy syncing with RomM, and ROMarr syncing with the same
RomM; every device then meets there. The ROMarr Android app can sync its own
folders too, but Android only lets it read folders it was given access to.

When Argosy talks to RomM through ROMarr, its saves, states and device sync
calls always go to your RomM, even while ROMarr's library view shows another
library such as Gaseous. A ROMarr with no RomM behind it tells Argosy that it
has no save sync, so Argosy does not try to upload saves that would be lost.

## Gaseous and Retrom

ROMarr does not sync saves with Gaseous or Retrom yet. Gaseous keeps the
save states of its in-browser player in its own database, and Retrom's own
client syncs its saves with the Retrom server through a part of Retrom's API
ROMarr does not speak. When either is set up as a library, the save sync card
says so. A shared folder or a linked ROMarr works alongside either.

## How it works

The technical details of the save sync requests between two ROMarrs are in
[FEDERATION-PROTOCOL.md](FEDERATION-PROTOCOL.md#syncing-game-saves).
