# Developer DAT hashing benchmark

From the checkout, run `python -m scripts.benchmark_dat_hashes --medium hdd --json sample1.nes sample2.gb`.
Repeat with a separately selected fixture corpus for SSD and NAS; use immutable, explicitly
named loose files only. The medium label is descriptive, not auto-detected. Keep other I/O
quiet and note shared/network conditions. Do not use live libraries while they are changing.

After an untimed warmup, comparisons alternate one and two workers. These are warm-cache
or mixed-cache hash-only measurements, not cold-cache or end-to-end DAT verification.
The script does not clear caches, modify ROMarr settings, or change any runtime defaults.
It emits aggregate counts and timings without paths. No worker setting is exposed in ROMarr.
A blocked OS read, particularly on NAS, can delay shutdown after Ctrl+C.
