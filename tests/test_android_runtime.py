from pathlib import Path
"""Packaged Android must not offer desktop process installers or self-updates."""
import pytest
from romarr import browser, hub, mdm, selfupdate


def test_android_bundle_cannot_self_modify_even_beside_git(tmp_path, monkeypatch):
    """App distributor owns bundled code, regardless of nearby Git metadata."""
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(selfupdate, "_container_marker", lambda: True)
    result = selfupdate.detect(tmp_path)
    assert not result.can_apply and result.kind == "none"
    assert "APK" in result.detail


def test_android_runs_the_hub_without_starting_a_process(monkeypatch, tmp_path):
    """Android's embedded Python has no interpreter to start: the Hub CLI runs
    on this one, and plugins run on ROM Hub's in-process host."""
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    monkeypatch.setattr(hub, "HOME", tmp_path)
    def forbidden(*args, **kwargs):
        """Fail if the process boundary is crossed."""
        raise AssertionError("must not spawn")
    import subprocess
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    result = hub._run_cli("plugin", "install", "no-such-plugin-anywhere")
    assert not result["ok"]
    assert "must not spawn" not in result["err"]


def test_android_cannot_verify_an_update_without_git(monkeypatch):
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    result = hub._run_cli("plugin", "install", "x", verified_install=("x", "a" * 40, "b" * 40))
    assert not result["ok"] and "needs git" in result["err"]


def test_the_in_process_cli_puts_the_environment_back(monkeypatch):
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    monkeypatch.delenv("ROM_HUB_HOME", raising=False)
    hub._run_cli("--help")
    import os
    assert "ROM_HUB_HOME" not in os.environ


def test_android_mdm_does_not_offer_desktop_binary(monkeypatch):
    """Embedded Android can report Linux without being a Linux desktop."""
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    monkeypatch.setattr(mdm.sys, "platform", "linux")
    result = mdm.asset_spec()
    assert not result["installable"] and not result["asset"]


def test_android_browser_reports_actual_missing_capability(monkeypatch):
    """Driver installation instructions for desktops do not apply to Android."""
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    with pytest.raises(browser.Unavailable, match="Android"):
        browser._playwright()



def test_android_app_shows_the_web_ui_dialogs_and_file_pickers():
    """Without a WebChromeClient, WebView drops confirm()/alert()/prompt() and
    confirm() returns false, so every "are you sure?" button did nothing in the
    APK while the same page worked in a browser. File inputs never opened."""
    root = Path(__file__).resolve().parents[1] / "desktop/android/app/src/main/java/org/romarr/android"
    activity = (root / "MainActivity.java").read_text(encoding="utf-8")
    dialogs = (root / "WebDialogs.java").read_text(encoding="utf-8")
    assert "web.setWebChromeClient(dialogs = new WebDialogs(" in activity
    assert "dialogs.onActivityResult(request,result,data)" in activity
    assert "dialogs.cancelPending()" in activity
    for hook in ("onJsAlert", "onJsConfirm", "onJsPrompt", "onJsBeforeUnload", "onShowFileChooser"):
        assert f"public boolean {hook}(" in dialogs
    # Every dialog resolves exactly once, and a dismissal never leaves the page waiting.
    assert "answered.compareAndSet(false, true)" in dialogs
    assert "setOnDismissListener" in dialogs
    assert "FileChooserParams.parseResult(result, data)" in dialogs


def test_android_beta_links_use_the_self_serve_closed_test():
    """Every in-app beta link must reach the Google Group plus closed-test opt-in.

    The internal-testing track only admits email addresses added by hand in
    Play Console, so linking to it makes every new tester wait for an invite.
    """
    root = Path(__file__).resolve().parents[1]
    ui = (root / "romarr" / "ui.py").read_text(encoding="utf-8")
    site = (root / "website" / "index.html").read_text(encoding="utf-8")
    opt_in = "https://play.google.com/apps/testing/org.romarr.android"
    assert "apps/internaltest" not in ui
    assert "apps/internaltest" not in site
    assert ui.count(opt_in) >= 2
    assert opt_in in site
