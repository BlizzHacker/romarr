"""Turn a GitHub release body into the short notes each store wants."""
from __future__ import annotations

import re
from xml.sax.saxutils import escape

PLAY_LIMIT = 500  # Google Play's changelog cap, in characters.
_HEADING = re.compile(r"^#{1,6}\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")


def _plain(text: str) -> str:
    """Strip the markdown that does not survive in a plain-text store field."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__|`)", "", text)
    return re.sub(r"\s+", " ", text).strip()


def bullets(body: str, limit: int = 8) -> list[str]:
    """The headline bullets of a release.

    Takes the bullets under the first "New in ..." heading, or the first bullet
    list if there is no such heading, and stops at the next heading so the
    "Try the ecosystem" link lists are never mistaken for changes.
    """
    lines = (body or "").splitlines()
    start = next((i + 1 for i, line in enumerate(lines)
                  if (m := _HEADING.match(line)) and m.group(1).lower().startswith("new in")), 0)
    found: list[str] = []
    for line in lines[start:]:
        if _HEADING.match(line) and found:
            break
        if (item := _BULLET.match(line)) and (text := _plain(item.group(1))):
            found.append(text)
        if len(found) == limit:
            break
    return found


def play_changelog(items: list[str], version: str, limit: int = PLAY_LIMIT) -> str:
    """Release notes for Google Play: whole bullets only, within the length cap."""
    if not items:
        return f"ROMarr {version}."
    out: list[str] = []
    for item in items:
        if len("\n".join([*out, f"- {item}"])) > limit:
            break
        out.append(f"- {item}")
    if not out:  # one bullet longer than the cap: cut it rather than send nothing
        out = [("- " + items[0])[: limit - 1].rstrip() + "…"]
    return "\n".join(out)


def metainfo_release(version: str, date: str, items: list[str]) -> str:
    """The AppStream <release> element for the Flatpak metainfo file."""
    bullets_xml = "".join(f"          <li>{escape(item)}</li>\n" for item in items) or \
        "          <li>See the release notes for details.</li>\n"
    return (
        f'    <release version="{version}" date="{date}">\n'
        f'      <url type="details">https://github.com/BlizzHacker/romarr/releases/tag/v{version}</url>\n'
        "      <description>\n"
        "        <ul>\n"
        f"{bullets_xml}"
        "        </ul>\n"
        "      </description>\n"
        "    </release>\n"
    )


def winget_notes(items: list[str]) -> str:
    """The body of winget's ReleaseNotes block scalar (indented two spaces)."""
    return "".join(f"  - {item}\n" for item in items) or "  - See the release notes for details.\n"
