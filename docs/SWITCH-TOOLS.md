# Switch package tools

ROMarr does the package work that Switch Army Knife (SAK) does on a desktop, on your server, from the Switch page. It reads and writes all four Switch package formats: NSP, NSZ, XCI and XCZ.

| Job | SAK | ROMarr | Keys |
| --- | --- | --- | --- |
| NSZ to NSP | yes (nsz) | built in, every NCA verified | no |
| XCZ to XCI | yes (nsz) | built in, card hashes rewritten | no |
| XCZ to NSP or NSZ | no | built in | no |
| XCI to NSP | yes (4NXCI) | built in | no; with your keys the NCAs are also marked as downloaded content, as 4NXCI does |
| NSP or NSZ to XCI | yes | built in | yes |
| NSP to NSZ, XCI to XCZ | yes (nsz) | through the nsz tool | yes |
| Merge a game, its updates and DLC | NSP or "update XCI" | one NSP/NSZ, or one XCI | NSP no, XCI yes |
| Split and join for FAT32 | yes | yes (NSP folder of 00, 01, …; XCI .xc0, .xc1, …) | no |
| Extract firmware from a card | yes | yes (the card's update partition, into a folder) | no |
| Verify | no | any package: every NCA hashed against its ID | no |
| Inspect | no | files, partitions, title IDs from tickets, possible conversions | no |

## Where to find it

- **Switch page → Inventory files.** Each file has buttons for what it can become (for example **Convert to NSP**, **Make XCI (your keys)**, **Extract firmware**, **Verify**, **Split for FAT32**). A game with more than one file also gets **Merge … into one NSP** and **Merge into one XCI (your keys)**. The **Switch package tools** card lists jobs with their progress, result and any note.
- **API.** `POST /api/v1/switch/package` with `{"platform": "switch", "file": "<path from the Switch report>"}` inspects a package. `POST /api/v1/switch/package/run` queues a job: `action` is `convert` (with `to`: `nsp`, `nsz` or `xci`), `verify`, `merge` (with `files`, `name` and `to`: `nsp` or `xci`), `split`, `join` (a split NSP folder or an `.xc0`), or `firmware`. A `path` inside the folders ROMarr already uses works in place of `platform` and `file`.

## Safety

- Every output goes beside its source under a hidden `.romarr-partial-…` name and is renamed only when the job finished and every NCA whose name is its ID hashed to that ID. An existing file or folder is never overwritten, and the source is never changed or removed.
- Jobs run one at a time on a background thread, with NSZ jobs.
- Paths are confined to the Switch library (or the folders ROMarr already uses); names inside packages that try to leave their folder are refused.

## Your keys

Three jobs read your keys file (Settings → Media Management → *Switch keys file*, `switch_keys_path`): NSP or NSZ to XCI, merging into an XCI, and the installer fix for XCI to NSP. They use `header_key`, and for title-key NCAs `titlekek_XX` and `key_area_key_application_XX`. ROMarr never ships, downloads, fetches or copies keys; it reads the file for the job and never logs, stores or returns a value. When a key is missing the job stops and names the key it needed.

What those jobs change:

- **To a game card (XCI).** Each NCA header is decrypted, the title key from the package's ticket is put back into the NCA's key area, the rights ID is cleared and the NCA is marked as game card content. Tickets and certificates are left out, as a card holds none. The card has empty update and normal partitions and an unsigned header, like every converted XCI; emulators and installers accept it.
- **XCI to NSP with keys.** Game card NCAs are marked as downloaded content. Without keys the NSP still works with DBI and Tinfoil, and the job notes that other installers may not take it.

A rewritten NCA no longer hashes to its own name, because its header changed. ROMarr verifies the source content before it is rewritten; running **Verify** on the converted file afterwards reports those NCAs as failed, which is expected for any converted card or NSP.

## Android, Linux, Windows and macOS

Everything here is plain Python plus whatever zstd and AES the host already has, so the same tools run in Docker, on a Linux or Windows install, on macOS and inside the Android app. Where the host has no zstd or no OpenSSL (the Android app's Python has no zstd), ROMarr uses its own pure-Python zstd decoder and AES, which are slower but give the same output. See [SWITCH-NSZ.md](SWITCH-NSZ.md#requirements) for the order they are tried in.

## Not built in

- **Compressing to NSZ/XCZ** still runs the [nsz](https://github.com/nicoboss/nsz) tool with your keys (see [Switch NSZ tools](SWITCH-NSZ.md)).
- **Save data from a card's user partition, NRO forwarders and SD card formatting** are desktop jobs: they need a console dump, signing tools or the SD card plugged into the machine, so ROMarr leaves them to SAK and the console.

## Credits

ROMarr's code is its own; nothing is copied from these projects. Formats follow the [Switchbrew wiki](https://switchbrew.org/) and the behaviour of [Switch Army Knife](https://github.com/dezem/SAK), 4NXCI, hactool and [nsz](https://github.com/nicoboss/nsz) (MIT).
