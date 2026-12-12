"""A real local server for connector tests.

Connector tests talk to a socket on 127.0.0.1 instead of patching urllib, so
they prove the request a connector builds is a request a server can parse:
the method, path, query, headers and body as they arrive on the wire.

    with CaptureServer() as srv:
        srv.reply("POST", "/api/events/", 200, {"message": "ok"})
        assert send({"url": srv.url, ...}, message)
        hit = srv.requests[-1]
        assert hit.json["title"] == ...

`RawServer` does the same for TCP or UDP protocols that are not HTTP
(syslog, GELF, MQTT, SMTP): it records the bytes each connection sent and can
answer with scripted bytes.
"""

from __future__ import annotations

import json
import socket
import socketserver
import threading
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass
class Hit:
    method: str
    path: str
    query: dict
    headers: dict
    body: bytes

    @property
    def json(self):
        return json.loads(self.body.decode() or "null")

    @property
    def form(self) -> dict:
        return {k: v[0] if len(v) == 1 else v
                for k, v in urllib.parse.parse_qs(self.body.decode(),
                                                  keep_blank_values=True).items()}

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def header(self, name: str) -> str:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return ""


@dataclass
class _Route:
    method: str
    prefix: str
    status: int
    body: object
    content_type: str


@dataclass
class CaptureServer:
    """HTTP on 127.0.0.1 that records every request and answers from a table."""

    default_status: int = 200
    default_body: object = field(default_factory=dict)
    requests: list[Hit] = field(default_factory=list)
    routes: list[_Route] = field(default_factory=list)

    def reply(self, method: str, prefix: str, status: int = 200, body: object = None,
              content_type: str = "") -> "CaptureServer":
        """Answer `method` requests whose path starts with `prefix`. Newest wins."""
        self.routes.insert(0, _Route(method.upper(), prefix, status,
                                     {} if body is None else body, content_type))
        return self

    def __enter__(self) -> "CaptureServer":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output clean
                pass

            def _any(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                parts = urllib.parse.urlsplit(self.path)
                hit = Hit(self.command, parts.path,
                          {k: v[0] if len(v) == 1 else v
                           for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()},
                          dict(self.headers.items()), body)
                owner.requests.append(hit)
                status, payload, ctype = owner.default_status, owner.default_body, ""
                for route in owner.routes:
                    if route.method in (self.command, "*") and parts.path.startswith(route.prefix):
                        status, payload, ctype = route.status, route.body, route.content_type
                        break
                if isinstance(payload, (bytes, str)):
                    raw = payload.encode() if isinstance(payload, str) else payload
                    ctype = ctype or "text/plain"
                else:
                    raw = json.dumps(payload).encode()
                    ctype = ctype or "application/json"
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    @property
    def last(self) -> Hit:
        assert self.requests, "the connector sent nothing"
        return self.requests[-1]


class RawServer:
    """A TCP or UDP listener on 127.0.0.1 that records what arrives.

    For TCP, `script` is a callable ``(received_so_far: bytes) -> bytes | None``
    run after each read; what it returns is sent back, which is enough to play
    an MQTT broker or an SMTP server for one exchange.
    """

    def __init__(self, kind: str = "tcp", script=None) -> None:
        self.kind = kind
        self.script = script
        self.received: list[bytes] = []
        self._event = threading.Event()

    def __enter__(self) -> "RawServer":
        owner = self
        if self.kind == "udp":
            class UDPHandler(socketserver.BaseRequestHandler):
                def handle(self):
                    owner.received.append(self.request[0])
                    owner._event.set()
            self._srv = socketserver.ThreadingUDPServer(("127.0.0.1", 0), UDPHandler)
        else:
            class TCPHandler(socketserver.BaseRequestHandler):
                def handle(self):
                    got = b""
                    self.request.settimeout(5)
                    # A client may hang up mid-dialogue (a TLS handshake it
                    # gives up on): what arrived so far is still recorded.
                    try:
                        if owner.script is not None:
                            greeting = owner.script(b"")
                            if greeting:
                                self.request.sendall(greeting)
                        while True:
                            try:
                                chunk = self.request.recv(65536)
                            except (socket.timeout, OSError):
                                break
                            if not chunk:
                                break
                            got += chunk
                            if owner.script is not None:
                                answer = owner.script(got)
                                if answer:
                                    self.request.sendall(answer)
                    except OSError:
                        pass
                    finally:
                        owner.received.append(got)
                        owner._event.set()
            self._srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), TCPHandler)
        self._srv.daemon_threads = True
        self._thread = threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    @property
    def port(self) -> int:
        return self._srv.server_address[1]

    def wait(self, timeout: float = 5.0) -> bytes:
        """The first thing received, waiting for it to arrive."""
        assert self._event.wait(timeout), "nothing arrived"
        return self.received[0]
