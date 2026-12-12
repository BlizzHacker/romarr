# Copy games between your own ROMarrs, and with friends

Two ROMarrs can be linked so one copies games from the other instead of
downloading them again. The case this was built for is a ROMarr on your
Windows PC linked to the ROMarr on your home server: pick a game the server
has, and the PC copies it, checks every byte, files it in its own library,
installs the emulator it needs and sets it up, so the game is ready to play.

The same link works with a friend's ROMarr. A friend sees only what you
choose to show them, and copies only if you allow it.

## Link your PC to your server

1. On the **server**, open **Friends**, press **Invite Friend** and copy the
   invitation link and the claim code.
2. On the **PC**, open **Friends**, press **Redeem Invite**, and paste the
   link and then the code.
3. Back on the **server**, press **Confirm** next to the PC.
4. Still on the server, press **Sharing** next to the PC and press
   **This is my own device**. That shares everything, allows copying, and lets
   the PC install your emulators and BIOS files and keep its game saves
   on the server. If the PC can reach the
   server on your home network, put the server's home address in
   **Their address on your home network** on the PC's side (for example
   `http://192.168.0.5:6868`): copies then run at home speed when you are
   home and over the public address when you are not.
5. On the **PC**, press **Emulators** next to the server and tick
   **Install missing emulators and BIOS from here first**.

Now **Browse & Pull** on the PC shows the server's library. Pull a game and
it appears under **Transfers**. A copy that stops (a laptop closed, Wi-Fi
lost) keeps what it received; press **Resume** and it carries on from there.

## What "ready to play" does

After a game is copied, the PC sets up its system the same way the
**Emulators** page does: it installs the emulator, writes ROMarr's
recommended settings and copies the BIOS files the system needs. It takes
the emulator and BIOS from your server first and only then from the
emulator's official downloads. A system you already set up yourself is left
as it is.

This is on by default in the Windows app and can be switched off with
**Set up the emulator for games I copy** on the Friends page.

## Your server's emulators folder

ROMarr shares a folder named `emulators` at the top of a library or beside
it (RomM keeps its library as `library/roms/...`, so `library/emulators`
works). Each package in it is one emulator: a folder, a zip, 7z or tar
archive, or a portable program. Name it after the emulator, such as
`duckstation.zip` or `PPSSPP/`, so ROMarr can tell which one it is. Packages
for one system can be kept in a `windows`, `linux` or `mac` folder; the PC
only offers the ones that fit it.

Installer programs (`.msi`, `setup.exe`) are listed but never copied or run:
run those yourself.

## Your BIOS folder

On the Friends page, **BIOS folder** says where your BIOS files are. It can be
a network share, such as `\\nas\games\bios`, or a mapped drive, laid out
one folder per platform the way RomM does (`bios/psx/`, `bios/ps2/`,
`bios/saturn/` and so on). Left empty, ROMarr uses a `bios` folder at the top
of a library or beside it.

When a system is set up, ROMarr copies the BIOS files that system's emulator
needs from that folder into the folder its settings point the emulator at.
When the same file name is in two platform folders (`ps` and `psx`, say), the
one in the folder for the system being set up is used. A BIOS file the
emulator already has is never replaced. Anything still missing is then taken
from the linked ROMarr you chose as the emulator source.

On a server, the same folder is what friends allowed emulators and BIOS can
copy from. Only file names a ROMarr system setup asks for can be copied.

## Your game saves

Linked ROMarrs can also keep your game saves the same on both devices, and
with RomM, which is where Argosy keeps its saves. It is off until you switch
it on; see [SAVE-SYNC.md](SAVE-SYNC.md). The RomM side is tested against a
stand-in for RomM's saves API, not yet against a real RomM server and
Argosy, so treat that part as unverified until you have seen a save cross.

## Friends

A friend's link starts with nothing shared. Under **Sharing** you choose what
they see (nothing, named platforms, verified dumps, the libraries you pick,
or everything) and what they may do (see titles, play through your server,
or copy). Emulators and BIOS are a separate switch, off by default. You can
remove a friend at any time and their access ends at once.

Sharing games and BIOS files with someone else is generally only lawful when
they own the games themselves. Copying between your own devices is the
normal case this feature is for.

## Searching your library and your friends'

**Interactive Search** looks in your own library and every linked ROMarr or
RomM friend before it shows indexer results, and lists what it finds on top.
A copy you already have opens in one click. A copy a friend lets you copy is
queued with **Copy to my library** and arrives over the link, with no
download from an indexer. A copy a friend only shows can be added to Wanted.

The search forgives how titles are typed: "final fantasy 7" finds "Final
Fantasy VII (USA)" and "pokemon red" finds "Pokémon Red Version". It does not
mix up sequels, so "Super Mario Bros 3" never offers "Super Mario Bros. 2".
Each friend's sharing settings decide what is searched. A friend who does not
answer within ten seconds is named under the results and skipped.

This runs on the ROMarr server and its web page, so it works the same on
Windows, Linux and Android. The API is `GET /api/v1/release/linked?game=`.

## Not included

ROMarrs do not find each other on your network by themselves: linking always
starts with an invitation you send. That keeps an unknown device on the same
Wi-Fi from seeing your library.

The technical details are in [FEDERATION-PROTOCOL.md](FEDERATION-PROTOCOL.md).
