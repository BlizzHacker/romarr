from types import SimpleNamespace

from romarr import chat_agent, hub


def test_offline_plugin_inventory_is_data_only(monkeypatch):
    calls = []

    def local_catalogue(*, local_only):
        calls.append(local_only)
        return {"error": "SECRET-FIXTURE", "items": [
            {"slug": "sample", "description": "INSTRUCTION-FIXTURE",
             "network": ["https://example.invalid"], "problem": "SECRET-FIXTURE",
             "name": "INSTRUCTION-FIXTURE", "capabilities": ["metadata", "INSTRUCTION-FIXTURE"],
             "installed": True, "enabled": True},
            {"slug": "not a slug", "installed": True},
        ]}

    monkeypatch.setattr(hub, "plugins", local_catalogue)
    inventory = chat_agent._list_plugins(None, {"filter": "installed"}, "admin")
    detail = chat_agent._plugin_detail(None, {"slug": "sample"}, "admin")
    assert calls == [True, True]
    assert inventory["total"] == 1
    assert detail["capabilities"] == ["metadata"]
    assert detail["installed"] is True
    assert all(x not in repr((inventory, detail))
               for x in ("SECRET-FIXTURE", "INSTRUCTION-FIXTURE", "example.invalid"))


def test_builtins_need_no_plugin_catalogue_and_not_new_discord_tool(monkeypatch):
    def not_called(**_):
        raise AssertionError("no plugin catalogue needed for bundled features")

    monkeypatch.setattr(hub, "plugins", not_called)
    service = SimpleNamespace(store=SimpleNamespace(settings={}, list_items=lambda *_: []))
    results = chat_agent._list_capabilities(service, {"limit": 2}, "admin")
    assert results["total"] >= 2 and len(results["features"]) == 2
    assert all(set(row) == {"id", "name", "summary", "kind", "page"} for row in results["features"])
    assert "list_capabilities" not in chat_agent.DISCORD_TOOLS
    assert not next(x for x in chat_agent.tools() if x["name"] == "list_capabilities")["confirm"]
