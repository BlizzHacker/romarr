"""Own a process-scoped ROMarr loopback server inside iOS/macOS app storage."""

from __future__ import annotations

import logging
import os
import secrets
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

_server = None
_service = None
_lock = threading.Lock()


def start(root: str) -> str:
    """Start ROMarr once per app process on 127.0.0.1 with an ephemeral port."""
    global _server, _service
    with _lock:
        if _server is None:
            base = Path(root).expanduser().resolve()
            base.mkdir(parents=True, exist_ok=True)
            library = base / "library"
            dats = base / "dats"
            downloads = base / "downloads"
            hub_home = base / "rom-hub"
            for folder in (library, dats, downloads, hub_home):
                folder.mkdir(parents=True, exist_ok=True)

            # Configure certifi CA bundle so HTTPS requests work reliably inside
            # the embedded iOS/macOS CPython runtime.
            try:
                import certifi
                os.environ.setdefault("SSL_CERT_FILE", certifi.where())
                os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())
            except Exception:
                pass

            os.environ["ROM_HUB_HOME"] = str(hub_home)
            os.environ["ROMARR_APPLE_STANDALONE"] = "1"
            os.environ["ROMARR_APP_STORE_MODE"] = "1"
            os.environ["ROMARR_DISABLE_DOWNLOADS"] = "1"
            os.environ["ROMARR_PLUGIN_DOWNLOADERS_ONLY"] = "1"
            os.environ["ROMARR_NO_BROWSER"] = "1"

            env = dict(os.environ)
            env.update(
                ROMARR_IOS_LOCAL="1" if sys.platform == "ios" else "0",
                ROMARR_DATA=str(base / "romarr.json"),
                LIBRARY_PATH=str(library),
                DAT_PATH=str(dats),
                DOWNLOAD_DIR=str(downloads),
                ROMARR_HOST="127.0.0.1",
                ROMARR_AUTH="disabled",
                ROMARR_API_KEY=secrets.token_hex(32),
                ROMARR_APPLE_STANDALONE="1",
                ROMARR_APP_STORE_MODE="1",
                ROMARR_DISABLE_DOWNLOADS="1",
                ROMARR_PLUGIN_DOWNLOADERS_ONLY="1",
                ROM_HUB_HOME=str(hub_home),
            )

            from romarr.app import ROMarr, make_handler

            service = ROMarr(env)
            try:
                service.store.recover_seerr_dispatches()
            except Exception:
                logging.getLogger(__name__).exception(
                    "Apple standalone recovery skipped (non-fatal)"
                )

            _service = service
            _server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
            threading.Thread(
                target=_server.serve_forever,
                daemon=True,
                name="ROMarr-Apple-Loopback",
            ).start()
        return f"http://127.0.0.1:{_server.server_port}"
