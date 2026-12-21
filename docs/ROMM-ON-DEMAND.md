# RomM-On-Demand local preview

[RomM-On-Demand by joonboi and contributors](https://github.com/joonboi/RomM-On-Demand) is a separate, MIT-licensed native
engine, not an emulator. ROMarr's opt-in Linux desktop action uses ABI v1 to cache a selected,
legally owned RomM file, then opens it in the local emulator already configured
by ROMarr. The emulator starts after caching, not while bytes are streaming.
Native code, launch permission and credentials stay outside ROM Hub workers. This preview is not an installable ROM Hub plugin.

## Enable Play on this computer

Before these steps, the ROM Hub companion must be installed and enabled. Check
the approved-build prerequisites in the
[RomM-On-Demand host companion guide](ROM-HUB-HOST-COMPANION.md), then follow its
[local owner flow](ROM-HUB-HOST-COMPANION.md#local-owner-flow): **Install**
records the reviewed descriptor and **Enable** records your consent. Until both
are done, the **On-Demand: Download & Play** action stays unavailable, whatever
the variables below say.

1. Configure an emulator on the Linux computer that will play the game.
2. Use a dedicated ROMarr backend bound to 127.0.0.1, not a LAN or all-interface
   address. Do not publish this instance through a reverse proxy, tunnel,
   forwarding service or SSO. Request headers alone cannot distinguish a proxy
   that rewrites them. Set ROMARR_SSL_CERT and ROMARR_SSL_KEY to a trusted
   TLS certificate with IP subject alternative name 127.0.0.1 and its key.
   Open https://127.0.0.1:PORT directly and use the local ROMarr password
   (sign out and back in after enabling this preview). Never bypass browser
   certificate warnings. If certificate setup fails and the server falls back
   to HTTP, local play stays unavailable. Forward-auth, OIDC, API keys and scoped accounts are
   deliberately unsupported on the Play route. This is a preview with no
   independent operating-system per-launch grant.
3. Set these variables in an owner-only service environment file, then restart
   the local ROMarr process:

   - ROMARR_ON_DEMAND_ENABLED=1 and ROMARR_ON_DEMAND_DIRECT_LOCAL=1 (explicitly
     confirm this is a dedicated unproxied local backend)
   - ROMARR_ON_DEMAND_LIBRARY_ID: existing configured RomM library ID
   - ROMARR_ON_DEMAND_SERVER: HTTPS origin of that same RomM library
   - ROMARR_ON_DEMAND_USERNAME and ROMARR_ON_DEMAND_PASSWORD_FILE: a separate
     least-privilege RomM account and an absolute path to its owner-only (0600)
     password file, readable by the ROMarr service user
   - ROMARR_ON_DEMAND_NATIVE_LIBRARY and ROMARR_ON_DEMAND_NATIVE_SHA256:
     absolute operator-approved ABI 1 library path and approved SHA-256

   The native library and its parent directories must be owner-controlled,
   with no group/world write access, and native dependencies must be in
   trusted system loader paths. Start without LD_LIBRARY_PATH, LD_PRELOAD,
   or LD_AUDIT.
4. Open a game from that RomM source and choose **On-Demand: Download & Play**
   beside **Argosy Launcher setup** and **Open in RomM** in the game's action row.
   After the reviewed companion is enabled, Argosy Launcher's
   **Find a game for local On-Demand** in **Hub > Ecosystem** opens the
   ROMarr library; it does not launch Argosy or pick a game for you.
   Argosy Launcher setup opens its separate Android companion configuration.
   Argosy does not need to be installed or connected for local On-Demand play.
   ROMarr refuses games with sibling files and doesn't start a second request
   while one is preparing or running. The button follows ROMarr's download
   policy; enabling this preview cannot override a downloads-disabled mode.

Status is limited to idle, active, finished or failed. Use the desktop setup
and known configuration to troubleshoot; ROMarr does not send the local paths
or credentials back to the browser.

## Optional terminal entry point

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
example values are placeholders. For the terminal command, enter credentials interactively on the playing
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

Automated coverage includes a simulated engine. Separately, the private
Ubuntu 24.04 x86_64 package proof completed an authenticated local download and
played a synthetic MIT-licensed test cartridge through the distribution-signed
mGBA core. See the [isolated package proof](ROM-HUB-COMPANION-RELEASE-HANDOFF.md#private-opt-in-linux-bundle).
This is not streaming, a public installer, or other-device playback proof.


## Platform coverage

Upstream engine support does not itself provide ROMarr packaging or device
launch adapters. The native loader and cache modules share an ABI contract;
this first Play button is opt-in on a Linux desktop only.

| Target | ROMarr host integration status |
| --- | --- |
| Linux x86_64 | Private Ubuntu bundle played the test cartridge; public packaging and distribution are not verified. |
| Linux ARM64 | Native host packaging and emulator playback not verified. |
| SteamOS x86_64 / ARM64 | Same Linux contract; no Gaming Mode or Steam Deck launch/packaging verification yet. |
| Windows x86_64 / ARM64 | HTTP fixture passes on Windows with the engine mocked; signed native dependency loading and Windows launch setup are not enabled. |
| macOS Intel / Apple silicon | Trusted native library packaging, signing and local launch adapter not wired. |
| Android ARM64 | Needs JNI/CA trust bridge, app-private cache sharing and emulator intent adapter. |
| iOS / iPadOS ARM64 | Needs a signed native adapter and evidenced compatible play handoff under sandbox constraints. |
| Nintendo Switch ARM64 | Needs an independently built, approved homebrew host and platform play handoff; no ROMarr client path exists. |
