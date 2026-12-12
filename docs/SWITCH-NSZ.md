# Switch NSZ tools

ROMarr can turn Switch `.nsz` files back into `.nsp` itself, for the players and installers that cannot read NSZ. DBI and Tinfoil install NSZ directly, so you only need this for everything else. This covers what Switch Army Knife's "NSZ to NSP" button and `nsz -D` do, without a separate app.

## Where to find it

- **Switch page → Switch package tools.** Every `.nsz` in the inventory has **Convert to NSP** and **Verify** buttons, and `.nsp`/`.xci` have **Compress** when the nsz tool is installed (below). The card shows whether the converter is ready and lists recent jobs with their progress and result. XCI, XCZ, merging, splitting and firmware are covered in [Switch package tools](SWITCH-TOOLS.md).
- **On import.** Settings → Media Management → *Decompress Switch imports* (`decompress_switch_imports`, off by default) converts each imported `.nsz` to `.nsp`, and each `.xcz` to `.xci`, after it lands. It can't be on together with *Compress Switch imports*, which does the opposite.
- **API.** `GET /api/v1/switch/nsz` reports readiness and jobs; `POST /api/v1/switch/nsz/convert` with `{"platform": "switch", "file": "<path from the Switch report>", "action": "decompress"}` (or `verify`, `compress`) queues a job. A `path` inside the folders ROMarr already uses works too.

## What it does, and what it never does

- **No keys needed for NSZ to NSP.** An NSZ carries the AES-CTR key and counter of every section it compressed, so rebuilding the NCA is decompress-and-re-encrypt. ROMarr reads no `prod.keys` for this.
- **Every NCA is checked.** A rebuilt NCA must hash to its own NCA ID (its file name) or the whole NSP is thrown away. **Verify** runs the same check and writes nothing.
- **Safe writes.** Output goes to a hidden `.romarr-partial-…` file and is renamed to `Game.nsp` only after every check passed. An existing `.nsp` is never overwritten, and the `.nsz` is never changed or removed.
- **One job at a time** on a background thread, so a big cartridge doesn't slow the rest of ROMarr.

The rebuilt NSP keeps the NSZ's header layout, which is how nsz rebuilds the original NSP byte for byte. A standalone `.ncz` becomes a `.nca` the same way.

## Your keys, for the conversions that need them

Compressing NSP/XCI to NSZ/XCZ needs your console's keys. ROMarr runs the [`nsz`](https://github.com/nicoboss/nsz) tool for that (turning an XCZ back into an XCI is built in and needs no keys):

1. Install it on the ROMarr server: `pip3 install --upgrade nsz` (or point `ROMARR_NSZ_PATH` at it).
2. Put **your own** `prod.keys` on the server and set Settings → Media Management → *Switch keys file* (`switch_keys_path`) to it, or to the folder holding it.

ROMarr never ships, downloads, fetches or copies keys. It passes the path to nsz with `--keys`, runs nsz with a throwaway home folder so it can't pick up any other keys file, and reports only whether the file is there, readable and has a `header_key`. Key values never appear in the UI, the API, logs or backups.

The existing Compressatorium route for compressing imports (`compress_switch_imports`) is unchanged.

## Requirements

The converter needs zstd and AES-128-CTR, found at run time so ROMarr stays dependency-free:

| | Used first | Then |
| --- | --- | --- |
| zstd | `compression.zstd` (Python 3.14+, the Docker image) | the `zstandard` package, then the system `libzstd`, then ROMarr's own Python decoder |
| AES | the OpenSSL `libcrypto` Python already loads | the `cryptography` package, then ROMarr's own Python AES |

Each one passes a known-answer self-test before it's used, and the card names the ones in use. ROMarr's own decoder and AES are plain Python, so they work everywhere, including the Android app (whose Python has no zstd) and minimal Linux installs, but they are slow: roughly 5 to 12 MB/s for zstd and about 1 MB/s for AES. They only run when nothing faster is available. On Windows with Python 3.13 or older, install `zstandard` or use Python 3.14+ for full speed.

## Install over USB with DBI

The Switch page can hand files straight to DBI on the console, so you do not need NS-USBloader on another computer.

1. Plug the Switch into the computer that runs ROMarr.
2. On the Switch, open DBI and choose **Install title from DBIbackend**.
3. In ROMarr, open the Switch page and press **Install with DBI** beside an NSP, NSZ, XCI or XCZ file.

ROMarr only offers files from your Switch library, and DBI can only ask for the files ROMarr offered. It needs `pyusb` (`pip install pyusb`) and libusb on the computer. On Linux, add a udev rule for vendor `057e` so ROMarr can open the device without root. Windows needs the libusbK driver for the Switch, which Zadig can install. Android cannot reach a Switch over USB, so the card says so there. The protocol follows the public DBI backend description from the open-dbi project (Unlicense).

## Credits

The NSZ, NCZ and PFS0 layouts follow [nsz](https://github.com/nicoboss/nsz) by Nico Bosshard and Blake Warner (MIT License). ROMarr's reader and writer are its own code; no nsz code is included, and nsz itself is only run when you install it.
