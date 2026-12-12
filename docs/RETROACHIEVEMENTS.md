# RetroAchievements checks for local media

Set `ROMARR_RETROACHIEVEMENTS_API_KEY` in the ROMarr **server** environment to
your RetroAchievements **Web API Key**, then restart ROMarr. Don't enter it in
the browser or expose it in a shared Compose file. For Compose, pass the key
from a private `.env` file through the optional environment entry. For a native
or LXC install, set it in the service's environment.

Open a local SNES or PlayStation game and select **Check RetroAchievements**.
ROMarr reads the exact local game once per check, compares its platform-specific
hash with the official game catalogue, and shows a link to the supported
achievement set when that exact dump matches. Similar names and artwork do not
count as evidence. ROMarr sends your key and console number to the fixed
RetroAchievements HTTPS API but sends **neither your ROMs nor their hashes**.
Console catalogues are cached in memory for a day; API errors are not treated
as missing achievements. No online credential is needed to browse Games.

Supported: SNES `.sfc` and `.smc` (including a 512-byte copier header); PS1
ISO9660 `.iso`, ordinary track-one `.bin` and `.cue`/BIN. Remote-only games,
CHD, archives, unusual discs, and other systems are not checked. This does
not yet scan the whole library, filter Games, or affect collection selection.

Synthetic SNES, ISO, and raw CUE/BIN fixtures were compared with
[rcheevos 1376722](https://github.com/RetroAchievements/rcheevos/tree/1376722fa59c223a7e7e79edc978e1c5fb6f74aa).
The [official catalogue API](https://api-docs.retroachievements.org/v1/get-game-list)
provides only the set of recognized hashes; it is not used as a ROM source.
