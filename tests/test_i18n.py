"""Web UI translations: the catalog, language choice, setting and route."""

import json
import shutil
import subprocess

import pytest

from romarr import i18n
from romarr.ui import JS, NAV


def test_german_is_offered_and_english_is_first():
    langs = i18n.languages()
    assert list(langs)[0] == "en"
    assert langs["de"] == "Deutsch"
    for code in ("es", "fr", "pt", "ja", "zh", "it", "nl", "pl", "ru", "uk",
                 "ko", "tr", "sv", "cs", "id", "vi", "da", "fi", "nb", "hu",
                 "ro", "el", "hi"):
        assert code in langs, code


def test_each_locale_uses_registered_source_keys():
    """Languages can add translations independently without fake English values."""
    english = json.loads((i18n.LOCALE_DIR / "en.json").read_text(encoding="utf-8"))
    for code in i18n.languages():
        if code == "en":
            continue
        assert i18n.strings(code).keys() <= english.keys(), code


def test_every_sidebar_label_has_a_german_string():
    for code in [c for c in i18n.languages() if c != "en"]:
        catalog = i18n.strings(code)
        for group, items in NAV:
            assert group in catalog, (code, group)
            for _, label, _ in items:
                assert label in catalog, (code, label)


def test_every_catalog_key_is_text_the_ui_shows():
    from html import unescape
    from pathlib import Path
    import romarr.capabilities
    import romarr.ui
    # The capability directory's group, kind and status labels come from the
    # API (romarr/capabilities.py) and are translated in the browser with t().
    source = "\n".join(
        Path(module.__file__).read_text(encoding="utf-8")
        for module in (romarr.ui, romarr.capabilities)).replace("\\u2014", "\u2014")
    # Capability names are rendered from the directory data.
    capability_names = {row["name"] for row in romarr.capabilities.builtin_features()}
    for path in i18n.LOCALE_DIR.glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            if key.startswith("_"):
                continue
            assert isinstance(value, str) and value.strip(), (path.name, key)
            # A literal apostrophe in a JS string is escaped in source, but
            # the rendered text and its catalog key omit the backslash.
            assert (key in capability_names or key in source
                    or key in unescape(source).replace(r"\'", "'")), (
                f"{path.name}: {key!r} is not in the UI"
            )


def test_english_has_no_strings_and_unknown_languages_fall_back():
    assert i18n.strings("en") == {}
    assert i18n.strings("xx") == {}
    assert i18n.choose("xx") == "en"


@pytest.mark.parametrize("header,want", [
    ("de-DE,de;q=0.9,en;q=0.8", "de"),
    ("es-MX,es;q=0.9,en;q=0.8", "es"),
    ("en-US,de;q=0.5", "en"),
    ("he;q=1, de;q=0.3", "de"),
    ("sv;q=1, de;q=0.3", "sv"),
    ("no-NO,no;q=0.9,en;q=0.5", "nb"),
    ("ko-KR,ko;q=0.9", "ko"),
    ("fr;q=1, de;q=0.3", "fr"),
    ("de;q=0", "en"),
    ("", "en"),
    ("*", "en"),
])
def test_accept_language(header, want):
    assert i18n.from_accept_language(header) == want


def test_request_beats_setting_beats_browser():
    assert i18n.choose("de", "en", "en") == "de"
    assert i18n.choose("", "de", "en") == "de"
    assert i18n.choose("", "", "de") == "de"
    assert i18n.payload("de")["strings"]["Games"] == "Spiele"


def test_setting_accepts_only_known_languages(tmp_path):
    from romarr.store import Store
    store = Store(str(tmp_path / "romarr.json"))
    assert store.settings.get("ui_language") == ""
    store.update_settings({"ui_language": "DE"})
    assert store.settings["ui_language"] == "de"
    with pytest.raises(ValueError):
        store.update_settings({"ui_language": "klingon"})
    store.update_settings({"ui_language": ""})
    assert store.settings["ui_language"] == ""


def test_translate_helper_falls_back_to_english():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = JS.index("let I18N=")
    end = JS.index("function applyI18n(", start)
    src = (JS[start:end]
           + "I18N={language:'de',languages:{},strings:{Games:'Spiele'}};"
           + "process.stdout.write(JSON.stringify([t('Games'),t('Not translated')]));")
    out = subprocess.run([node, "-"], input=src, encoding="utf-8", capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["Spiele", "Not translated"]
