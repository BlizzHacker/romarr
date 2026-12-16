# RomM-On-Demand local preview

[RomM-On-Demand](https://github.com/joonboi/RomM-On-Demand) is a separate native
engine, not an emulator. ROMarr's opt-in host command uses its C ABI v1 to
fetch one explicitly selected, legally owned ROM file into a temporary cache,
then opens it in the local emulator already configured by ROMarr. The emulator
starts **after** the file finishes caching. This is install-and-play, not
instant streaming, and it is not a downloadable ROM Hub worker or native mobile
integration. Do not install native libraries from the Hub worker.

Run from a normal ROMarr source checkout on the computer that has the emulator.
Build the native engine yourself following upstream's build documentation, put
it and its dependencies in trusted operator-controlled locations, and verify the
library against the SHA-256 of your approved build. ABI is verified at runtime.
The command never installs an emulator, native library, or dependencies.

```sh
python -m romarr.romm_on_demand --library /absolute/path/to/libromm.so \
  --sha256 APPROVED_LIBRARY_SHA256 --data-dir /path/to/romarr-data \
  --server https://romm.example.com --platform snes --rom-id 17 --file-id 19
```

Use the numeric ROM and ROM file IDs from your authorized RomM catalogue (the
upstream validator or the authenticated RomM files API can show them); these
example values are placeholders. Enter credentials interactively on the playing
host. They are not sent to any plugin, supplied in command arguments, reused
from ROMarr, or saved by this integration. Use a trusted HTTPS RomM server and a
least-privilege account.

This preview supports one selected `.nes`, `.sfc`, `.gb`, `.gbc` or `.gba`
file up to 256 MiB. It does not infer a launch file, support archives or multi-file
sets, or make remote launch claims. Keep the foreground command running while
you play. If a process is killed unexpectedly, remove any abandoned
`romm-demand-*` private directories after the emulator exits. Saves configured
beside the ROM are temporary too; use an emulator configured with a separate
persistent save directory for play you want to keep.

Validation so far uses a simulated native engine and configured-launch callback;
no real native library, real ROMs, or operating-system-specific launch proof is
claimed.
