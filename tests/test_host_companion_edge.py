"""Optional native Edge fixture; no browser dependencies installed."""
import hashlib
import json
from pathlib import Path
import subprocess
import time
import urllib.request
from unittest.mock import Mock

import pytest

from romarr import host_companion as companion, hub
from romarr.auth import SESSION_COOKIE
from test_host_companion_consumer import pins
from romarr import romm_on_demand as demand, romm_on_demand_host as host
from romarr.libraries import Game
from test_host_companion_http import web


def _wait_for_devtools_port(marker):
    """Wait until Edge's startup marker is readable and complete."""
    last_error = None
    for _ in range(120):
        try:
            lines = marker.read_text(encoding="utf-8").splitlines()
            if len(lines) >= 2 and lines[1]:
                port = int(lines[0])
                if 0 < port <= 65535:
                    return port
        except (FileNotFoundError, PermissionError, ValueError) as exc:
            last_error = exc
        time.sleep(.1)

    raise AssertionError("Edge did not publish a readable DevTools port") from last_error


def test_edge_devtools_port_waits_for_a_readable_complete_marker():
    marker = Mock(spec=Path)
    marker.read_text.side_effect = [
        FileNotFoundError(),
        PermissionError(),
        "9222\n",
        "9222\n/devtools/browser/fixture",
    ]

    assert _wait_for_devtools_port(marker) == 9222
    assert marker.read_text.call_count == 4


