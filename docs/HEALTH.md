# Health and diagnostics

The **Health** page (System → Health) answers "what is wrong with this ROMarr, and what do I do about it?" in plain language. It reads the answers ROMarr already computes (service status, library reasons, download client tests, scheduler task state, plugin status, queue rows, update state) and adds an explanation and a recommended fix to each problem.

## What it detects

| Area | Examples |
|---|---|
| Services | A download client, library (RomM, Gaseous, Retrom), Prowlarr or indexer that does not answer; GG Requestz or the ClamAV scanner not answering |
| Credentials | A service that answers but refuses the sign-in (401/403, bad API key); a metadata provider that is switched on with no key |
| Upstream versions | A connected service older than ROMarr can work with (today: qBittorrent below 4.1) |
| Tools | A queued import is blocked by a missing compatible archive reader; unused optional tools are not findings |
| Plugins | Plugins that are not confined, a broken installed plugin, an unreadable plugin list or catalogue |
| Background jobs | A scheduled task whose last run failed, a task that stopped running on schedule, a dead scheduler thread |
| Queue | Downloads stalled longer than the stalled-download timeout; many failed downloads |
| Disk | Low free space under the data, library, download and decompress folders |
| Permissions | A folder ROMarr cannot read and write |
| Configuration | A service address that is not an `http(s)` URL, duplicate ids, a negative stall timeout, a missing library folder |
| Update path | A stuck update lock, a failed update that needs recovery, missing update tools, an install that cannot update itself |

Each finding has a severity (`error`, `warning`, `info`), a title, an explanation, a recommended fix and zero or more one-click fixes.

Health checks share a 25-second probe budget. A prior check that is still running is not restarted or reused as a fresh result. Unfinished checks produce warnings, and the report shows completed versus attempted check groups. A backup that could not be checked is Unknown, not missing. Configured download folders are checked through their local path mappings; invalid or unavailable paths produce explicit findings. A successful connection check does not prove an end-to-end download or import.

## API

* `GET /api/v1/health/report`: the report as JSON. All three Health routes require authentication. `/api/health` is unchanged: it keeps its minimal unauthenticated answer for container health checks (it is one of the few open paths listed in `SECURITY.md`, alongside the sign-in pages).
* `POST /api/v1/health/fix` with `{"id": "<fix id>", "confirm": false}`: run one fix.
* `GET /api/v1/health/support-bundle`: download the redacted support bundle (zip).

Health requests that reach the server record one outcome with elapsed time in Logs. Identical report outcomes (automatic or manual) and repeated access denials are coalesced for five minutes; explicit scans, repairs and backups record their results individually. An HTTP 200 scan is recorded as a warning when the response identifies unavailable or incomplete data. A revision scan with no cached library data returns an empty result without that indication, so its outcome can be logged as completed. Request details, credentials and raw exception tracebacks are not included in these operation summaries.

## Library Doctor

Library Doctor is an explicit, read-only scan. It inventories every enabled configured library with one shared limit before estimating duplicate or compression savings. CUE, GDI and M3U/M3U8 references may identify tracks in another configured library; the scan uses pinned directory and file identities and never follows links or reads an unconfigured folder. The CUE findings remain in the legacy response field; missing GDI tracks and M3U/M3U8 entries are reported separately as disc set issues.

The Doctor lists one possible compression candidate per complete, unambiguous CUE/GDI disc set or standalone ISO, rather than counting its tracks separately. It does not estimate savings for shared tracks, hardlinked files or descriptor references outside the descriptor's own folder (which Conversion does not support). Large BIN, IMG, MDF and NRG files not accounted for by a CUE/GDI disc set are shown under Files Requiring Format Review, without savings estimates. These extensions do not establish disc geometry or conversion compatibility. Actual compatibility, tool availability and conversion output must still be checked in the Conversion preview. The savings are estimates, not a promise or permission to remove files.

A truncated or incomplete inventory leaves duplicate and compression estimates unavailable (null), not zero. Known empty files, missing references and files checked remain visible. This cannot initiate a repair or conversion.

## One-click fixes

Safe fixes run on one click and only repeat something you could do by hand:

* `retest-client:<id>`, `retest-library:<id>`, `retest-indexer:<id>`, `retest-metadata:<id>`: test the connection again.
* `retry-task:<name>`: run a task now exactly as the Tasks page's Run button does (so `UpdateCheck` only checks and never installs, and `Decompress` is only ever a dry-run preview).
* `create-backup`: copy the settings file into `backups/` beside it (owner-only, newest 10 kept).
* `clear-update-lock`: remove the self-update lock, but only when it is **provably stale**: an empty directory older than ten minutes, which means no worker was ever started.

Destructive repairs need an explicit `confirm: true` **and** a settings backup less than a day old, otherwise they answer with `needs_confirmation` or `needs_backup` and change nothing:

* `release-update-lock`: release the lock a failed update left on purpose. Refused unless systemd positively reports the worker gone (an unanswered query is never treated as gone). The lock is renamed away atomically and re-checked before it is deleted, so a new update cannot lose its own lock to this repair. Read the update log first.

## Support bundle

The bundle is a zip with `report.json`, `status.json`, `settings.json`, `tasks.json`, `queue.json`, `logs.txt`, `environment.json` and a README. Redaction is layered:

1. Any field whose **name** says it is a credential (password, API key, token, secret, cookie, authorization, passkey...) is masked.
2. Credentials **inside strings** are masked: `user:pass@host` in URLs, `?apikey=` style parameters, `Authorization:` headers, JWTs, common vendor token formats and 32-character hex keys.
3. The service's own stored secrets, including nested credentials, are masked by value in raw form and the URL-encoded forms produced by `quote` and `quote_plus` with an empty safe set or preserved slashes. Percent-escape hex digits may use either case, spaces may use `+` or `%20`, and slashes may use `/` or `%2F`, including mixtures within one value. Other encodings are not guaranteed to be masked.
4. Configured library, data and download folders become placeholders (`<library-1>`, `<data>`, `<downloads-1>`); home directories keep their shape but lose the account name (`C:\Users\<user>`, `/home/<user>`); UNC paths become `\\<host>\<share>`; e-mail addresses become `<email>`.

Each collection section is bounded, and an unavailable section or incomplete report is recorded with a sanitized warning before recent logs are collected. If redaction metadata cannot be collected, potentially sensitive sections are omitted rather than exported with incomplete redaction. The download's own completion is visible in live Logs, not the ZIP being generated. The settings database file itself is never included. Please read a bundle before sharing it: redaction is automatic, but you are the last check. The redaction is tested with fixtures that contain made-up secrets (`tests/test_support_bundle.py`).
