"""Optional native Edge fixture; no browser dependencies installed."""
import json
from pathlib import Path
import subprocess
import time
import urllib.request

import pytest

from romarr import host_companion as companion, hub
from romarr.auth import SESSION_COOKIE
from test_host_companion_consumer import GOOD, pins
from test_host_companion_http import web


def test_hub_companion_card_in_real_edge(web, monkeypatch, tmp_path):
    ws = pytest.importorskip("websocket")
    pytest.importorskip("rom_hub.host_companion")
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.is_file():
        pytest.skip("Installed Windows Edge is required")
    app, call = web
    # Prevent ROM Hub from following external sources in this browser fixture.
    monkeypatch.setattr(hub, "plugins", lambda **_: {"items": [], "runtime": True})
    monkeypatch.setattr(hub, "searchable_plugins", lambda: [])
    profile = tmp_path / "edge"
    proc = subprocess.Popen([str(edge), "--headless=new", f"--user-data-dir={profile}",
                             "--remote-debugging-port=0", "--disable-background-networking",
                             "--disable-extensions", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sock = None
    try:
        for _ in range(120):
            marker = profile / "DevToolsActivePort"
            if marker.is_file() and marker.stat().st_size:
                break
            time.sleep(.1)
        port = int(marker.read_text().splitlines()[0])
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
        cdp("Network.setBlockedURLs", urls=["https://*", "http://localhost/*"])
        token = app.auth.issue_session()
        cdp("Network.setCookie", name=SESSION_COOKIE, value=token, url=call.origin,
            httpOnly=True, sameSite="Strict")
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

        monkeypatch.setattr(companion, "_REVIEWED_PACKAGE_DIGESTS", pins(GOOD))
        monkeypatch.setattr(companion, "read_shipped_artifact", lambda: GOOD)
        cdp("Page.reload", ignoreCache=True)
        card = "[...document.querySelectorAll('section')].find(x=>x.querySelector('h3')?.textContent==='RomM-On-Demand')"
        until(f"({card})?.querySelector('button')?.textContent==='Install'")
        js(f"({card}).querySelector('button').click()")
        until(f"({card})?.querySelector('button')?.textContent==='Enable'")
        js(f"({card}).querySelector('button').click()")
        until(f"({card})?.querySelector('[role=status]')?.textContent.startsWith('Enabled.')")
        assert call("GET", token=token)[1]["status"] == "enabled"
        cdp("Page.reload", ignoreCache=True)
        until(f"({card})?.querySelector('[role=status]')?.textContent.startsWith('Enabled.')")
    finally:
        if sock:
            sock.close()
        proc.terminate()
        proc.wait(timeout=15)
