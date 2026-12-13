"""The add-on connection framework: registry, plugin switches, API and portability."""

from __future__ import annotations

import ast
import json
import pathlib
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from romarr import builtin_plugins, connectors, notify
from romarr.notify import Message, Notifier

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "romarr" / "connectors"


def test_every_module_in_the_folder_is_listed_and_loads():
    on_disk = sorted(p.stem for p in PACKAGE.glob("*.py") if not p.stem.startswith("_"))
    assert sorted(connectors._MODULES) == on_disk
    assert len(connectors.CONNECTORS) >= 40


@pytest.mark.parametrize("kind", sorted(connectors.CONNECTORS))
def test_every_connector_is_declared_completely(kind):
    c = connectors.CONNECTORS[kind]
    assert kind.isalnum() and kind.islower()
    assert kind not in notify.NOTIFIERS, "an add-on must not shadow a core provider"
    assert c.category in connectors.CATEGORIES
    assert c.label and c.summary and c.help and callable(c.send)
    assert c.fields and set(c.required) <= set(c.fields)
    assert set(c.field_labels) == set(c.fields), "every field needs a label"
    assert all(c.field_help.get(f) or f == c.fields[0] for f in c.fields), "every field needs help"
    assert c.upstream_url.startswith("https://")
    assert (ROOT / c.doc).is_file(), f"{c.doc} is missing"
    plugin = builtin_plugins.PLUGINS[c.slug]
    assert plugin.connection_type == kind and plugin.page == "connections"
    assert plugin.default_enabled is False


SECRETISH = ("token", "password", "apikey", "api_key", "secret", "webhook")


@pytest.mark.parametrize("kind", sorted(connectors.CONNECTORS))
def test_credentials_live_in_masked_fields(kind):
    for name in connectors.CONNECTORS[kind].fields:
        if any(word in name.lower() for word in SECRETISH):
            assert name in connectors.SECRET_FIELDS, f"{kind}.{name} would be shown unmasked"


@pytest.mark.parametrize("kind", sorted(connectors.CONNECTORS))
def test_missing_settings_fail_with_a_reason_and_never_raise(kind):
    spec = connectors.SPECS[kind]
    assert spec["send"]({}, Message("import", "x")) is False
    assert notify._last.reason


@pytest.mark.parametrize("kind", sorted(connectors.CONNECTORS))
def test_the_test_button_asks_for_required_fields_first(kind):
    ok, detail = notify.send_test({"type": kind})
    assert not ok
    if connectors.CONNECTORS[kind].required:
        assert detail.startswith("Enter the ")
    else:                    # an either/or such as Simplepush's token or key
        assert "needs" in detail


STDLIB = set(sys.stdlib_module_names)


def test_connectors_import_only_the_standard_library_and_romarr():
    """What runs on Android (Chaquopy) and the Windows/macOS builds unchanged."""
    banned = {"fcntl", "grp", "pwd", "syslog", "termios", "resource", "subprocess", "multiprocessing"}
    for path in PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            for name in names:
                top = name.split(".")[0]
                assert top in STDLIB or top == "romarr", f"{path.name} imports {name}"
                assert top not in banned, f"{path.name} imports {name}, not portable"
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("fork", "system", "popen"):
                pytest.fail(f"{path.name} calls {node.func.attr}")


def test_a_switched_off_plugin_skips_its_saved_connections(monkeypatch):
    sent = []
    spec = dict(connectors.SPECS["matrix"], send=lambda cfg, msg: sent.append(cfg) or True)
    monkeypatch.setitem(connectors.SPECS, "matrix", spec)
    conns = [{"type": "matrix", "name": "m"}]
    off = Notifier(conns, plugin_enabled=lambda slug: False)
    assert off.send(Message("grab", "x")) == [] and not sent
    on = Notifier(conns, plugin_enabled=lambda slug: slug == "connect-matrix")
    assert on.send(Message("grab", "x")) == [{"name": "m", "ok": True}] and sent


def test_core_providers_are_never_gated():
    assert all("plugin" not in spec for spec in notify.NOTIFIERS.values())
    assert set(notify.NOTIFIERS) <= set(notify.all_types())


def test_the_catalogue_groups_connectors_by_category():
    groups = builtin_plugins.connector_catalogue({})
    labels = [g["category"] for g in groups]
    assert labels == [l for l in connectors.CATEGORIES.values() if l in labels]
    assert sum(len(g["plugins"]) for g in groups) == len(connectors.CONNECTORS)
    assert all(p["enabled"] is False and p["doc"] for g in groups for p in g["plugins"])


# --- through the HTTP API ------------------------------------------------------

@pytest.fixture
def server(tmp_path):
    from romarr.app import ROMarr, make_handler
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", service
    httpd.shutdown()
    httpd.server_close()


def call(base, path, body=None):
    req = urllib.request.Request(base + path, method="POST" if body is not None else "GET")
    req.add_header("X-Api-Key", "k")
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_schema_hides_add_ons_until_their_plugin_is_on(server):
    base, _svc = server
    _, schema = call(base, "/api/v1/connection/schema")
    assert "discord" in schema["types"] and "matrix" not in schema["types"]
    assert sum(len(g["plugins"]) for g in schema["addons"]) == len(connectors.CONNECTORS)
    code, plugin = call(base, "/api/v1/plugins/builtin/toggle",
                        {"slug": "connect-plex", "enabled": True})
    assert code == 200 and plugin["enabled"] is True
    _, schema = call(base, "/api/v1/connection/schema")
    plex = schema["types"]["plex"]
    names = [f["name"] for f in plex["fields"]]
    assert names[:2] == ["name", "enable"] and "token" in names
    token = next(f for f in plex["fields"] if f["name"] == "token")
    assert token["type"] == "secret" and token["help"]
    events = next(f for f in plex["fields"] if f["name"] == "events")
    assert events["default"] == ["import", "upgrade"]


def test_the_test_button_refuses_a_switched_off_type(server):
    base, _svc = server
    _, out = call(base, "/api/v1/connection/test", {"type": "matrix", "url": "http://x"})
    assert out["ok"] is False and "Turn on" in out["message"]


def test_the_service_notifier_reads_the_switch_live(server, monkeypatch):
    _base, svc = server
    svc.store.put_item("connections", {"type": "matrix", "name": "m", "url": "http://127.0.0.1:9",
                                       "token": "t", "room": "!r:x"})
    svc.reload_policy()
    sent = []
    spec = dict(connectors.SPECS["matrix"], send=lambda cfg, msg: sent.append(1) or True)
    monkeypatch.setitem(connectors.SPECS, "matrix", spec)
    svc.notifier.send(Message("grab", "x"))
    assert not sent
    svc.store.update_settings({builtin_plugins.SETTINGS_KEY: {"connect-matrix": True}})
    svc.notifier.send(Message("grab", "x"))
    assert sent == [1]
