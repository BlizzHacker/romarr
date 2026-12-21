from __future__ import annotations

import argparse
from getpass import getpass
from hashlib import file_digest
import json
import logging
import os
import re
from pathlib import Path
import signal
import ssl
import stat
import sys
from http.server import ThreadingHTTPServer

HANDSHAKE_TIMEOUT = 10.0
IDLE_TIMEOUT = 60.0


class PreviewTLSServer(ThreadingHTTPServer):
    """Loopback HTTPS server whose TLS handshake runs in the worker thread.

    Wrapping the listening socket would make accept() perform the handshake on
    the serving thread, so one stalled client could block every other one.
    Here accept() returns the plain socket and each worker does a bounded
    handshake before handing the connection to the request handler.
    """

    daemon_threads = True

    def __init__(self, address, handler, context: ssl.SSLContext):
        super().__init__(address, handler, bind_and_activate=False)
        self.tls_context = context

    def finish_request(self, request, client_address):
        request.settimeout(HANDSHAKE_TIMEOUT)
        try:
            secured = self.tls_context.wrap_socket(
                request, server_side=True, do_handshake_on_connect=False)
        except (OSError, ssl.SSLError):
            return
        try:
            secured.do_handshake()
            secured.settimeout(IDLE_TIMEOUT)
            super().finish_request(secured, client_address)
        except (OSError, ssl.SSLError):
            pass
        finally:
            try:
                secured.close()
            except OSError:
                pass


def private_home(path: Path, *, create: bool = False) -> Path:
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("Use an absolute, non-symlink preview state directory")
    if create:
        path.mkdir(mode=0o700)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Preview state directory must be owner-only")
    return path


NATIVE_SHA = "a5224a21973122e40e912a5df89413d2b6c9595b15100a603a6fe91df62be73e"


def local_romm_settings(path: Path, bundle: Path) -> dict[str, str]:
    from romarr.romm_on_demand import _origin
    from romarr.romm_on_demand_host import read_password

    def object_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate settings field")
        return result

    if not path.is_absolute():
        raise ValueError("Settings file must use an absolute path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Settings must be an owner-only regular file")
        payload = source.read(4097)
    if not 0 < len(payload) <= 4096:
        raise ValueError("Settings exceeds the allowed size")
    fields = json.loads(payload, object_pairs_hook=object_fields)
    keys = {"library_id", "server", "username", "password_file"}
    if not isinstance(fields, dict) or fields.keys() != keys or any(
            not isinstance(v, str) or not v or len(v) > 1024 or not v.isprintable() for v in fields.values()):
        raise ValueError("Use only four nonempty plain string fields")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", fields["library_id"]):
        raise ValueError("Invalid saved library identifier")
    origin = _origin(fields["server"])
    if not Path(fields["password_file"]).is_absolute() or not read_password(fields["password_file"]):
        raise ValueError("Use a separate nonempty owner-only password file")

    library = bundle / "native/libromm.so.1.1.0"
    if library.is_symlink():
        raise ValueError("Bundled native library may not be a symlink")
    with library.open("rb") as src:
        if file_digest(src, "sha256").hexdigest() != NATIVE_SHA:
            raise ValueError("Bundled native library hash does not match")
    # The runtime rechecks library ownership, the path and the hash before use.
    return {
        "ROMARR_ON_DEMAND_LIBRARY_ID": fields["library_id"],
        "ROMARR_ON_DEMAND_SERVER": origin,
        "ROMARR_ON_DEMAND_USERNAME": fields["username"],
        "ROMARR_ON_DEMAND_PASSWORD_FILE": fields["password_file"],
        "ROMARR_ON_DEMAND_NATIVE_LIBRARY": str(library),
        "ROMARR_ON_DEMAND_NATIVE_SHA256": NATIVE_SHA,
    }


def has_owner_auth(service) -> bool:
    return bool(service.auth.enabled and service.claimed and service.auth.password_hash)


def preview_tls_context(cert: Path, key: Path) -> ssl.SSLContext:
    """Use the standard hardened server context and require TLS 1.2 or newer."""
    context = ssl.create_default_context(purpose=ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


def main() -> None:
    parser = argparse.ArgumentParser(description="Start a private opt-in Linux Download & Play preview")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--tls-cert", required=True, type=Path)
    parser.add_argument("--tls-key", required=True, type=Path)
    parser.add_argument("--port", type=int, default=16868)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--romm-settings", type=Path)
    parser.add_argument("--enable-companion-preview", action="store_true", required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() == 0 or not 1024 <= args.port <= 65535:
        parser.error("Run as an unprivileged Linux user with a port between 1024 and 65535")
    os.umask(0o077)
    try:
        key = args.tls_key.lstat()
        if not stat.S_ISREG(key.st_mode) or key.st_uid != os.geteuid() or key.st_mode & 0o077:
            raise ValueError("TLS key must be an owner-only regular file")
        context = preview_tls_context(args.tls_cert, args.tls_key)
        if args.initialize:
            # Ask for the password before creating the state directory, so a
            # mistyped password leaves nothing behind and --initialize can be retried.
            if not sys.stdin.isatty():
                raise ValueError("Initialize in a terminal to enter an owner password without echo")
            password = getpass("Preview owner password: ")
            if len(password) < 12 or password != getpass("Confirm preview owner password: "):
                raise ValueError("Use a matching password of at least 12 characters")
        state = private_home(args.state, create=args.initialize)
        data = state / "preview.json"
        marker = state / ".romarr-on-demand-private-preview"
        if not args.initialize:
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
    if args.romm_settings:
        try:
            env.update(local_romm_settings(args.romm_settings, bundle))
        except (OSError, ValueError, RuntimeError):
            parser.exit(1, "Invalid private RomM configuration or native artifact\n")
    service = ROMarr(env, defer_dats=True)
    env.pop("ROMARR_PASSWORD", None)
    del password
    if not has_owner_auth(service):
        service.close()
        parser.exit(1, "The preview owner account is not initialized\n")
    if args.initialize:
        marker.touch(mode=0o600, exist_ok=False)
    server = PreviewTLSServer(("127.0.0.1", args.port), make_handler(service), context)
    try:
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
