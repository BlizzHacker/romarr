from __future__ import annotations

import argparse
from getpass import getpass
import logging
import os
from pathlib import Path
import signal
import ssl
import stat
import sys
from http.server import ThreadingHTTPServer


def private_home(path: Path, *, create: bool = False) -> Path:
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("Use an absolute, non-symlink preview state directory")
    if create:
        path.mkdir(mode=0o700)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Preview state directory must be owner-only")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Start a private opt-in Linux Download & Play preview")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--tls-cert", required=True, type=Path)
    parser.add_argument("--tls-key", required=True, type=Path)
    parser.add_argument("--port", type=int, default=16868)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--enable-companion-preview", action="store_true", required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() == 0 or not 1024 <= args.port <= 65535:
        parser.error("Run as an unprivileged Linux user with a port between 1024 and 65535")
    os.umask(0o077)
    try:
        key = args.tls_key.lstat()
        if not stat.S_ISREG(key.st_mode) or key.st_uid != os.geteuid() or key.st_mode & 0o077:
            raise ValueError("TLS key must be an owner-only regular file")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.tls_cert, args.tls_key)
        state = private_home(args.state, create=args.initialize)
        data = state / "preview.json"
        marker = state / ".romarr-on-demand-private-preview"
        if args.initialize:
            if not sys.stdin.isatty():
                raise ValueError("Initialize in a terminal to enter an owner password without echo")
            password = getpass("Preview owner password: ")
            if len(password) < 12 or password != getpass("Confirm preview owner password: "):
                raise ValueError("Use a matching password of at least 12 characters")
        else:
            if not marker.is_file() or marker.is_symlink() or not data.is_file() or data.is_symlink():
                raise ValueError("A previously initialized preview state is required")
            password = ""
    except (OSError, ValueError, ssl.SSLError) as exc:
        parser.exit(1, f"Preview setup failed: {exc}\n")

    # This file lives beside app/ in an assembled bundle. Never import from a
    # developer checkout or externally supplied PYTHONPATH.
    bundle = Path(__file__).resolve().parent
    if not (bundle / "app/romarr/romm-on-demand.host-companion.json").is_file():
        parser.exit(1, "Start from an assembled companion preview bundle\n")
    sys.path.insert(0, str(bundle / "app"))
    from romarr.app import ROMarr, make_handler
    from romarr.host_companion import reviewed_package_available

    if not reviewed_package_available():
        parser.exit(1, "The assembled preview descriptor failed verification\n")
    env = {
        "ROMARR_DATA": str(data),
        "ROMARR_PASSWORD": password,
        "ROMARR_PRIVATE_ACCESS": "1",
        "ROMARR_ON_DEMAND_DIRECT_LOCAL": "1",
        "ROMARR_ON_DEMAND_ENABLED": "1",
    }
    # Bind TLS before activate, and never fall back to an HTTP server.
    logging.basicConfig(level=logging.WARNING)
    service = ROMarr(env, defer_dats=True)
    env.pop("ROMARR_PASSWORD", None)
    del password
    if not service.claimed or not service.auth.password_hash:
        service.close()
        parser.exit(1, "The preview owner account is not initialized\n")
    if args.initialize:
        marker.touch(mode=0o600, exist_ok=False)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(service), bind_and_activate=False)
    try:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.server_bind()
        server.server_activate()
        def stop(signum, frame):
            raise KeyboardInterrupt()
        signal.signal(signal.SIGTERM, stop)
        print(f"Private ROMarr preview: https://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        server.server_close()
        service.close()


if __name__ == "__main__":
    main()
