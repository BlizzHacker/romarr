"""Exercise the exact built companion package through its real local HTTPS API.

Run against a disposable, isolated preview copy with reviewed build pins and
the offline-installed ROM Hub wheel. This probe never loads a native library.
"""
import http.client
import json
import secrets
import shutil
import ssl
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from romarr import host_companion
from romarr.app import ROMarr, make_handler
from stage_published_host_companion import DESCRIPTOR_SHA


def smoke():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled for the packaged smoke check")
    expected = frozenset({DESCRIPTOR_SHA})
    if host_companion._REVIEWED_PACKAGE_DIGESTS != expected:
        raise RuntimeError("Run against an isolated preview with only the reviewed RC digest")
    if host_companion.read_shipped_artifact() is None:
        raise RuntimeError("Reviewed descriptor is not staged")
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("OpenSSL is required for disposable loopback TLS")
    secret = secrets.token_urlsafe(24)
    with TemporaryDirectory(prefix="romarr-companion-receipt-") as tmp:
        directory = Path(tmp)
        cert, key = directory / "fixture.pem", directory / "fixture.key"
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
             "-keyout", str(key), "-out", str(cert), "-days", "1",
             "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
            check=True, capture_output=True, timeout=30,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert, key)
        client = ssl.create_default_context(cafile=str(cert))
        client.minimum_version = ssl.TLSVersion.TLSv1_2
        app = ROMarr({
            "ROMARR_DATA": str(directory / "state.json"),
            "ROMARR_PASSWORD": secret,
            "ROMARR_ON_DEMAND_ENABLED": "1",
            "ROMARR_ON_DEMAND_DIRECT_LOCAL": "1",
        })
        with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app)) as server:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            url = f"https://127.0.0.1:{server.server_port}"
            hub = "/api/v1/hub/host-companion"

            def request(method, path, data=None, cookie=None, origin=url):
                headers = {"Content-Type": "application/json", "X-ROMarr-Request": "1"}
                if method == "POST":
                    headers["Origin"] = origin
                if cookie:
                    headers["Cookie"] = cookie
                conn = http.client.HTTPSConnection("127.0.0.1", server.server_port,
                                                   context=client, timeout=5)
                try:
                    conn.request(method, path, None if data is None else json.dumps(data), headers)
                    response = conn.getresponse()
                    body = response.read()
                    return response.status, json.loads(body), response.getheader("Set-Cookie")
                finally:
                    conn.close()

            try:
                code, _, cookie = request("POST", "/api/v1/login", {"password": secret})
                assert code == 200 and cookie and "; Secure" in cookie
                cookie = cookie.split(";", 1)[0]
                assert request("GET", hub)[0] in (401, 403)
                assert request("GET", hub, cookie=cookie)[1]["status"] == "available"
                assert request("POST", hub, {"action": "enable"}, cookie)[0] == 409
                assert request("POST", hub, {"action": "install"}, cookie)[1]["status"] == "installed"
                assert request("POST", hub, {"action": "enable"}, cookie,
                               origin="https://example.invalid")[0] == 403
                assert request("POST", hub, {"action": "enable"}, cookie)[1]["status"] == "enabled"
                launch = "/api/v1/systems/romm-on-demand"
                assert request("POST", launch, {"game_id": "fixture"}, cookie)[0] == 404
                assert request("POST", hub, {"action": "disable"}, cookie)[1]["status"] == "installed"
            finally:
                server.shutdown()
                worker.join(timeout=5)
    print("Packaged companion: HTTPS local login, install, opt-in, disable, no unconfigured launch")


if __name__ == "__main__":
    smoke()
