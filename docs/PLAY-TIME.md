# Automatic play time

In **Settings → General**, enable **Record supported game launches in my play
journal**. This is off by default and independent of Discord Rich Presence.
The game page shows manual entries and supported automatic sessions with
second-precision duration; Stats includes both. The Library's Backlog
Roulette also has **Never played only**, which leaves out titles with any
recorded play time. Notes without a duration don't mark a title played.

- **Local emulator:** When ROMarr actually starts an emulator for a unique
  known library file and sees that process exit successfully, it records
  elapsed process time. It does not treat the Cartridge shell, storefronts,
  soundtrack/audio playback, dry runs, failed exits, or an unknown local
  file as a game session. It cannot tell whether an open native emulator
  was paused or unattended.
- **Browser:** The integrated RomM EmulatorJS player starts timing only
  after the emulator reports that the game started and its page is
  foregrounded. Hidden, unfocused, or idle browser players stop counting.
  A tab that vanishes records only time bounded by the last received
  heartbeat, not time that passed after it. The browser measures visible
  game time, not individual emulation-frame or menu-pause time.

Time tracking recognizes launches through the ROMarr backend, including its
local agent route. It does not infer game start or quit from the separate
Cartridge app's process. Packaged Windows app workflow and Cartridge's own
game-level launches have not been verified. Disabling the setting stops new timers;
completed entries remain. Restarting ROMarr discards unfinished timing.

The browser hook uses the [EmulatorJS lifecycle callbacks](https://emulatorjs.org/docs/options/).
