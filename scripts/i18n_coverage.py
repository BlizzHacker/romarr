#!/usr/bin/env python3
"""Report static UI translation candidates and validate ROMarr's JSON catalogs."""
import argparse
import ast
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDERER = re.compile(r"^RENDER\.([a-z][a-z0-9_]*)\s*=", re.M)
LITERAL = r"""(?:"([^"\n\\]*)"|'([^'\n\\]*)')"""
CALL = re.compile(r"\b(?:t\(\s*|(?:fld|chk|sel)\(\s*['\"][a-z0-9_]+['\"]\s*,\s*)" + LITERAL)
TAG = re.compile(r"<([a-z][a-z0-9]*)\b([^<>]{0,750})>([^<]*)", re.I)
ATTR = re.compile(r"""(?<![-\w])(?:placeholder|title|aria-label|data-i18n-placeholder)\s*=\s*""" + LITERAL)
CLASSES = re.compile(r"""(?<![-\w])class\s*=\s*["']([^"']*)["']""")
TEXT_TAGS = {"button", "label", "th", "h1", "h2", "h3", "h4", "h5", "summary",
             "option", "optgroup", "legend"}
TEXT_CLASSES = {"help", "hint", "empty", "toast", "pill", "btn", "tab"}
CODE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?")


def _object(pairs):
    """Read a JSON object without silently accepting duplicate keys."""
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError(f"duplicate JSON key: {key!r}")
        row[key] = value
    return row


