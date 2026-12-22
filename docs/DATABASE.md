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
| `romarr_settings` | setting, by name |
| `romarr_state` | bookkeeping: which ROMarr owns the database, and the copy described under "Going back" |

- What is searched, or useful in `psql`, has its own column. The rest of a row is JSON in `extra`. A value its column cannot hold exactly is in `extra` too, and is the one that counts.
- `game_key` is the title as ROMarr compares it, without punctuation, case or accents. Search by it rather than by `game`.
- Times are UTC.
- `romarr_history` keeps every event. The JSON file keeps the newest 2,000.
- Settings include passwords and API keys, as `romarr.json` does. Give the database the same protection.

Change things in ROMarr, not in the tables. It reads them only when it starts, and does not notice an edit made while it runs: the edit is overwritten when that row next changes, and otherwise appears after a restart.

**Encrypted state.** With `ROMARR_ENCRYPT_STATE` the whole state stays one sealed document in `romarr_state`, and there are no other tables. ROMarr does not encrypt a database that is already in use.

**PostgreSQL encoding.** The tables need a database whose encoding is UTF-8, which is the usual default. In another one, such as `LATIN1`, the state stays one document as in earlier versions, and the log says so.

## Updating

The first start on an update that brings tables copies the state in one transaction, reads it back and compares. If anything differs, nothing is changed and ROMarr stops with the reason. The copy is taken from the document an earlier version kept in the database, or from `romarr.json`; either is left as it was.

The database user needs permission to create tables and indexes.

## Going back to an older version

Stop ROMarr with `docker stop` or your service manager, and start the older version. On an orderly stop ROMarr leaves a copy of its state where versions before the tables look for it, so it goes on from there. History older than the newest 2,000 events waits in the table. After `kill -9` or a power cut, that copy is from the last orderly stop.

When you update again, ROMarr sees that the older version has been used since, and copies its state in again. What the tables held before is written to a `romarr.json.database-…` file beside `romarr.json`.

On MariaDB and MySQL that copy must fit in `max_allowed_packet` (often 16 MB, room for tens of thousands of queue rows). If it does not, the log says so when ROMarr stops, and the older version refuses to start instead of going back in time. Raise the limit, then start and stop the newer version once.

An older version that does know the tables refuses to start on a database that a newer one has extended, and says so.

## Going back to files

```bash
docker exec romarr python -m romarr export /config/export
```

This writes the files ROMarr uses without a database, and changes nothing. For files that are exact, stop ROMarr first and run the export in a container of its own, in the folder of your `compose.yaml`:

```bash
docker compose stop romarr
docker compose run --rm romarr python -m romarr export /config/export
```

Then move the files next to your old `romarr.json` (keep that one somewhere else) and start ROMarr without `ROMARR_DATABASE_URL`.

## Backups

Back up the database as you do your others (`pg_dump`, `mariadb-dump`). It holds everything on this page. The backup button on the Health page still writes a `romarr-*.json.bak` file with the current state.
