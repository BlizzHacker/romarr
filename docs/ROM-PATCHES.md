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
