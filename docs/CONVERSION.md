# Converting a library: formats, preview and verified conversion

Choosing a format is a question about the **player**, not the file. The same
PlayStation 2 disc belongs in a CHD for PCSX2 and in a ZSO for Open PS2 Loader
on a real console; the same Wii disc belongs in an RVZ for Dolphin and a WBFS
for a real Wii. ROMarr shows you the choice before it converts anything, runs
the conversion through your [Compressatorium](https://github.com/pacnpal/compressatorium)
service, proves the result before it is allowed to matter, and never removes an
original unless you say so in so many words.

This builds on the Compressatorium integration that already powers batch
decompression (`POST /api/v1/decompress`). That one goes from compressed to
plain; this goes the other way, and plans it first.

## Use the Conversion page

Open **System → Conversion**. Enter a source folder and optionally an output
folder. Choose a platform, player and target format, or let ROMarr recommend
the format. Preview first, select the ready items you want, and choose **Run
selected conversions**. A run keeps every original. The page shows that the
request is in progress without guessing a percentage; per-file results appear
in **Run history** when a manifest is recorded.

To remove originals later, select a completed run and inspect each verified
output and its original file list. Check only the items you want to clean up,
choose **Remove selected originals**, then confirm the permanent deletion.
Nothing is preselected. The cleanup log records what ROMarr removed or kept.

## The four steps

| Step | Endpoint | What it does | What it writes |
|---|---|---|---|
| Preview | `POST /api/v1/conversion/preview` | Reads a folder and says what each file would become for a platform and player | nothing |
| Dry run | `POST /api/v1/conversion/run` | The same plan, plus the command to run it for real | nothing |
| Run | `POST /api/v1/conversion/run` with `"dry_run": false` | Converts, verifies, publishes, records a manifest | new output files and a manifest only |
| Cleanup | `POST /api/v1/conversion/cleanup` with `"authorize": true` | Removes the originals of one verified run | removes originals |

`GET /api/v1/conversion/formats?platform=psx` lists the players ROMarr has a
recommendation for and the format each reads. `GET /api/v1/conversion/runs`
lists recorded runs.

```json
POST /api/v1/conversion/preview
{ "directory": "/library/psx", "platform": "psx", "player": "duckstation" }
```

Each file in the answer carries its target format, the Compressatorium mode and
tool, the files it consumes, companions, an estimated saving range, how the
output would be verified, and a status. Folders must lie inside a library,
download or data folder ROMarr is configured for (or one named in
`ROMARR_IMPORT_ROOTS`); a request for anywhere else is refused.

## What counts as an answer

Nothing is silent. Every file ends in one of these:

| Status | Meaning |
|---|---|
| `ready` | ROMarr can convert it, with the mode and tool shown |
| `keep` | the player reads it as it is |
| `already-target` | it is already in a format the player reads |
| `restore` | the player needs a plain file and this one is compressed: use Decompress |
| `blocked` | it could be converted but something is in the way: an output already exists, or the tool is unavailable (an NSZ job without `prod.keys`, say) |
| `unsupported` | ROMarr or its tools cannot do it. A `code` and a plain-words `reason` say why |

A bare raw BIN, IMG or MDF may be recognised as a possible single data track
when its 2352-byte sectors and ISO9660 volume describe one contiguous data
image. The preview checks the geometry and descriptor, but does not infer a
missing table of contents. Explicitly select the item only if you know the
original disc was one data track; **Select all ready** excludes these trials.
During a run ROMarr checks every sector and creates a temporary BIN/CUE copy
for Compressatorium, then restores and compares the CHD bytes. Even a byte
match does not prove the disc layout: the result remains `unverified` and
cleanup and playlist replacement are not allowed. No space saving is
claimed. Real CloneCD, Alcohol and Nero containers, subchannel data and
ambiguous raw layouts still need their proper descriptors or conversion
to BIN/CUE first.

Unsupported codes include `no-tool` (the format has no Compressatorium mode:
PS1 EBOOT.PBP, WUA and WBFS today), `unsupported-image` (CloneCD, Alcohol,
DiscJuggler and Nero images not accepted by the current conversion path), `incomplete-set` (a cue
or gdi naming a file that is not there, or one outside its folder),
`compressed-source` (already CHD, CSO or similar: restore it first),
`platform-unknown`, `no-recommendation`, `unknown-player` and
`format-not-read`. Where a recommended format is unsupported but another one
the same player reads is not, the alternatives are listed; choose one
explicitly with `"format": "wux"`. ROMarr never substitutes silently.

## Multi-disc sets and companion files

A game on disc is rarely one file, and a conversion that treats it as one
either produces an image that will not boot or deletes the tracks a cue sheet
still needs. The preview therefore reads sets:

- **Cue and gdi sheets** are followed to the track files they name. A name that
  is absolute, climbs out of the folder, or points at a symlink leading out is
  refused.
- **`.m3u` playlists** are parsed. A listed disc that is missing, an absolute
  path and a path that escapes the folder are each flagged.
- **Multi-disc sets** are found by playlist, or by `(Disc 1 of 3)` in the name.
  Missing discs and a set with no playlist are reported, with the playlist ROMarr
  would suggest.
- **Companion files** are classified. A LibCrypt `.sbi` stays beside the
  converted image (or is copied to it). Saves, patches, cheats, art and notes
  are left alone and are **never** removed by cleanup. A patch beside a ROM is
  warned about: it applies to the original file, not the converted one.

After every disc of a set converts and verifies, ROMarr writes a new playlist
naming the converted files (`Game.chd.m3u`) beside the old one. The old
playlist is replaced by it only at cleanup, once every disc's originals are
gone. With `"create_playlists": true`, a set that had no playlist gets one.

## Verification, and why originals survive a run

A run does this, in order, and stops at the first failure:

1. Converts into a hidden staging folder beside the destination. Nothing is
   written under a final name yet. The service's reported output and each
   file returned by conversion or restoration must stay inside that job's
   staging directory; links and non-regular files are refused.
2. **Restores** the output with the inverse mode and compares **every byte**
   with the source (SHA-256 over the source's data files in reading order
   against the restored files). The output of a failed comparison is discarded.
   The created output's location, file identity and digest are checked again
   after restoration; a changed output is not published.
3. Publishes the verified output under its final name without overwriting
   anything. If the name appeared meanwhile, the run fails and the other file
   is untouched.
4. Writes a manifest (see below).

A run needs room for the output and for the restored copy, about twice the
source (three times for a raw CD trial, which stages a separate source copy),
and refuses to start without it. The staging checks reject stale or redirected
job outputs; the configured conversion service itself still needs to be
trusted with its access to the shared library folders.

Some outputs cannot be compared with their source, and ROMarr says so rather
than guess: a Dreamcast CHD (extracting one drops the gaps between tracks), an
XISO (it trims padding for good) and a ZAR (Compressatorium cannot extract one).
They are converted and reported `unverified`, and **cleanup will never remove
the original of an unverified output**.

Cleanup is a separate request on a recorded run and is refused unless
`authorize` is exactly `true`. Even then, for each item it re-reads the output
and checks it still matches the manifest, checks that every original is still
the file that was verified (a file replaced since is kept), and removes only
those files. Folders outside the configured roots are never touched, whatever
a manifest says.

## Tool versions

Every manifest records what ran: ROMarr's version, Compressatorium's version as
its `/health` reports it, the tools it said were ready, and which upstream
recommendation document the table was checked against. Compressatorium does not
report the version of each tool inside it, and the manifest says
`not reported by the service` rather than leaving a blank that looks like a
number.

## Estimated savings

The preview gives the real size of the files involved and a **range** for the
output, the typical output-to-input ratio for the format. The real figure is
known only after converting; audio-heavy discs and already-dense data come out
worse, and the preview does not pretend otherwise.

## Where the recommendations come from

The per-player table is ROMarr's own (`romarr/format_recommendations.json`).
It was written with reference to the "Recommended formats" section of
[rom-converto](https://github.com/DevYukine/rom-converto)'s
[`docs/formats.md`](https://github.com/DevYukine/rom-converto/blob/main/docs/formats.md)
by DevYukine, released under the **MIT licence**. ROMarr reimplements the choice
independently and copies none of that document's text; entries that come from
it are marked `rom-converto` in the table, and entries ROMarr added itself are
marked `romarr`. The upstream commit the table was last checked against is
recorded in the file (`f109a4f7a`, rom-converto v0.25.0, reviewed 2026-11-30).

rom-converto's recommendations change when an emulator learns or drops a
format. ROMarr does **not** follow them automatically, because a changed
default changes what operators do to a library that cannot be cheaply undone.
`scripts/check_format_recommendations.py` compares a copy of upstream's table
with ROMarr's and reports each difference with its blockers: the format does not
exist here, ROMarr cannot write it, or no round trip has been shown for it. A
change with blockers goes nowhere. A change without blockers still becomes a
default only through a reviewed edit to the table that names the new upstream
commit. At runtime ROMarr never reads the network for recommendations.

The tools behind the conversions are [Compressatorium](https://github.com/pacnpal/compressatorium)
by pacnpal, over its HTTP API; ROMarr includes none of its code.

## What is proven, and what is not

The planner, the verification logic and the cleanup rules are covered by tests
that use only synthetic files and a stand-in conversion service, so no real ROM
is ever involved. A stand-in proves ROMarr's decisions; it does not prove that
chdman, Dolphin, maxcso or the others round-trip a given disc.

The same flow was also run against a real Compressatorium container (v4.4.3)
with synthetic files: a two-track cue/bin (data and audio) to CHD with chdman, a
2048-byte-sector image to CSO with maxcso, and a handheld ROM to zip and 7z. Each
output was restored by the service and matched the source byte for byte, and a
cleanup then removed exactly the cue and track files and left the `.sbi`
beside the CHD. That is evidence for those tools on those shapes, not for every
disc: run a preview and a verified conversion on a handful of discs you own
before converting a library.

Two things the live run taught:

- **Run Compressatorium as the same user as ROMarr** (its `PUID` and `PGID`).
  ROMarr creates a hidden staging folder beside the destination; a service
  running as someone else cannot write into it and the job fails with
  "Permission denied". The run says so.
- **Older Compressatorium releases accept fewer cartridge extensions** for zip
  and 7z (v4.4.3 takes `.gb`, `.gbc`, `.gba` and `.nds` only). A refusal comes
  back as a failed item with the service's own reason and nothing is changed.
