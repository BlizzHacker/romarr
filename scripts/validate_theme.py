"""Check ROMarr theme files before you submit them.

    python scripts/validate_theme.py romarr/themes/my-theme.json
    python scripts/validate_theme.py --fix romarr/themes/my-theme.json
    python scripts/validate_theme.py --preview previews/ romarr/themes/*.json

Runs the same checks ROMarr runs when a theme is imported, plus the ones a
theme shipped in ``romarr/themes`` must also pass: the file is named after the
theme's id, and it is written in the canonical form the app writes. Every
problem is listed with what to change; a colour too faint to read comes with
the nearest one that passes.

``--write`` rewrites a valid file into canonical form. ``--fix`` does that and
also moves any unreadable text colour to its nearest readable shade.
``--preview DIR`` draws an SVG picture of ROMarr in each passing theme into
DIR, to look at before you submit. Exits non-zero when any file fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from romarr import ui_themes  # noqa: E402


def check(path: Path, write: bool, fix: bool = False,
          preview: Path | None = None) -> list[str]:
    """Every problem with one theme file; an empty list means it passes."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return [f"cannot read it: {exc}"]
    try:
        theme = ui_themes.parse(raw)
    except ui_themes.ThemeError as exc:
        if not fix:
            return exc.problems
        try:
            theme, changed = ui_themes.autofix(json.loads(raw))
        except (ValueError, ui_themes.ThemeError) as again:
            return getattr(again, "problems", exc.problems)
        print(f"  fixed {path}: " + ", ".join(changed))
    problems = []
    if path.stem != theme["id"]:
        problems.append(f"the file name must match the id: name it {theme['id']}.json")
    canonical = ui_themes.dumps(theme)
    # Line endings are not a theme's content: a file saved on Windows, or
    # checked out there with core.autocrlf, is the same theme. Git stores LF
    # (see .gitattributes), so --write still produces the LF form.
    if raw.decode("utf-8").replace("\r\n", "\n") != canonical:
        if write or fix:
            path.write_text(canonical, encoding="utf-8", newline="\n")
        else:
            problems.append("not in canonical form; run this script with --write")
    if preview is not None and not problems:
        preview.mkdir(parents=True, exist_ok=True)
        (preview / f"{theme['id']}.svg").write_text(
            ui_themes.preview_svg(theme), encoding="utf-8", newline="\n")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--write", action="store_true",
                        help="rewrite valid files into canonical form")
    parser.add_argument("--fix", action="store_true",
                        help="also move unreadable text colours to the nearest readable shade")
    parser.add_argument("--preview", type=Path, metavar="DIR",
                        help="write an SVG preview of each passing theme into DIR")
    args = parser.parse_args(argv)
    failed = 0
    for path in args.files:
        problems = check(path, args.write, args.fix, args.preview)
        if problems:
            failed += 1
            print(f"FAIL {path}")
            for problem in problems:
                print(f"  - {problem}")
        else:
            print(f"ok   {path}")
    if failed:
        print(f"\n{failed} of {len(args.files)} failed. The theme guide explains every "
              "field: docs/THEMES.md")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
