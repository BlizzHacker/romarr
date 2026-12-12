# ROMarr for Nix on Linux

From the repository root, use **nix-build packaging/nix**, then run
**./result/bin/romarr** and claim it at http://127.0.0.1:6868. It uses
your nixpkgs channel and keeps data outside the Nix store, in your
user data directory. ROM Hub is not bundled. The derivation uses the
same pinned release archive as the Arch and Homebrew packages.

This is an in-repository recipe, not a nixpkgs listing. The source archive
and shared launcher are verified; a native Nix build remains to be tested.
