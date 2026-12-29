"""Regression tests for Issue #863: updating tag-installed ROM Hub plugins and UI toast honesty."""
from types import SimpleNamespace

from romarr import hub, ui


def _fake_entry(slug: str, install: str, version: str, ref: str = ""):
    return SimpleNamespace(slug=slug, install=install, version=version, ref=ref)


def test_catalogue_update_ref_advances_tag_to_newer_catalogue_release():
    entry = _fake_entry("archive-org", "https://git.romarr.app/romarr/rom-hub-archive-org", "0.5.0", "v0.5.0")
    info = {"source": "https://git.romarr.app/romarr/rom-hub-archive-org", "ref": "v0.4.1", "commit": "a" * 40}
    assert hub._catalogue_update_ref("archive-org", info, {"archive-org": entry}) == "v0.5.0"

    # Empty catalogue ref means follow default branch instead of reinstalling old tag.
    entry_default = _fake_entry("archive-org", "https://git.romarr.app/romarr/rom-hub-archive-org", "0.5.0", "")
    assert hub._catalogue_update_ref("archive-org", info, {"archive-org": entry_default}) == ""


def test_catalogue_update_ref_respects_pins_and_custom_sources():
    entry = _fake_entry("archive-org", "https://git.romarr.app/romarr/rom-hub-archive-org", "0.5.0", "v0.5.0")
    # Security-migrated pin with original_ref must stay pinned.
    pinned = {
        "source": "https://git.romarr.app/romarr/rom-hub-archive-org",
        "ref": "v0.4.1",
        "original_ref": "main",
        "commit": "a" * 40,
    }
    assert hub._catalogue_update_ref("archive-org", pinned, {"archive-org": entry}) is None

    # Non-catalogue fork/custom URL stays on its tag.
    custom = {"source": "https://example.org/me/custom-archive", "ref": "v0.4.1", "commit": "a" * 40}
    assert hub._catalogue_update_ref("archive-org", custom, {"archive-org": entry}) is None

    # Prerelease tag advances to matching stable release.
    pre = {"source": "https://git.romarr.app/romarr/rom-hub-archive-org", "ref": "v0.5.0-beta.1", "commit": "a" * 40}
    assert hub._catalogue_update_ref("archive-org", pre, {"archive-org": entry}) == "v0.5.0"

    # Maintenance branch named like a version prefix must NOT be mistaken for a tag.
    maint = {"source": "https://git.romarr.app/romarr/rom-hub-archive-org", "ref": "v0.4.1-maint", "commit": "a" * 40}
    assert hub._catalogue_update_ref("archive-org", maint, {"archive-org": entry}) is None

    # Repo path case differences on case-sensitive Git servers must not match.
    diff_case = {"source": "https://git.romarr.app/ROMARR/rom-hub-archive-org", "ref": "v0.4.1", "commit": "a" * 40}
    assert hub._catalogue_update_ref("archive-org", diff_case, {"archive-org": entry}) is None

    # Already at catalogue version -> no ref override.
    current = {"source": "archive-org", "ref": "v0.5.0", "commit": "a" * 40}
    assert hub._catalogue_update_ref("archive-org", current, {"archive-org": entry}) is None


def test_update_plugins_moves_tag_installed_catalogue_plugin(monkeypatch):
    old_commit = "1" * 40
    new_commit = "2" * 40
    state = {"commit": old_commit, "ref": "v0.4.1"}
    cli_calls = []

    def fake_sources():
        return {
            "archive-org": {
                "source": "https://git.romarr.app/romarr/rom-hub-archive-org",
                "ref": state["ref"],
                "commit": state["commit"],
            }
        }

    def fake_import():
        merged = SimpleNamespace(
            entries=[SimpleNamespace(entry=_fake_entry(
                "archive-org",
                "https://git.romarr.app/romarr/rom-hub-archive-org",
                "0.5.0",
                "v0.5.0",
            ))]
        )
        return SimpleNamespace(load_all=lambda _home: merged), None

    def fake_run_cli(*args, **kwargs):
        cli_calls.append(args)
        assert "--ref" in args and args[args.index("--ref") + 1] == "v0.5.0"
        state["commit"] = new_commit
        state["ref"] = "v0.5.0"
        return {"ok": True, "out": "installed", "err": ""}

    monkeypatch.setattr(hub, "plugin_sources", fake_sources)
    monkeypatch.setattr(hub, "_import", fake_import)
    monkeypatch.setattr(hub, "_run_cli", fake_run_cli)

    res = hub._update_plugins(only_slug="archive-org")
    assert res["ok"] is True
    assert res["updated"] == ["archive-org"]
    assert res["unchanged"] == []
    assert len(cli_calls) == 1


def test_hub_ui_update_one_toast_checks_updated_list():
    from pathlib import Path
    src = Path(ui.__file__).read_text(encoding="utf-8")
    assert "const didUpdate=Array.isArray(result.updated)&&result.updated.includes(slug);" in src
    assert "toast(didUpdate?('Updated '+slug+'.'):(result.message||(slug+' is already up to date.')));" in src
