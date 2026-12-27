# Feature reference

Start with the [setup walkthrough](GETTING-STARTED.md) for your first import. This page covers the options you can add afterwards.

## Search and automation

**Interactive Search** shows releases from configured indexers and enabled searchable plugins, with scores and rejection reasons. You choose the grab. **Add New** asks ROMarr to select a suitable result. Requests without a usable result can remain on **Wanted**.

**Paste a link** (in Interactive Search, or `POST /api/v1/release/push`) grabs a magnet, `.torrent`, `.nzb`, file-host or direct link you already have, and sends it through Queue, History and import like any grab. See [Paste a link](PASTE-A-LINK.md).

**System → Tasks** shows scheduled jobs, their intervals and their latest results. Completed-download import, wanted searches, RSS, lists and update checks can be managed there. A working connection does not guarantee that a source holds the file you want.

Failed or stalled releases may be blocklisted with a reason, allowing another result to be tried. So is a download that finished but holds no ROM for the platform you asked for, such as the Nintendo DS version of a Game Boy Advance game: the release, or the one file taken from a collection, is blocked for that platform only, so a request for the other one can still use it. A finished update that is no newer than the one in the library, or is for another title ID, is blocklisted too (see [Updates and DLC](UPDATES-AND-DLC.md#updates-you-already-have)). When downloads of one game keep dying with no import between them, the first two are replaced at once; from the third, the replacement waits for the Wanted backoff, as long as the Wanted search is on and the game is monitored. Until that search is due, RSS sync and other automatic grabs skip the game too (a manual request still grabs it). An integration request (Cartridge, Seerr-style peers) on such a game stays `searching` while it waits, and the later automatic grab carries it, so its progress and imported assets still reach the request. Inspect **Queue**, **History** and **Blocklist** when a request is not progressing.

A release must name the game you asked for and no other. Words after the name that are not release metadata make it another title, so a search for *BioShock* refuses `BioShock.Infinite.XBOX360-COMPLEX`. Regions, languages, platforms, release groups, disc numbers, DLC suffixes and named editions (*Game of the Year*, *Complete Edition*, *Platinum Hits*) do not count. Where the extra word may mean another version of the game (*Remastered*, *HD*, *Ultimate*, *Gold*), the release is still usable but ranks below the exact title. Interactive Search lists refused releases with the word that refused them. If a subtitle does name the same game, grab the release there by hand, or add its name under the game's **Additional titles** so automatic searches accept it. An Interactive Search over every platform is for browsing, so there longer names only rank lower.

A `.zip` or `.7z` ending is not evidence of a platform, because an archive can hold anything. Such a release needs the platform's name, a real ROM or disc extension, its indexer category or another platform signal. Arcade boards and other systems where the archive is the ROM keep it as evidence. When a title names no platform at all, an indexer category that belongs to one other console refuses it: `Bionicle Heroes (us)` filed under Console/NDS is not taken for a Game Boy Advance request. A title that does name the platform wins over the category, because some indexers file several handhelds in one place.

Demo, kiosk and trial builds are refused, as are executables named like a ROM or disc image (`Game.iso.exe`); a PC release may still be an installer. **Settings → Profiles** also holds a Usenet minimum age, which waits for a new post to reach your news server, and a Usenet retention, which skips posts your server has already expired. Both are off at 0. An `.nzb` result in a Torznab feed is sent to the Usenet client.

ScreenScraper can be added under **Settings → Metadata**. It identifies a verified ROM by its hash and needs ScreenScraper developer credentials. SteamGridDB, with a free API key, only supplies a cover when the provider that named the game had none.

### Hydra Launcher sources

A **Hydra Launcher source** is a JSON list of releases and download links. Use **Settings → Indexers → Hydra Launcher sources** to check a URL or browse the community catalogue. The preview identifies the download clients needed for that source before you save it. See the [Hydra setup guide](HYDRA.md) for the full walkthrough. ROMarr caches the source contents for up to an hour.

Console sources such as Redump, No-Intro and Rutracker consoles name each row's platform. That platform counts as evidence for it, and a row filed under a different platform is refused, so a PS2 request never takes the PS3 game of the same name. Magnets go to your torrent client, links to a file go to Mister Download Manager or Direct HTTP, and links to a file host's page (1fichier, Gofile, pixeldrain and others) take the first route that can fetch them: the host's own public download API where it has one, otherwise Real-Debrid or AllDebrid. A row's other links are kept as mirrors and tried in turn. ROMarr never solves a captcha or waits out a free-download timer; a link nothing can fetch fails the grab with the host's name and what to add. The reader is ported from RetroArr (MIT).

## Files, verification and names

The importer reads supported archives, identifies ROM candidates and files them under the destination platform. Multi-track discs need all referenced tracks. Arcade/Neo Geo and DOS archives can be kept intact because their internal layout matters to the emulator.

DAT checksums distinguish **verified**, **bad dump** and **unknown**. Every member must match for a multi-file set to be verified; a conflicting member makes the set bad, while an unidentified member prevents verification. A matching title alone does not verify the bytes. Manual Import refuses bad dumps unless explicitly overridden. Completed-download imports record the verdict and can retain them; verified-only workflows refuse any result that is not verified. Unknown files are not automatically treated as bad dumps.

### Browser uploads for Manual Import

In **Manual Import**, drop or pick files, then choose **Stage selected files**.
Put all paths referenced by a loose disc set in the same batch as separate files
at the same level; uploads do not accept directory trees. This does not add
anything to your library. Once the transfer is complete, choose **Preview
uploaded files** and confirm which files to import. The existing Manual Import
pipeline handles archive reading, DAT verification, and any scanner you enabled.
Staging alone is not a malware scan or a verification verdict.

The authenticated upload accepts up to 32 files and 8 GiB per batch (eight
staged or active batches per ROMarr process). It streams at most 8 MiB per HTTP
request and checks staging disk space before accepting a batch and each chunk.
If using a reverse proxy, allow at least an 8 MiB request body. On a dropped
connection, keep the same browser tab open and select **Resume upload**; ROMarr
continues from its last acknowledged byte. Refreshing the tab or restarting
ROMarr loses the browser's resumable session. A session identifier alone is
not a credential; uploads require the same operator authentication used by
Manual Import and are unavailable when ROMarr authentication is disabled.

Staging lives under the configured ROMarr data directory, separate from the
library. Choose **Discard staged files** to remove staging immediately without
removing anything already imported. Staging expires after 24 hours without
activity and is checked hourly.

**Settings → Media Management → Rename on import** controls canonical naming for verified single-file imports. With it enabled, a verified file can use the DAT's canonical name while retaining its source extension. Disable it to preserve the source filename. Unknown files preserve their names. Importing preserves the source, and an existing destination is not overwritten. This does not rename a library in place or migrate its platform folders; those need a separate preview and are [planned](../ROADMAP.md).

### Batch decompression

**System → Tasks → Decompress** (or `POST /api/v1/command` with `{"name": "Decompress"}`, plus `dry_run` and `delete_originals`) decompresses a library that was compressed. Compressed disc and console images (CHD, RVZ/WIA/GCZ, NKit, Z3DS, NSZ/XCZ, CSO/ZSO/DAX, WUX) and a `.7z`/`.zip` holding one cartridge ROM go to a [Compressatorium](https://github.com/pacnpal/compressatorium) sidecar. Set its address on the preinstalled **Compressatorium** plugin's card in **Hub → Plugins** (the API key is kept in ROM Hub's secret store), or with `COMPRESSATORIUM_URL` and `COMPRESSATORIUM_API_KEY`, which take precedence. Mount the library into Compressatorium at the same path ROMarr uses. ROMarr reads each CHD's header to ask for the right chdman mode (CD, DVD, hard disk, LaserDisc or raw), and it skips work for a tool the service reports unavailable, such as NSZ without `prod.keys`, instead of queueing a job that can only fail.

**Converting a library** goes the other way, and plans first. `POST /api/v1/conversion/preview` (and a **Format preview** form on the Compressatorium plugin's card) reads a folder and says, for a platform and the player you use, which format each file should become (CHD, RVZ, CSO/ZSO, Z3DS, NSZ, WUX, zip/7z), what ROMarr or its tools cannot do and why, which cue/gdi tracks, `.m3u` playlists, multi-disc sets and companion files are involved, and an estimated saving range. It writes nothing. A real run (`POST /api/v1/conversion/run` with `"dry_run": false`) converts into a staging folder, restores the output and compares every byte before publishing it, records the tool versions in a manifest, and **never removes an original**; that is a separate `POST /api/v1/conversion/cleanup` that needs `"authorize": true` and refuses anything it could not verify. The recommendations were written with reference to rom-converto's (DevYukine, MIT); see [Converting a library](CONVERSION.md).

RAR archives, split RAR sets (`.part01.rar`, `.rar` + `.r00`, `.001`) and any other `.7z`/`.zip` (a zipped cue/bin, a multi-disc set) have no Compressatorium mode, so ROMarr extracts them itself with the same readers the importer uses. These run without the sidecar. One file lands beside its archive; several land in a folder named after it. Nothing is overwritten, and partly extracted output is never left under a final name. Every output is checked against the loaded DATs. An original (for a RAR set, every volume) is deleted only when deletion was asked for and every output verified. A dry run lists which engine would handle each file.

### Switch compression on import

**Settings → Media Management → Compress Switch imports** sends each imported Switch `.nsp` to the same Compressatorium sidecar as an `nsz_compress` job. It is off by default. **Also compress XCI imports to XCZ** adds `.xci` files, is off by default as well, and shows a warning when ticked. An `.nsz` or `.xcz` is already compressed and is left alone. **NSZ compression** takes `solid:<level>` or `block:<level>` with a level from 1 to 22, and defaults to `block:18`. Block mode keeps random access in an NSZ, and an `.xci` is always sent as block because an XCZ cannot be solid.

Compressatorium removes the original only after the compressed file passes its round-trip check. ROMarr then points the hash index, queue row, and published request assets at the `.nsz` or `.xcz` before asking the library server to rescan. After three hours ROMarr requests cancellation and checks an unresolved job in the background, including after a restart. Failed and cancelled jobs keep the original. The outcome is recorded in **History** as a `compress` event. Compressatorium rarely rebuilds an XCI byte for byte, so most `.xci` jobs end failed with the original kept, which is why XCI has its own setting. ROMarr handles no keys: the sidecar needs the operator's own `prod.keys` (its `SWITCH_KEYS`), and without them its nsz tool is reported unavailable and no job is submitted.

## Collections and existing set torrents

![Collections 1G1R comparison and set torrent planner](img/collections.png)

**Collections** compares a loaded DAT with the selected library/platform. You can review missing entries and apply the available region/1G1R policy. A DAT describes a set; it does not supply downloads. The [Collections guide](COLLECTIONS.md) walks through a first set, every option, worked examples and every status and error.

For an existing qBittorrent or Transmission set torrent, selective acquisition first previews matched files and sidecars. ROMarr changes file priorities for a batch within your staging budget, verifies downloaded data before importing, and saves progress across restarts. Completion or cancellation restores the original file selection, priorities and paused state. The workflow does not delete the source torrent or its original downloaded data. Account for those source files separately from the staging budget.

The source picker lists only torrents that look like game sets: ROMarr's own category, a games or ROMs category, a set name such as No-Intro, Redump or TOSEC, or a console name. Torrents in a Radarr, Sonarr or music category, or named with video release tags such as S01E02, 1080p or x264, are hidden and counted, with a link to show them anyway.

If the torrent client is offline when you cancel, the batch stays in *restore needed*: reconnect the client, then use **Restore torrent priorities** in Collections. If ROMarr reports that the selection was changed outside it, restore the file selection in the client yourself before retrying.

To grab an exact file directly from Search, use qBittorrent, Standalone BitTorrent (MDM), TorBox or Real-Debrid. A collection row goes to the first enabled client that can pick one file, so a Transmission client earlier in the list does not block it. TorBox fetches the whole collection torrent on its own servers, or uses its cache, and ROMarr downloads only the chosen file. Real-Debrid downloads only the chosen file. A very large collection can still be refused by the debrid account's size limit; the queue row says so.

[Rebuild MAME sets](ARCADE-REBUILDS.md) into a separate verified copy with Igir.

## Exact duplicates

Open **Stats → Audit** and select a platform. Review the exact duplicate preview, including the keeper, candidate and recoverable bytes. Select candidates to move them into quarantine under the library root.

Quarantine rechecks the selected bytes and keeper before moving files and writes a manifest for recovery. **Restore** refuses to overwrite another file and checks that the quarantined content still matches. Region variants, revisions and different-platform releases are not duplicates merely because their titles look alike.

Quarantine is reversible storage; it is not permanent deletion. Keep the quarantine directory and manifests together if moving or backing up your library.

[LaunchBox and MobyGames metadata catalogs](METADATA-CATALOGS.md) can identify compatible games by platform and title.

## Multiple libraries

**Settings → Libraries** can hold more than one destination. Mark a default and use platform rules to route particular systems elsewhere. Every destination needs its own path as ROMarr sees it, even if its server API is reachable.

For Gaseous, use the appropriate import directory or its background library scan. A reachable server and a successful file copy do not prove that its catalogue has refreshed; check the backend's task/scan result.

The **folder** destination needs only a path. Frontends such as ES-DE, Batocera and EmuDeck still have their own expected directory names and emulator configuration. Check a small import before adopting a whole collection. A folder or RetroBat library can also get box art and gamelist metadata on disk; see [Box art for folder libraries](FOLDER-MEDIA.md).

Genesis imports use the RomM filesystem slug `genesis`. Existing `genesis-slash-megadrive` folders are not moved automatically; keep an explicit mapping or plan a migration.

[Export RetroArch playlists, Pegasus metadata and Steam Deck desktop launchers](PORTABLE-EXPORTS.md) without changing your device.

## Game tags

Open a library game to add or remove labels in **Tags**. In **Games**,
use **Filters and sort → Any tag** to narrow the list, or **Edit tags for
selected games** to add or remove one label from the checked games.
**Select all shown** selects the loaded games, not the entire library.

Tags are saved in ROMarr and apply to a specific library entry. Playnite JSON
includes a `tags` array where present; LaunchBox XML includes tag text in Notes
and ES-DE / EmulationStation includes it in the gamelist description.

## ROM translations and hacks

[Apply an IPS, BPS or UPS patch](ROM-PATCHES.md) from a local folder game without changing its base ROM.

[Track play time for supported launches](PLAY-TIME.md) alongside your manual journal.

## Players and modern consoles

**System → Platforms** reports the routes configured for your install. A browser player, RetroArch server or Moonlight host is a separate component with its own core, format and firmware requirements. A catalogue row without a file cannot be played or downloaded locally.

Supported optical systems include PlayStation 2, Dreamcast, GameCube, Saturn, PSP, Neo Geo CD and Amiga CD32. Import support and playback support are separate: your player needs the relevant core and firmware.

| Route | What it means |
|---|---|
| **EmulatorJS** | Browser playback through a compatible library server and installed core; support depends on the file/platform. |
| **Stream** | Playback on a configured server. `STREAM_SERVER_URL` connects the headless RetroArch service; Moonlight hosts have separate settings and requirements. |
| **Archive.org** | An external item's supported in-page emulator, where the source provides one; it is not local playback for every system. |
| **Download** | Retrieve an existing local file for a player elsewhere. A catalogue entry without bytes does not provide a working download. |

ROMarr can expose routes through configured EmulatorJS, Ruffle, js-dos, Emularity or streaming hosts where appropriate. This is not a promise that every platform/format runs in a browser. Read the page's reason when a route is unavailable.

Advanced streaming setup and validation limits are in [streaming hosts](design/streaming-hosts.md). PS4/PS5 packages and PS Vita formats have [separate search/import limits](MODERN-CONSOLES.md); ROMarr does not install them onto a console or provide browser emulation for those systems.

## Browser downloads

A normal file URL can use the **Direct HTTP** client. Use **Headless Browser** only for a supported source that needs a browser-controlled download.

The standard Docker image is Alpine and does not include the Playwright client. For Docker browser mode use:

```text
ghcr.io/blizzhacker/romarr:browser
```

That image includes the Playwright client, not Chromium. Run a compatible Playwright server separately and enter its WebSocket address in the client's **Browser Host** field. The currently pinned client/server version is **1.65.3**:

```bash
docker run -d --name playwright --restart unless-stopped -p 3000:3000 \
  --init --ipc=host mcr.microsoft.com/playwright:v1.65.3-noble \
  npx -y playwright@1.65.3 run-server --port 3000 --host 0.0.0.0
```

Use `ws://HOST:3000` as Browser Host, with an address reachable from ROMarr. Keep this endpoint on a trusted network. Client and server Playwright versions must agree. A source install can install Playwright and Chromium into its own environment instead; browser binaries require substantially more disk and RAM than the base app.

CAPTCHAs, access challenges and blocked downloads can stop a fetch. The client reports the reason; it does not promise to bypass source restrictions.

`GET /api/v1/downloadclient/browser` reports availability and why the client cannot run when a requirement is missing.

## Cloud storage and file-host accounts

Connect Google Drive, OneDrive, Dropbox, MEGA, Box, pCloud, S3/B2/Wasabi/R2 and every other provider rclone supports, or use the built-in Google Drive and OneDrive clients. Jobs back up, mirror or offload library folders, import from a cloud folder or a Google Drive share link, and back up ROMarr's settings; an rclone mount can be a library root. Rapidgator and 1fichier premium accounts fetch those hosts' links, and MultiUp links are split into their mirrors. See [Cloud storage](CLOUD-STORAGE.md).

## Handheld Sync

A built-in plugin, off until you switch it on in **Hub → Handheld Sync**. It builds a folder per handheld OS from RomM (ROMs hardlinked, BIOS files downloaded and checked against RomM's MD5 when RomM has one), pushes it to the device over SFTP with rclone, and adds RomM collection tools and catalogue audits. The workflow comes from [RetroBridge](https://github.com/gerpy/retrobridge) by Tokumeino, rewritten for ROMarr. See [Handheld Sync](HANDHELD-SYNC.md).

## Send to devices

Built-in plugins, one per emulator, frontend, FPGA console, flash cart or handheld, each off until you switch it on in **Hub → Send to devices**. A plugin copies or hardlinks games into the layout its device expects, adds BIOS files and saves, and writes or merges the device's own settings files (romlists, playlists, INI paths). Sends never delete, keep files that differ unless told otherwise, never replace saves, and stay inside the destination. See [Send to devices](SEND-TO.md) and the [plugin list](targets/README.md).

## Notifications

![Notification providers in Settings -> Connections](img/connect.png)

**Settings → Connections** configures notifications such as Discord and generic webhooks. Use **Test** before saving. A failed test reports the endpoint's HTTP status and available response detail. A 403 can be an upstream permission, webhook or access-policy problem; copying ROMarr settings cannot grant access the endpoint refuses.

43 more connection types ship as built-in plugins, off until you turn one on under **More connection types** on the same page: chat apps (Matrix, Microsoft Teams, Google Chat, Mattermost, Rocket.Chat, Zulip, Webex, Feishu/Lark, DingTalk, WeCom), push and mail (Pushbullet, Signal, Bark, Prowl, Join, Pushcut, Simplepush, LINE, email over SMTP), media servers that rescan after an import (Plex, Emby, Jellyfin, Kodi, Navidrome and compatible OpenSubsonic servers, Komga, Kavita), home automation (Home Assistant, MQTT, openHAB, Domoticz, ioBroker, Hubitat), monitoring and logs (Uptime Kuma, Healthchecks.io, Cronitor, InfluxDB, syslog, Grafana Loki, Splunk, Graylog, PagerDuty, Datadog) and IFTTT. Each has its own page under [Connections](connections/README.md).

Do not post webhook URLs in bug reports: the URL may contain the credential. A successful test confirms that test's delivery, not that all future messages will be accepted.

A generic webhook with a **Signing Secret** (16 characters or more) signs each delivery. Verify it on the receiver by computing HMAC-SHA256 of `<X-ROMarr-Timestamp>.<raw body>` with the secret and comparing it with `X-ROMarr-Signature` (`sha256=<hex>`). `X-ROMarr-Delivery` is the same on every attempt; a receiver that is down or answers 408, 429 or 5xx gets two more attempts. When **Public URL** (or `ROMARR_PUBLIC_URL`) is set, grab, import and failure messages link to the Queue or History page.

## GG Requestz

GG Requestz sends approved requests to ROMarr. Open **System → Status**, select **Show Advanced**, and use **GG Requestz Webhook** for your install. Configure the webhook in **GG Requestz**, not as a ROMarr shell command:

```env
REQUEST_WEBHOOK_URL=http://romarr:6868/api/v1/webhook/ggrequestz?apikey=<ROMARR_API_KEY>
```

`GGREQUESTZ_URL` goes the other direction: it tells ROMarr where the GG Requestz page is for its link/status check. It does not configure request delivery. Set `REQUEST_WEBHOOK_URL` in GG Requestz for delivery to ROMarr.

The `romarr` hostname works only when both containers share a network where that name resolves. Otherwise use ROMarr's reachable host address. GG Requestz versions that send only approved requests need approval or their `request.auto_approve` option enabled.

The URL contains your API key; treat it as a password. A reachable GG Requestz page does not prove it has an outbound webhook configured.

## Stats, friends and artwork

- **Stats card:** the Stats page downloads an SVG card of your library (games, completed, playing, hours logged, top platforms) to share wherever you choose. ROMarr posts nothing for you.
- **Friend leaderboard:** linked friends who turn on **Share my stats with friends** appear in a leaderboard on the Stats page, ranked by completed games, hours, games or platforms. See [leaderboard stats](FEDERATION-PROTOCOL.md#leaderboard-stats).
- **Artwork compositor:** `GET /api/v1/game/art.svg?platform=…&title=…&layout=grid|wide|hero|square` lays a game's stored cover out at the sizes Steam, Playnite and ES-DE use, with the title on it.
- **Discord status:** show the game ROMarr launched in your Discord status. See [Discord](DISCORD.md#show-what-you-are-playing-rich-presence).
- **DBI over USB:** install Switch files straight to the console. See [Switch NSZ tools](SWITCH-NSZ.md#install-over-usb-with-dbi).
- **Database and shared cache:** keep state in SQLite, PostgreSQL or MariaDB, and share a Redis cache between instances. See [Install](INSTALL.md#keep-state-in-a-database).

## API

The schema at `/api/v1/openapi.json` describes the current routes on your install. Use an API key from **Settings → General** with an `X-Api-Key` or `Authorization: Bearer` header.

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/game?tag=…` | Library catalogue, optionally filtered by a tag |
| `POST /api/v1/tag` | Add or remove labels using the catalogue row’s `tag_id`, or a bulk `ids` array |
| `GET /api/v1/wanted/missing` | Requested games not imported yet |
| `GET /api/v1/queue` | Current downloads |
| `GET /api/v1/history` | Recorded actions and results |
| `GET /api/v1/release?game=…&platform=…` | Scored release search |
| `POST /api/v1/release/grab` | Grab a release by its search-issued ID |
| `POST /api/request` | Request a game |
| `POST /api/v1/command` | Run a task |
| `GET /api/v1/system/status` | ROMarr and dependency status |

Release grabs use the ID returned by search so clients do not need indexer download URLs containing credentials. [Authentication and environment reference](INSTALL.md#configuration-reference).

## Further reading

- [ROM Hub plugins](PLUGINS.md)
- [Unpacking FitGirl and DODI PC repacks](PC-REPACK-UNPACKER.md)
- [Federation protocol](FEDERATION-PROTOCOL.md)
- [Copy games between your own ROMarrs, and with friends](LINKED-DEVICES.md)
- [Keep game saves the same on every device](SAVE-SYNC.md)
- [Dated test evidence and known gaps](PROOF.md)
- [Roadmap and community requests](../ROADMAP.md)

### Real-Debrid and Prowlarr magnet redirects

When Prowlarr returns a download-proxy URL that redirects to a magnet,
ROMarr resolves it locally before handing the magnet to Real-Debrid.
Only the configured Prowlarr origin is fetched; redirects to another HTTP
origin are refused. Prowlarr credentials stay on the ROMarr-to-Prowlarr
connection, and the magnet is validated before handoff.

Direct magnets continue to work. If the proxy returns an actual torrent file
instead, this magnet-only Real-Debrid path reports that clearly; use a client
with torrent-file upload support for that result.
