{ pkgs ? import <nixpkgs> {} }:

let
  inherit (pkgs) lib;
  python = pkgs.python3.withPackages (ps: [ ps.requests ]);
in
pkgs.stdenvNoCC.mkDerivation rec {
  pname = "romarr";
  version = "1.30.10";
  src = pkgs.fetchurl {
    url = "https://github.com/BlizzHacker/romarr/archive/refs/tags/v${version}.tar.gz";
    hash = "sha256-VARBdTyAjsVU9KLbZeIcVHWlD7FY8b/MFs1OC4qzvpA=";
  };

  nativeBuildInputs = [ pkgs.makeWrapper ];
  dontBuild = true;
  installPhase = ''
    runHook preInstall
    mkdir -p "$out/lib/romarr" "$out/libexec" "$out/bin"
    cp -r romarr "$out/lib/romarr/"
    printf '__version__ = "%s"\n' '${version}' > "$out/lib/romarr/romarr/_version.py"
    substitute ${../aur/romarr} "$out/libexec/romarr" \
      --replace-fail @romarr_lib@ "$out/lib/romarr" \
      --replace-fail @romarr_python@ '${python}/bin/python'
    chmod +x "$out/libexec/romarr"
    patchShebangs "$out/libexec/romarr"
    makeWrapper "$out/libexec/romarr" "$out/bin/romarr" \
      --prefix PATH : '${lib.makeBinPath [ pkgs.libarchive pkgs.coreutils ]}'
    install -Dm644 LICENSE "$out/share/licenses/romarr/LICENSE"
    runHook postInstall
  '';

  meta = {
    description = "Find, verify and file games into your library";
    homepage = "https://romarr.app";
    license = lib.licenses.mit;
    mainProgram = "romarr";
    platforms = lib.platforms.linux;
  };
}
