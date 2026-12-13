# Apply a ROM translation or hack

In **Games**, open a raw cartridge ROM from a configured folder library. Under
**Patched variants**, expand **Apply a translation or hack** and upload an
IPS, BPS or UPS file, or type its exact filename if it is already beside the
base ROM. BPS and UPS verify the source size and CRC32, the patch CRC32, and
the result CRC32. An IPS file does not identify the base: enter the SHA-256
from the patch author's instructions or another trusted record of the right
revision. An optional SHA-256 is also checked for BPS and UPS.

ROMarr writes a sibling named `Base [Patch title].extension`. If that name
exists, the request is refused. It doesn't unpack archives, change the base,
or apply patches automatically. The game page shows the variants recorded in
History, with the base, patch and output SHA-256 recorded for each successful
run. If a generated file is moved or deleted manually, the History record
is not removed. The ROM and result are capped at 64 MiB, and the patch at
16 MiB. On POSIX, the folder must support hard links for safe publication.
Remote libraries, disc sets, URLs and xdelta are not supported.

Format references used for the independent Python implementation:
[BPS specification by byuu](https://github.com/bates64/flips/blob/master/bps_spec.md),
[UPS specification by byuu](https://github.com/btimofeev/UniPatcher/wiki/UPS),
and [IPS format notes](https://zerosoft.zophar.net/ips.php).

## Patch a ROM during Manual Import

This separate, opt-in workflow requires `ROMARR_MANUAL_PATCH_ROOTS` to name the
absolute incoming folders the server may read. Separate multiple folders with
the host's path separator (colon on Linux); use dedicated import folders, not
a broad system directory. The source must be a loose cartridge ROM with an
exact same-stem lowercase extension sidecar, for example `Example.nes` and
`Example.ups`. The destination must be a configured local folder library.

1. Scan that directory under **Manual Import**.
2. Choose a platform and sidecar and select **Review patch import**. For IPS,
   enter the original ROM's expected SHA-256 from a trusted patch source;
   IPS does not carry this checksum. BPS and UPS must pass their own source,
   patch and output checksum checks.
3. Review the source/output fingerprints and destination, then explicitly
   confirm. ROMarr rechecks the file hashes and selected destination against
   the ten-minute preview and applies any enabled malware scanning. It writes
   only a new file, for example `Translations/Example [Patched UPS].nes`,
   and records the import. If that name already exists, nothing is replaced.
   The clean source and its sidecar are left in place.

Normal and bulk Manual Import still import the original. Automatic download
imports do not apply patches; URL fetching, xdelta, archives and disc sets
are not supported here. This Manual Import path requires POSIX-style pinned
directory support and a filesystem that permits same-directory hard links.
Windows and filesystems without those protections fail closed; the existing
game-detail patch action remains separate.
