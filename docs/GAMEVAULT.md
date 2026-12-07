# GameVault

[GameVault](https://gamevau.lt) is a self-hosted library for PC games. It
watches its `/files` volume and indexes what lands there, so ROMarr files into
it the same way it files into a folder: add a library of type **GameVault**
under **Settings → Libraries** and give it the path where ROMarr sees
GameVault's `/files` volume.

- **PC games only.** GameVault has Windows and Linux game types and no ROM or
  emulator type yet, so set the library's **Platforms** to `win` (and `linux`)
  and keep a RomM, Gaseous, Retrom or folder library for everything else.
- **Names GameVault can read.** Each imported file is renamed to GameVault's
  convention, `Title (vX) (Year).ext`. Round brackets inside the title become
  square ones (`Game [GOTY]`), because GameVault strips round brackets, and
  the version is added only when the release name declares exactly one.
- **One file per game.** GameVault indexes archives, `.iso` images and single
  `.exe`, `.sh` or `.appimage` files. A multi-file install set filed as a
  folder is left as it is, because GameVault would list each file in it as
  its own game; prefer releases that come as one archive.
