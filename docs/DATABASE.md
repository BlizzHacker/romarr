# ROMarr's state in a database

Without `ROMARR_DATABASE_URL`, ROMarr keeps its state in `romarr.json` and none of this page applies. [INSTALL.md](INSTALL.md#keep-state-in-a-database) shows how to set the variable for SQLite, PostgreSQL, MariaDB or MySQL, and how to use TLS.

With it, the state is in tables, laid out much like Radarr's and Sonarr's. ROMarr still works on its state in memory. It reads the tables when it starts and then writes only the rows that change, so a busy queue or a large collection set no longer means rewriting everything.

## Tables

| Table | One row for each |
| --- | --- |
| `romarr_history` | event: grabbed, imported, failed and so on |
| `romarr_queue` | download in Activity |
| `romarr_wanted` | game on Wanted |
| `romarr_blocklist` | release never to take again |
| `romarr_requests` | request from an integration |
| `romarr_games` | game you gave a status, rating, note or identity |
| `romarr_cover_lookups` | cover search that found nothing, and when to try again |
| `romarr_indexers`, `romarr_download_clients`, `romarr_connections`, `romarr_import_lists`, `romarr_metadata_providers`, `romarr_libraries` | one you configured |
| `romarr_indexer_status` | indexer that is backing off |
| `romarr_batches`, `romarr_collection_sources`, `romarr_collection_owners` | collection job, and the torrents it owns |
| `romarr_switch_jobs` | Switch conversion under way |
| `romarr_soundtracks` | game a soundtrack was looked up for, and what came of it |
| `romarr_soundtrack_journal` | track ROMarr uploaded to RomM. Undo deletes what is listed here, and nothing else |
| `romarr_soundtrack_merges` | duplicate soundtrack that was removed, with what is needed to put it back |
| `romarr_soundtrack_pending`, `romarr_soundtrack_scans`, `romarr_soundtrack_watches` | upload still to be verified, last duplicate scan, soundtrack torrent |
| `romarr_account_requests`, `romarr_account_reviews` | request in the [account inbox](ACCOUNT-ROLES.md), and the decision on it |
| `romarr_account_keys` | personal API key: only its SHA-256 digest, never the key |
| `romarr_settings` | setting, by name |
| `romarr_backlog` | game with a play status, rating or notes in the backlog |
| `romarr_play_journal` | play session, from your journal or recorded by ROMarr |
| `romarr_play_screenshots` | screenshot, with the name of its image file |
| `romarr_play_ids` | table of the two above, with the highest `id` it ever gave out |
| `romarr_state` | bookkeeping: which ROMarr owns the database, and the copy described under "Going back" |
| `romarr_file_hashes` | game file with a known hash, for netplay and duplicates |
| `romarr_reconcile_hashes` | library file that need not be read again to compare it with the DATs |
| `romarr_netplay_invites` | netplay invite, with its answers |
| `romarr_save_sync` | save, and the version both sides last agreed on |
| `romarr_chats` | person's conversation with the Chat Agent |
| `romarr_handheld_presets` | Handheld Sync preset. Its password stays in `handheld/secrets.json` |

- What is searched, or useful in `psql`, has its own column. The rest of a row is JSON in `extra`. A value its column cannot hold exactly is in `extra` too, and is the one that counts.
- `game_key` is the title as ROMarr compares it, without punctuation, case or accents. Search by it rather than by `game`.
- Times are UTC.
- `romarr_history` keeps every event. The JSON file keeps the newest 2,000.
- `scope` in the soundtrack tables is the library, by the name of the file that holds its records without a database.
- Settings include passwords and API keys, as `romarr.json` does. Give the database the same protection.

Change things in ROMarr, not in the tables. Except for the tables of the backlog and play journal, it reads them only when it starts, and does not notice an edit made while it runs: the edit is overwritten when that row next changes, and otherwise appears after a restart.

**Backlog and play journal.** Without the tables these are in `backlog.db`, next to `romarr.json`. With them, ROMarr reads and writes their tables directly. The screenshots themselves stay image files in the `screenshots` folder.

**Other files.** The last six tables hold what is otherwise in files next to `romarr.json`: `romarr-hashes.json`, `reconcile-hashes.json`, `netplay_invites.json`, `save-sync/ledger.json`, `chat/` and `handheld/presets/`. Each file is copied in at the first start and written again on an orderly stop, by the rules below. One that is damaged is left as it is, the log names it, and only the feature it belongs to stops working until you restore it or move it away. The two files of hashes can be made again, so there ROMarr goes on without it and writes a new one when it stops: run an audit to fill `romarr_file_hashes`. `romarr_reconcile_hashes` is only a cache, and you may empty it; the next reconcile then reads the whole platform again.

`chat/` and `handheld/presets/` hold one file for each row. Leave them there: a file you delete while ROMarr is stopped is deleted from the table too, as when an older version deletes it. For a preset, what the table held is then kept beside it. Another data folder without these files changes nothing.

**What stays in files.** ROMarr's own download clients (Direct, Hub, debrid, MDM, built-in NZB) keep their list of jobs beside the downloads, in files such as `.romarr-sites.json`. It describes what is in that folder, moves with it, and is absent when its share is not mounted, which a table could not know. Passwords of Handheld Sync and Cloud Storage stay in their own files, and undo records stay beside the files they are about.

**Encrypted state.** With `ROMARR_ENCRYPT_STATE` the whole state stays one sealed document in `romarr_state`, and there are no other tables. The other files stay files. ROMarr does not encrypt a database that is already in use.

**PostgreSQL encoding.** The tables need a database whose encoding is UTF-8, which is the usual default. In another one, such as `LATIN1`, the state stays one document as in earlier versions, the other files stay files, and the log says so.

## Updating

The first start on an update that brings tables copies the state in one transaction, reads it back and compares. If anything differs, nothing is changed and ROMarr stops with the reason. The copy is taken from the document an earlier version kept in the database, or from `romarr.json`; either is left as it was.

`backlog.db` is copied in the same way. If that fails, ROMarr starts without the backlog and journal and logs why. It tries again each time they are used, and never treats a file it cannot read as empty. Repair the file, or move it away to go on with what the database holds.

The database user needs permission to create tables and indexes.

The soundtrack records and the account inbox are copied in from their files, each by itself and checked the same way. If one of those files is damaged or in use, ROMarr starts without it: the log names it, what needs it fails, and the file is left alone. It is tried again at the next use.

## Going back to an older version

Stop ROMarr with `docker stop` or your service manager, and start the older version. On an orderly stop ROMarr leaves a copy of its state where versions before the tables look for it, so it goes on from there. History older than the newest 2,000 events waits in the table. After `kill -9` or a power cut, that copy is from the last orderly stop. The same goes for `backlog.db`.

The soundtrack records (`romarr-soundtracks-….db`) and the account inbox (`….account-requests.sqlite3`) go the same way: they are files beside the state for a version that does not keep them in tables. The orderly stop writes them, and first makes a `….replaced-…` copy of one that something else has changed meanwhile.

When you update again, ROMarr sees that the older version has been used since, and copies its state in again. What the tables held before is written to a `romarr.json.database-…` file beside `romarr.json`. For the other files that goes one by one: a file changed since the last stop is copied in again, and if the table had something newer, that is kept beside it as `<file>.database-<time>`.

On MariaDB and MySQL the copy of the state must fit in `max_allowed_packet` (often 16 MB, room for tens of thousands of queue rows). If it does not, the log says so when ROMarr stops, and the older version refuses to start instead of going back in time. Raise the limit, then start and stop the newer version once.

`reconcile-hashes.json` gets 50,000 files at most, as an older version reads no more. The table has no limit.

An older version that does know the tables refuses to start on a database that a newer one has extended, and says so.

## Going back to files

```bash
docker exec romarr python -m romarr export /config/export
```

This writes the files ROMarr uses without a database, in the folders they belong in, and changes nothing. For files that are exact, stop ROMarr first and run the export in a container of its own, in the folder of your `compose.yaml`:

```bash
docker compose stop romarr
docker compose run --rm romarr python -m romarr export /config/export
```

Then move the files next to your old `romarr.json` (keep that one somewhere else) and start ROMarr without `ROMARR_DATABASE_URL`.

## Backups

Back up the database as you do your others (`pg_dump`, `mariadb-dump`). It holds everything in the tables above. Back up the data folder too: it has what stays in files, such as the images in `screenshots`, the secrets of Handheld Sync, Cloud Storage and save sync (`save-sync/romm-ledger-salt-v1`), and `.romarr-*.json` in your download folders. The backup button on the Health page still writes a `romarr-*.json.bak` file with the current state.