def test_hub_companion_card_in_real_edge(web, monkeypatch, tmp_path):
    ws = pytest.importorskip("websocket")
    resource = pytest.importorskip("rom_hub.export_host_companion").artifact_bytes()
    assert hashlib.sha256(resource).hexdigest() == "08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c"
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.is_file():
        pytest.skip("Installed Windows Edge is required")
    app, call = web
    settings = {"LIBRARY_ID": "owned-romm", "SERVER": "https://romm.example.test", "USERNAME": "fixture",
                "PASSWORD_FILE": "/fixture/secret", "NATIVE_LIBRARY": "never-loaded", "NATIVE_SHA256": "unused"}
    app.game_libraries = [({"id":"owned-romm","type":"romm","url":settings["SERVER"]}, object())]
    app._library_cache = ([Game("17","Fixture",platform_slug="snes",library_id="owned-romm")], 0, "")
    monkeypatch.setattr(app, "game_detail", lambda *_: {"title": "Fixture", "item": {"id": "17"},
                                                      "library_id": "owned-romm", "in_library": True})
    monkeypatch.setattr(host, "config", lambda _: settings)
    monkeypatch.setattr(host, "read_password", lambda _: "test-only")
    monkeypatch.setattr(app, "runtime_manager", lambda: object())
    launches = []
    def play(runtime, factory, **selected):
        launches.append((selected["rom_id"], selected["platform"], selected["target"]))
        return 0
    monkeypatch.setattr(demand, "play", play)

    # Prevent ROM Hub from following external sources in this browser fixture.
    monkeypatch.setattr(hub, "plugins", lambda **_: {"items": [], "runtime": True})
    monkeypatch.setattr(hub, "searchable_plugins", lambda: [])
    profile = tmp_path / "edge"
    proc = subprocess.Popen([str(edge), "--headless=new", f"--user-data-dir={profile}",
                             "--remote-debugging-port=0", "--disable-background-networking",
                             f"--ignore-certificate-errors-spki-list={call.cert_pin}",
                             "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                             "--disable-extensions", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sock = None
    try:
        port = _wait_for_devtools_port(profile / "DevToolsActivePort")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=4) as response:
            target = next(r for r in json.load(response) if r["type"] == "page")
        sock = ws.create_connection(target["webSocketDebuggerUrl"], timeout=10, suppress_origin=True)
        sequence = 0
        network = []

        def cdp(method, **params):
            nonlocal sequence
            sequence += 1
            sock.send(json.dumps({"id": sequence, "method": method, "params": params}))
            while True:
                r = json.loads(sock.recv())
                if r.get("id") == sequence:
                    if "error" in r:
                        raise AssertionError(r["error"])
                    return r.get("result", {})
                if r.get("method") == "Network.responseReceived":
                    network.append(r["params"]["response"])

        def js(expr):
            result = cdp("Runtime.evaluate", expression=expr, returnByValue=True)
            if "exceptionDetails" in result:
                raise AssertionError(result["exceptionDetails"])
            return result["result"].get("value")

        def until(expr):
            for _ in range(90):
                if js(expr):
                    return
                time.sleep(.1)
            raise AssertionError(f"Timed out: {expr}; page={js('document.body?.innerText?.slice(0, 1300)')}")

        cdp("Network.enable")
        # A fixture origin may access its own loopback page; other URLs are blocked at the browser.
        cdp("Network.setBlockedURLs", urls=["https://example.test/*", "http://localhost/*"])
        token = app.auth.issue_session(local_play=True)
        cdp("Network.setCookie", name=SESSION_COOKIE, value=token, url=call.origin,
            httpOnly=True, secure=True, sameSite="Strict")
        cdp("Page.enable")
        cdp("Page.navigate", url=call.origin + "/#hub")
        until("document.querySelector('#page')?.innerText?.includes('Plugin')")
        for _ in range(60):
            js("true")
            if any(r["url"].endswith("/api/v1/hub/host-companion") for r in network):
                break
            time.sleep(.1)
        assert not js("[...document.querySelectorAll('h3')].some(x=>x.textContent==='RomM-On-Demand')")
        assert any(r["url"].endswith("/api/v1/hub/host-companion") and r["status"] == 404 for r in network)

        monkeypatch.setattr(companion, "_REVIEWED_PACKAGE_DIGESTS", pins(resource))
        # Exercise the real wheel exporter and ROMarr's fixed-path reader.
        # Redirect only the package location, never write into the checkout.
        import sys
        package = tmp_path / "staged-romarr"
        package.mkdir()
        subprocess.run([sys.executable, "-m", "rom_hub.export_host_companion", str(package)],
                       check=True, timeout=20)
        monkeypatch.setattr(companion, "__file__", str(package / "host_companion.py"))
        assert companion.read_shipped_artifact() == resource
        cdp("Page.reload", ignoreCache=True)
        card = "[...document.querySelectorAll('section')].find(x=>x.querySelector('h3')?.textContent==='RomM-On-Demand')"
        until(f"({card})?.querySelector('button')?.textContent==='Install'")
        js(f"({card}).querySelector('button').click()")
        until(f"({card})?.querySelector('button')?.textContent==='Enable'")
        js(f"({card}).querySelector('button').click()")
        until(f"({card})?.querySelector('[role=status]')?.textContent.startsWith('Enabled.')")
        assert call("GET", token=token)[1]["status"] == "enabled"
        until(f"({card})?.querySelector('button')?.textContent==='Disable'")
        js(f"({card}).querySelector('button').click()")
        until(f"({card})?.querySelector('button')?.textContent==='Enable'")
        assert call("GET", token=token)[1]["status"] == "installed"
        js(f"({card}).querySelector('button').click()")
        until(f"({card})?.querySelector('button')?.textContent==='Disable'")
        assert not launches
        cdp("Page.reload", ignoreCache=True)
        until(f"({card})?.querySelector('[role=status]')?.textContent.startsWith('Enabled.')")
        js("location.hash='#game/snes/17'")
        button = "document.querySelector('#game-romm-demand button')"
        until(f"({button})?.offsetParent !== null && !!({button})")
        js(f"({button}).click()")
        until("document.querySelector('#game-romm-demand [role=status]')?.textContent==='Local game closed.'")
        assert launches == [(17, "snes", "https://romm.example.test")]
    finally:
        if sock:
            sock.close()
        proc.terminate()
        proc.wait(timeout=15)
