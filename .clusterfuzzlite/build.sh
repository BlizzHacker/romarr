#!/bin/bash -eu
# Compile every fuzz/fuzz_*.py target into a standalone fuzzer. The targets only
# import ROMarr modules from the checkout (no third-party packages), so nothing
# is installed here. Seed inputs live in fuzz/seeds/<target>/ as text; the ZIP
# seed is generated here so the repository carries no binary files.
if [ "$(id -u)" -eq 0 ]; then
  echo "Fuzzer compilation must run as a non-root user." >&2
  exit 1
fi
cd "$SRC/romarr"
python3 - <<'PY'
import os, pathlib, zipfile
out = pathlib.Path(os.environ["OUT"])
seed = pathlib.Path("fuzz/seeds")
for target in sorted(seed.iterdir()):
    with zipfile.ZipFile(out / f"{target.name}_seed_corpus.zip", "w") as z:
        for item in sorted(target.iterdir()):
            z.write(item, item.name)
with zipfile.ZipFile(out / "fuzz_zip_directory_seed_corpus.zip", "w") as z:
    import io
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as zz:
        zz.writestr("Game (USA).sfc", b"\x00" * 64)
        zz.writestr("readme.txt", b"hello")
    z.writestr("valid.zip", inner.getvalue())
PY
for target in "$SRC"/romarr/fuzz/fuzz_*.py; do
  compile_python_fuzzer "$target" --paths "$SRC/romarr"
  cp fuzz/fuzz.dict "$OUT/$(basename "$target" .py).dict"
done
