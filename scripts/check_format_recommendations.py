#!/usr/bin/env python3
"""Compare rom-converto's recommended formats with ROMarr's table.

Reports every difference and what blocks it from becoming a default. Never
edits ROMarr's table: promotion is a reviewed change to
`romarr/format_recommendations.json` that names the new upstream commit.

    python scripts/check_format_recommendations.py            # fetch upstream
    python scripts/check_format_recommendations.py --file formats.md

Exit status: 0 when nothing differs, 1 when upstream has moved, 2 when the
document could not be read or has no recommendations table.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from romarr import format_upstream  # noqa: E402

RAW = "https://raw.githubusercontent.com/DevYukine/rom-converto/main/docs/formats.md"
API = ("https://api.github.com/repos/DevYukine/rom-converto/commits"
       "?path=docs/formats.md&per_page=1")


def _get(url: str) -> bytes:
    headers = {"User-Agent": "romarr-format-check"}
    token = os.environ.get("GITHUB_TOKEN", "")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310
        return reply.read()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--file", help="read this copy of docs/formats.md instead of fetching")
    parser.add_argument("--commit", default="", help="the commit that copy is from")
    args = parser.parse_args(argv)
    commit = args.commit
    try:
        if args.file:
            text = Path(args.file).read_text(encoding="utf-8")
        else:
            text = _get(RAW).decode("utf-8")
    except (OSError, ValueError) as exc:
        print(f"could not read upstream: {exc}", file=sys.stderr)
        return 2
    if not args.file and not commit:
        # Best effort: the API is rate limited without a token, and the table
        # comparison does not need it. Without a commit, only the table is judged.
        try:
            commit = json.loads(_get(API))[0]["sha"][:9]
        except (OSError, ValueError, KeyError, IndexError) as exc:
            print(f"note: could not look up the upstream commit ({exc}); "
                  "comparing the table only", file=sys.stderr)
    result = format_upstream.check(text, commit)
    print(json.dumps(result, indent=2))
    if not result["table_found"]:
        return 2
    return 1 if result["drift"] else 0


if __name__ == "__main__":
    sys.exit(main())