def read_catalog(path: Path) -> dict:
    """Open and validate one flat JSON locale including its required name."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)
    except ValueError as error:
        raise ValueError(f"{path.name}: {error}") from error
    if not isinstance(entries, dict):
        raise ValueError(f"{path.name}: expected an object")
    if not isinstance(entries.get("_language"), str) or not entries["_language"].strip():
        raise ValueError(f"{path.name}: missing nonempty _language")
    if any(not k.startswith("_") and (not k.strip() or not isinstance(v, str) or not v.strip())
           for k, v in entries.items()):
        raise ValueError(f"{path.name}: translation keys and values must be nonempty strings")
    return {k: v for k, v in entries.items() if not k.startswith("_")}


# German treats these exact labels as invariant; keep them visible in the
# report instead of rewarding fake translations or hiding unexplained gaps.
GERMAN_SETTINGS_INVARIANTS = {
    "CRC": "checksum acronym",
    "Epic": "store brand",
    "Esc": "keyboard key label",
    "ID": "identifier abbreviation unchanged in German",
    "MD5": "algorithm name",
    "Nintendo - SNES = snes": "literal mapping example",
    "Prowlarr": "product name",
    "ROM": "technical acronym",
    "RomM": "product name",
    "SHA-1": "algorithm name",
    "Status": "identical German spelling",
    "Steam": "store brand",
    "System": "identical German spelling",
    "URL": "technical acronym",
    "qBittorrent": "product name",
    '{ "romarr_theme": 1, … }': "literal JSON example",
    "{BRAND_ICON_SVG}ROM": "rendered brand expression, not prose",
    "{action}": "dynamic template token, not prose",
}


def _candidate(value: str) -> str:
    """Return exact eligible English text, not interpolations, examples or symbols."""
    value = html.unescape(value.strip()).replace(r"\'", "'")
    if (not re.search(r"[A-Za-z]", value) or len(value) > 300
            or any(code in value for code in ("$" + "{", "\n", "<", ">", "/api/", "://", "example."))
            or value.startswith(("/", "#", "+", ".", "'"))
            or re.fullmatch(r"[\w.-]*\.[\w.-]+", value)):
        return ""
    return value


def candidates(fragment: str) -> set[str]:
    """Approximate direct DOM text and static t()/field labels in a renderer."""
    values = [a or b for a, b in CALL.findall(fragment)]
    for tag, attrs, value in TAG.findall(fragment):
        if "data-no-i18n" in attrs:
            continue
        classes = CLASSES.search(attrs)
        if (tag.lower() in TEXT_TAGS
                or (classes and set(classes[1].split()) & TEXT_CLASSES)
                or re.search(r"(?:^|\s)data-i18n(?:\s|=|$)", attrs)):
            values.append(value)
        values.extend(a or b for a, b in ATTR.findall(attrs))
    return {key for value in values if (key := _candidate(value))}


def renderer_pages(source: str) -> tuple[dict[str, set[str]], set[str]]:
    """Find renderer candidates and Settings pages using the actual NAV definition."""
    nav = next(node.value for node in ast.parse(source).body if isinstance(node, ast.Assign)
               and any(isinstance(name, ast.Name) and name.id == "NAV" for name in node.targets))
    sections = ast.literal_eval(nav)
    settings = {slug for group, pages in sections if group == "Settings" for slug, _, _ in pages}
    slugs = {slug: label for _, pages in sections for slug, label, _ in pages}
    starts = list(RENDERER.finditer(source))
    pages = {slug: {label} for slug, label in slugs.items()}
    for i, render in enumerate(starts):
        slug = render[1]
        if slug in pages:
            stop = starts[i + 1].start() if i + 1 < len(starts) else len(source)
            pages[slug].update(candidates(source[render.end():stop]))
    return pages, settings


def build_report(ui_path: Path, locale_dir: Path) -> tuple[dict, dict]:
    """Return deterministic page-level and per-locale counts plus fallbacks."""
    ui = ui_path.read_text(encoding="utf-8").replace(r"\u2014", "\u2014")
    pages, settings = renderer_pages(ui)
    source = read_catalog(locale_dir / "en.json")
    # Capability descriptions may be rendered from the API, not literal
    # markup. Validate their exact keys against the two shipped registries.
    sources = [ui]
    for name in ("capabilities.py", "capabilities_builtin.json", "targets/ui_page.py"):
        path = ui_path.parent / name
        if path.is_file():
            sources.append(path.read_text(encoding="utf-8"))
    validation_source = "\n".join(sources)
    decoded = html.unescape(validation_source).replace(r"\'", "'")
    for key, val in source.items():
        if key != val or (key not in validation_source and key not in decoded):
            raise ValueError(f"en.json: key is not an exact UI string: {key!r}")
    locales = {}
    for path in sorted(locale_dir.glob("*.json")):
        if not CODE.fullmatch(path.stem):
            raise ValueError(f"invalid locale filename: {path.name}")
        if path.stem == "en":
            continue
        translations = read_catalog(path)
        unknown = translations.keys() - source.keys()
        if unknown:
            raise ValueError(f"{path.name}: keys missing in en.json: {', '.join(sorted(unknown))}")
        locales[path.stem] = translations
    all_settings = set().union(*(pages[slug] for slug in settings))
    reports = {}
    for code, translations in locales.items():
        translated = {k for k, v in translations.items() if k != v}
        targets = {**pages, "settings": all_settings}
        reports[code] = {}
        for slug, keys in sorted(targets.items()):
            invariants = (keys & GERMAN_SETTINGS_INVARIANTS.keys()
                          if code == "de" and (slug in settings or slug == "settings") else set())
            eligible = keys - invariants
            report = {"translated": len(eligible & translated), "candidates": len(eligible),
                      "missing": sorted(eligible - translated)}
            if invariants:
                report["invariant"] = {key: GERMAN_SETTINGS_INVARIANTS[key] for key in sorted(invariants)}
                report["static_candidates"] = len(keys)
            reports[code][slug] = report
    return reports, {code: len(values) for code, values in locales.items()}


def main() -> int:
    """Print a machine-readable report or a concise text summary for CI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--locale", help="Choose one translation language")
    parser.add_argument("--page", default="settings", help="Renderer slug or settings (default)")
    parser.add_argument("--missing", action="store_true", help="List remaining static candidates")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--min-translated", type=int, help="Fail below this count for the selected locale/page")
    args = parser.parse_args()
    try:
        reports, registered = build_report(ROOT / "romarr/ui.py", ROOT / "romarr/locales")
        if args.locale and args.locale not in reports:
            raise ValueError(f"unknown locale: {args.locale}")
        if args.min_translated is not None and (not args.locale or args.min_translated < 0):
            raise ValueError("--min-translated requires --locale and a nonnegative count")
        subset = {k: v for k, v in reports.items() if not args.locale or k == args.locale}
        if not subset or any(args.page not in rows for rows in subset.values()):
            raise ValueError(f"unknown page: {args.page}")
        selected = {
            code: {**{k: v for k, v in rows[args.page].items() if k != "missing" or args.missing},
                   "registered": registered[code]}
            for code, rows in subset.items()
        }
        if args.json:
            print(json.dumps(selected, indent=2, ensure_ascii=False))
        else:
            print(f"Approximate static coverage: {args.page}")
            for code, row in selected.items():
                print(f"{code}: {row['translated']}/{row['candidates']} translated")
                if row.get("invariant"):
                    print(f"  {len(row['invariant'])} invariant of {row['static_candidates']} static candidates")
                    if args.missing:
                        for label, reason in row["invariant"].items():
                            print(f"  = {label} ({reason})")
                for key in row.get("missing", []):
                    print(f"  - {key}")
        if args.min_translated is not None and selected[args.locale]["translated"] < args.min_translated:
            raise ValueError(f"{args.locale}: fewer than {args.min_translated} translated {args.page} candidates")
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
