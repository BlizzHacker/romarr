#!/bin/sh
# Regenerate the hash-pinned lock files in locks/ with uv, run from a container
# pinned by digest so the result does not depend on what is installed locally.
# Needs Docker. Review the diff: every package and every file hash is listed.
set -eu
cd "$(dirname "$0")/.."
UV=ghcr.io/astral-sh/uv:python3.13-bookworm-slim@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca
docker run --rm -v "$PWD:/work" -w /work "$UV"   uv pip compile --generate-hashes --universal --python-version 3.13   locks/ci.in -o locks/ci.txt

docker run --rm -v "$PWD:/work" -w /work "$UV" \
  uv pip compile --generate-hashes --universal --python-version 3.15 \
  --no-emit-package rom-hub locks/alpine-runtime.in -o locks/alpine-runtime.txt

docker run --rm -v "$PWD:/work" -w /work "$UV" \
  uv pip compile --generate-hashes --universal --python-version 3.15 \
  --no-emit-package rom-hub locks/alpine-discord.in -o locks/alpine-discord.txt
