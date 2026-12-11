"""Answer a "Submit a theme" issue with whether its theme is ready to ship.

    python scripts/check_theme_issue.py "$GITHUB_EVENT_PATH" > comment.md

Reads the issue from a GitHub ``issues`` event, finds the theme pasted into
the form's "Theme file" box, runs the same checks ROMarr and the theme CI run,
and prints a Markdown comment: either the theme's colours with the file a
maintainer adds as ``romarr/themes/<id>.json``, or every problem with how to
fix it -- including the readable version when contrast is all that is wrong.

The issue is untrusted text from anyone, so nothing from it is executed or
interpolated into a command; it is parsed as JSON with the size cap the app
uses, and every user-written string that reaches the comment sits inside a
code block with backticks removed, so it cannot become a link, a mention or a
broken fence. Exits 0 either way; the comment is the answer.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from romarr import ui_themes  # noqa: E402

MARKER = "<!-- romarr-theme-check -->"
GUIDE = "https://github.com/BlizzHacker/romarr/blob/main/docs/THEMES.md"


def theme_text(body: str) -> str:
    """The text pasted into the form's Theme file box, without its fence."""
    lines = (body or "").splitlines()
    heads = [i for i, line in enumerate(lines)
             if line.startswith("###") and line[3:].strip() == "Theme file"]
    if heads:
        rest = lines[heads[0] + 1:]
        ends = [i for i, line in enumerate(rest) if line.startswith("###")]
        lines = rest[:ends[0]] if ends else rest
    fences = [i for i, line in enumerate(lines) if line.lstrip().startswith("```")]
    if len(fences) >= 2:
        lines = lines[fences[0] + 1:fences[1]]
    text = "\n".join(lines)
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if 0 <= start < end else text.strip()


def _plain(text: str, limit: int = 300) -> str:
    return str(text).replace("`", "'").replace("\r", " ")[:limit]


def _swatches(theme: dict) -> list[str]:
    rows = ["| Colour | Used for | Value |", "| --- | --- | --- |"]
    for token in ui_themes.TOKENS:
        rows.append(f"| {token} | {ui_themes.TOKEN_LABELS[token]} | "
                    f"`{theme['colors'][token]}` |")
    return rows


def comment(body: str) -> str:
    """The Markdown reply for one issue body."""
    out = [MARKER]
    text = theme_text(body)
    fixed = None
    try:
        theme = ui_themes.parse(text)
        problems = []
        if theme["id"] in ui_themes.builtin_ids():
            problems.append(f"the id {theme['id']} is already a built-in theme; "
                            "give yours another id")
    except ui_themes.ThemeError as exc:
        theme, problems = None, exc.problems
        if all(" to stay readable" in p for p in problems):
            try:
                fixed, _ = ui_themes.autofix(json.loads(text))
            except (ValueError, ui_themes.ThemeError):
                fixed = None
    if theme and not problems:
        looks = ", ".join(f"{field} {theme[field]}" for field in ui_themes.CHOICES
                          if field in theme) or "colours only"
        out += [
            "### This theme passes every check",
            "",
            f"Base **{theme['base']}**, corners **{theme['radius']}**, {looks}. "
            "Text is readable on every background it sits on.",
            "",
            *_swatches(theme),
            "",
            f"A maintainer can ship it by saving this as `romarr/themes/{theme['id']}.json`:",
            "",
            "```json",
            ui_themes.dumps(theme).rstrip(),
            "```",
        ]
        return "\n".join(out) + "\n"
    out += [
        "### This theme needs a change before it can ship",
        "",
        "```text",
        *(f"- {_plain(p)}" for p in problems[:30]),
        "```",
        "",
    ]
    if fixed is not None:
        out += [
            "Only readability is off, so here is the same theme with each faint colour moved "
            "to the nearest shade that reads well. **Edit this issue** and replace the theme "
            "with it, or import it in ROMarr to see it first:",
            "",
            "```json",
            ui_themes.dumps(fixed).rstrip(),
            "```",
            "",
        ]
    out += [
        "**How to fix it:** in ROMarr open **Settings → Themes → Import a theme**, paste the "
        "theme, and press **Fix readability and add** if it is offered. Then press **Share → "
        "Submit to the gallery**, or edit this issue and paste the fixed theme. This check "
        f"runs again whenever the issue is edited. The [theme guide]({GUIDE}) explains every field.",
    ]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    event = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    sys.stdout.write(comment((event.get("issue") or {}).get("body") or ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
