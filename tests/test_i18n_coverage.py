"""Static page coverage, catalog validity, and the German Settings guard."""

import json
import subprocess
import sys

import pytest

from scripts import i18n_coverage as coverage


def test_static_renderer_recognizes_supported_labels_and_ignores_dynamic_text():
    fragment = (
        '<button>Save &amp; Close</button><div>Unmarked</div>'
        '<div class="help">Connect here</div><td>Game title</td>'
        '<button data-no-i18n>Literal data</button><input aria-label="Server address">'
        '<button>Game $' + '{gameName}</button>'
        """+fld('host','Host name',STATE.host) +esc(t('Test connection'))"""
    )
    assert coverage.candidates(fragment) == {
        "Save & Close", "Connect here", "Server address", "Host name", "Test connection",
    }


def test_repo_report_uses_real_settings_nav_and_non_identity_translations():
    reports, registered = coverage.build_report(
        coverage.ROOT / "romarr/ui.py", coverage.ROOT / "romarr/locales",
    )
    de = reports["de"]
    assert registered["de"] >= 500
    assert de["general"]["translated"] == de["general"]["candidates"]
    assert de["general"]["missing"] == []
    assert de["settings"]["translated"] == de["settings"]["candidates"]
    assert de["settings"]["missing"] == []
    assert de["settings"]["static_candidates"] == de["settings"]["candidates"] + len(de["settings"]["invariant"])
    assert 0 < len(de["settings"]["invariant"]) <= 18
    assert "invariant" not in reports["fr"]["settings"]
    assert de["settings"]["candidates"] >= de["general"]["candidates"]
    assert de["general"]["invariant"]["Prowlarr"] == "product name"
    assert "Your public URL (for Friends)" not in de["general"]["missing"]
    german = coverage.read_catalog(coverage.ROOT / "romarr/locales/de.json")
    assert german["Look up by a verified dump's hashes (ScreenScraper)"].startswith("Anhand der Prüfsummen")


def test_catalog_rejects_duplicate_and_empty_keys(tmp_path):
    locale = tmp_path / "de.json"
    locale.write_text('{"_language":"Deutsch","Save":"Speichern","Save":"x"}')
    with pytest.raises(ValueError, match="duplicate"):
        coverage.read_catalog(locale)
    locale.write_text('{"_language":"Deutsch","Save":""}')
    with pytest.raises(ValueError, match="nonempty strings"):
        coverage.read_catalog(locale)


def test_report_rejects_unregistered_translations(tmp_path):
    ui = tmp_path / "ui.py"
    ui.write_text("""NAV = [('Settings', [('general', 'General', None)])]
JS = '''\nRENDER.general=()=>'<button>Save</button>';
'''
""")
    (tmp_path / "en.json").write_text('{"_language":"English","Save":"Save"}')
    (tmp_path / "de.json").write_text('{"_language":"Deutsch","Unknown":"Unbekannt"}')
    with pytest.raises(ValueError, match="missing in en.json: Unknown"):
        coverage.build_report(ui, tmp_path)


def test_report_cli_supports_json_and_enforces_minimum():
    cmd = [sys.executable, str(coverage.ROOT / "scripts/i18n_coverage.py"),
           "--locale", "de", "--page", "general", "--json"]
    good = subprocess.run(cmd, text=True, capture_output=True, check=True, timeout=10)
    assert json.loads(good.stdout)["de"]["translated"] >= 50
    bad = subprocess.run(cmd + ["--min-translated", "10000"], text=True,
                         capture_output=True, timeout=10)
    assert bad.returncode == 1 and "fewer than" in bad.stderr
