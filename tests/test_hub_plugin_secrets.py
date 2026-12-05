"""Saved plugin secrets reach plugins that ROMarr starts in-process."""
from types import SimpleNamespace

from romarr import hub


def test_secrets_are_resolved_with_the_hub_clis_own_helper(monkeypatch):
    import rom_hub.cli as cli
    seen = {}

    def fake_prepare(plugin, root):
        seen["args"] = (plugin.slug, root)
        return {"api_key": "k"}

    monkeypatch.setattr(cli, "prepare_secrets", fake_prepare)
    plugin = SimpleNamespace(slug="demozoo")
    assert hub._plugin_secrets(plugin) == {"api_key": "k"}
    assert seen["args"] == ("demozoo", hub.HOME)


def test_an_unreadable_store_means_no_secrets_not_a_failure(monkeypatch):
    import rom_hub.cli as cli

    def broken(plugin, root):
        raise RuntimeError("keyring locked")

    monkeypatch.setattr(cli, "prepare_secrets", broken)
    assert hub._plugin_secrets(SimpleNamespace(slug="curseforge")) == {}


def test_every_in_process_plugin_start_passes_secrets():
    """Search, direct plugin starts and sync pass saved secrets to the broker."""
    import inspect
    source = inspect.getsource(hub)
    direct_secret_calls = source.count("secrets=_plugin_secrets(plugin)")
    assert "secrets_for=_plugin_secrets" in source
    assert "secrets=_plugin_secrets(plugin)" in inspect.getsource(hub.sync_plugin)
    assert source.count("PluginProcess(") + 1 == direct_secret_calls


def test_lite_folder_skips_implicit_romm_bridge(monkeypatch):
    from romarr import hub

    monkeypatch.setenv("ROMARR_INSTALL_PROFILE", "Lite")
    monkeypatch.setenv("LIBRARY_KIND", "")
    monkeypatch.setenv("LIBRARY_URL", "http://romm:8080")
    assert hub._backend_env() == {}

    monkeypatch.setenv("LIBRARY_KIND", "romm")
    assert hub._backend_env()["ROMM_URL"] == "http://romm:8080"
    assert hub._backend_env()["ROM_HUB_BACKEND"] == "romm"
